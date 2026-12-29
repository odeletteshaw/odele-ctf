"""P1.3A scoped, per-request recall. Bound by trusted host code, not by model input."""

# 扩展缝（见 docs/design/knowledge-merge-legacy-retire.md 第六节）：
# 未来嵌入召回 = 新增 Access.strategy "p1-embed-v1"，在 _load/_relevance 用向量相似度替代
# _hit/_relevance 词面打分。数据要求：memory_revisions 增嵌入列或新 memory_embeddings 表
# （legacy lessons.embedding 已随退役消失）；模型 bge-small-zh-v1.5 归 backend/memory。
# 授权不变：仍只在 Access 已授权 lesson 集合内排序。

from collections.abc import Callable
from dataclasses import dataclass, replace
import json
import re
import sqlite3
import unicodedata
from typing import Literal
from uuid import uuid4

from .context import Budget, Match, byte_estimate, pack
from .contracts import ConflictError, Context, Entry, Query, Recall, Request, Snapshot
from .database import now_ms
from .lineage import history_versions, roots
from .formation import products_valid
from .longterm import _conditions
from .repositories.base import encode
from .switch import recovery, mode
from .transaction import Store


@dataclass(frozen=True, slots=True)
class Access:
    """Host-resolved permissions and confirmed conditions for exactly one request."""
    project: str
    attempt: str
    query: Query
    budget: Budget
    facts: tuple[str, ...] = ()
    required: tuple[str, ...] = ()
    preferences: tuple[str, ...] = ()
    overrides: tuple[str, ...] = ()
    lessons: tuple[str, ...] = ()
    prerequisites: tuple[str, ...] = ()
    conditions: tuple[tuple[str, str | bool | int], ...] = ()
    global_scope: str | None = None
    strategy: Literal["p1-text-v1", "p1-text-v2", "p1-text-v3", "p1-text-v4"] = "p1-text-v1"

    # Trusted confirmation IDs. Raw transcripts are never task input.
    history: tuple[str, ...] = ()

    def __post_init__(self):
        if self.strategy not in ("p1-text-v1", "p1-text-v2", "p1-text-v3", "p1-text-v4"):
            raise ValueError("unknown retrieval strategy")
        for keys in (self.facts, self.required, self.preferences, self.overrides, self.lessons,
                     self.prerequisites, self.history, self.query.condition_refs, self.query.keywords):
            if not isinstance(keys, tuple) or any(not isinstance(k, str) or not k.strip() for k in keys):
                raise ValueError("expected immutable non-empty keys")
        if not isinstance(self.conditions, tuple) or any(not isinstance(c, tuple) for c in self.conditions):
            raise ValueError("expected immutable conditions")
        if not self.project or not self.attempt or not self.query.stage or not self.query.purpose:
            raise ValueError("missing retrieval identity")
        if not set(self.required) <= set(self.facts):
            raise ValueError("required facts must be authorized")
        if len(dict(self.conditions)) != len(self.conditions):
            raise ValueError("ambiguous condition")
        if {"stage", "purpose"}.intersection(dict(self.conditions)):
            raise ValueError("reserved condition")
        _conditions(encode(dict(self.conditions)))


def _normal(s):
    return unicodedata.normalize("NFKC", s).casefold().strip()


def _hit(term, text):
    # Keep identifiers whole. Chinese phrases may be adjacent to other Han characters.
    left = r"(?<![a-z0-9_])" if term[0].isascii() else ""
    right = r"(?![a-z0-9_])" if term[-1].isascii() else ""
    return re.search(left + re.escape(term) + right, text) is not None


def _distinct_terms(terms):
    # A phrase and its substrings are one signal, including adjacent Han text.
    ordered = sorted((t for t in terms if len(t) > 1 and any(c.isalnum() for c in t)),
                     key=lambda t: (-len(t), t))
    kept = []
    for term in ordered:
        if not any(_hit(term, other) for other in kept):
            kept.append(term)
    return tuple(kept)


def _relevance(query, name, body, conditions, terms):
    """Require an explicit purpose or corroborated lexical evidence. Zero means abstain."""
    purpose, stage = _normal(query.purpose), _normal(query.stage)
    if name == purpose or "purpose" in conditions:
        return 4, "purpose"
    hits = [t for t in terms if _hit(t,name) or _hit(t,body)]
    if not hits:
        return 0, ""
    # A request purpose in the text must add information beyond the same keyword.
    def independent(anchor):
        return len(anchor) > 1 and not any(_hit(anchor,t) or _hit(t,anchor) for t in hits)
    if independent(purpose) and (_hit(purpose,body) or _hit(purpose,name)):
        return 3, "purpose and keyword"
    if len(hits) >= 2 and 4*len(hits) >= 3*len(terms):
        return 2, "keyword coverage"
    if len(terms)==1 and independent(stage):
        # A stage key alone is too broad. Require the action in the claim as well.
        variants = (stage,stage+"s") if stage.isascii() and stage.isalpha() else (stage,)
        if (name == stage or "stage" in conditions) and any(_hit(v,body) for v in variants):
            return 2, "confirmed stage and keyword"
    return 0, ""


def _snapshot(db, a):
    row = db.execute("""SELECT n.wave_id,r.run_id,p.context_epoch,s.context_epoch,
        (SELECT max(version) FROM checkpoints WHERE run_id=r.run_id)
        FROM node_attempts n JOIN runs r ON r.run_id=n.run_id
        JOIN memory_scopes p ON p.scope_id=r.project_id AND p.kind='project'
        JOIN memory_scopes s ON s.scope_id=r.run_id AND s.kind='run'
        WHERE n.attempt_id=? AND n.status='running' AND r.status='running' AND r.project_id=?""",
        (a.attempt, a.project)).fetchone()
    if not row:
        raise PermissionError("inactive or foreign attempt")
    epoch = 0
    if a.global_scope is not None:
        g = db.execute("SELECT context_epoch FROM memory_scopes WHERE scope_id=? AND kind='global'",
                       (a.global_scope,)).fetchone()
        if not g:
            raise PermissionError("unknown global scope")
        epoch = g[0]
    return Snapshot(row[0], epoch, row[2], row[3]), row[4]


def _rows(db, a):
    if recovery(db) or not (a.preferences or a.facts or a.lessons or a.prerequisites):
        return ()
    stamp = now_ms()
    keys = sorted(set(a.preferences + a.facts + a.lessons + a.prerequisites))
    return db.execute("""SELECT i.kind,i.logical_key,i.scope_id,v.revision_id,v.body,v.conditions_json
        FROM memory_items i JOIN memory_revisions v ON i.head_revision_id=v.revision_id
        JOIN memory_objects o ON o.object_id=v.revision_id
        WHERE (i.scope_id=? OR (i.scope_id=? AND i.kind='preference'))
        AND i.kind IN ('fact','lesson','preference')
        AND i.logical_key IN (SELECT value FROM json_each(?)) AND o.state='active' AND o.object_kind='revision'
        AND v.valid_from_ms<=? AND (v.valid_until_ms IS NULL OR v.valid_until_ms>?)
        AND (v.review_due_ms IS NULL OR v.review_due_ms>?)
        AND NOT EXISTS (SELECT 1 FROM memory_conflicts c WHERE c.state='open'
            AND (c.left_id=v.revision_id OR c.right_id=v.revision_id))""",
        (a.project, a.global_scope, encode(keys), stamp, stamp, stamp))


def _load(db, a, visible, keywords=None):
    actual = dict(a.conditions, stage=a.query.stage, purpose=a.query.purpose)
    allowed = {"fact": a.facts, "preference": a.preferences, "lesson": a.lessons}
    cards, edges, specificity, verified = {}, {}, {}, {}
    for row in _rows(db, a):
        rid, key, kind = row["revision_id"], row["logical_key"], row["kind"]
        if rid not in visible or (key not in allowed[kind] and key not in a.prerequisites):
            continue
        if kind == "preference" and key in a.overrides:
            continue
        try:
            conditions = _conditions(row["conditions_json"])
        except (ValueError, TypeError):
            continue
        if any(k not in actual or encode(actual[k]) != encode(v) for k, v in conditions.items()):
            continue
        evidence = db.execute("""SELECT s.*,o.state,o.scope_id,o.source_ref FROM memory_sources s
            JOIN memory_objects o ON o.object_id=s.source_object_id
            WHERE s.revision_id=? AND s.verification='verified' AND o.state='active'
            ORDER BY s.source_object_id""", (rid,)).fetchall()
        if any(e["scope_id"] != row["scope_id"] or e["stance"] == "refute" for e in evidence):
            continue
        if not products_valid(db,row["scope_id"],evidence,kind,key,row["body"],conditions):
            continue
        groups = {e["input_group_id"] for e in evidence if e["input_group_id"]}
        if kind != "preference" and not groups:
            continue
        providers = db.execute("""SELECT DISTINCT provider_id,o.object_kind
            FROM context_dependencies d JOIN memory_objects o ON d.provider_id=o.object_id
            WHERE consumer_id=? ORDER BY provider_id""",(rid,)).fetchall()
        # Only a verified host product may use a non-renderable confirmation.
        origins = set()
        for e in evidence:
            if e["reviewer"]=="host":
                meta = json.loads(e["source_ref"])
                origins.update((meta["origin"],*meta.get("co_origins",())))
        if any(kind_!="revision" and oid not in origins for oid,kind_ in providers):
            continue
        edges[rid] = tuple(oid for oid,kind_ in providers if kind_=="revision")
        entry = Entry(rid, kind, row["body"], row["conditions_json"],
                      tuple(e["source_object_id"] for e in evidence), "dependency")
        cards[rid] = Match(key, entry, len(groups), ())
        specificity[rid] = (row["scope_id"] == a.project, len(conditions))
        verified[rid] = max((e["verified_ms"] or 0 for e in evidence), default=0)

    # A dependency outside this authorized snapshot makes its consumer unusable.
    def closure(rid):
        seen, ordered = set(), []
        stack = [(rid, False)]
        while stack:
            current, done = stack.pop()
            if done:
                if current != rid:
                    ordered.append(current)
            elif current not in seen:
                if current not in cards:
                    return None
                seen.add(current)
                stack.append((current, True))
                stack.extend((dep, False) for dep in reversed(edges[current]))
        return tuple(ordered)

    terms = {_normal(t) for t in (keywords if keywords is not None else a.query.keywords) if _normal(t)}
    optimized = a.strategy in ("p1-text-v2", "p1-text-v3", "p1-text-v4")
    if optimized:
        terms = _distinct_terms(terms)
    ranked = []
    for rid, m in cards.items():
        kind, key = m.entry.kind, m.key
        if key not in allowed[kind]:
            continue
        priority = {"preference": 0, "fact": 1, "lesson": 2}[kind]
        exact, hits, title, relevance = False, 0, 0, 0
        reason = "exact key"
        if kind == "lesson":
            name, body = _normal(key), _normal(m.entry.body)
            exact = name == _normal(a.query.purpose)
            title = sum(_hit(t, name) for t in terms)
            hits = sum(_hit(t, body) or _hit(t, name) for t in terms)
            if optimized:
                relevance, reason = _relevance(a.query,name,body,_conditions(m.entry.conditions_json),terms)
                if not relevance:
                    continue
            else:
                if not exact and not hits:
                    continue
                reason = "purpose" if exact else f"keyword matches: {hits}"
        deps = closure(rid)
        if deps is None:
            continue
        project, count = specificity[rid]
        rank = (priority, not project, -relevance, not exact, -count, -min(2, m.evidence),
                -hits, -title, -verified[rid], rid)
        ranked.append((rank, replace(m, entry=replace(m.entry, reason=reason), dependencies=deps, relevance=relevance)))

    ordered, chosen, lessons = [], set(), 0
    for _, m in sorted(ranked, key=lambda pair: pair[0]):
        # Keep alternative lessons for budget fallback, select one exact fact or preference.
        identity = (m.entry.kind, m.key)
        if m.entry.kind == "lesson":
            if lessons == 20:
                continue
            lessons += 1
        elif identity in chosen:
            continue
        chosen.add(identity)
        ordered.append(m)
    extra = set(dep for m in ordered for dep in m.dependencies) - {m.entry.revision_id for m in ordered}
    return tuple(ordered + [cards[rid] for rid in sorted(extra)])


class Retrieval:
    """One immutable host plan per attempt/request. Discard on input or policy change."""
    def __init__(self, store: Store, req: Request, access: Access,
                 count_tokens: Callable[[str], int] = byte_estimate):
        with store.read(access.project, req) as r:
            self._bind(store, access, r.items.db, count_tokens)

    @classmethod
    def in_transaction(cls, store, access, db, count_tokens=byte_estimate):
        view = cls.__new__(cls)
        view._bind(store, access, db, count_tokens)
        return view

    def _bind(self, store, access, db, count_tokens):
        self.store, self.access, self.count = store, access, count_tokens
        self.binding = uuid4().hex
        self.snapshot, self.checkpoint = _snapshot(db, access)
        self.history = history_versions(db,access.project,access.history,access.attempt)
        self.visible = frozenset(row["revision_id"] for row in _rows(db, access))

    def check_binding(self, db):
        roots(db,self.history)
        if not history_versions(db,self.access.project,self.access.history,self.access.attempt).issubset(self.history):
            raise ConflictError("changed history")
        if _snapshot(db, self.access) != (self.snapshot, self.checkpoint):
            raise ConflictError("expired snapshot")

    def _read(self, req, keywords=None):
        with self.store.read(self.access.project, req) as r:
            db = r.items.db
            self.check_binding(db)
            return _load(db, self.access, self.visible, keywords)

    def recall(self, req: Request, query: Query) -> Recall:
        # purpose/stage/condition_refs are the bound identity; keywords are per-turn
        # ranking hints within the already-authorized lesson set, so they may vary.
        bound = self.access.query
        if (query.purpose, query.stage, query.condition_refs) != (
                bound.purpose, bound.stage, bound.condition_refs):
            raise PermissionError("query differs from bound request")
        try:
            entries = tuple(m.entry for m in self._read(req, query.keywords))
            status = "ok" if entries else "empty"
        except PermissionError:
            raise
        except (sqlite3.Error, OSError):
            entries, status = (), "unavailable"
        return Recall(self.access.attempt, self.snapshot, status, entries, self.binding,
                      query.keywords)

    def _pack(self, req, available, keywords=()):
        budget = self.access.budget
        if type(available) is not int or available > budget.available:
            raise ValueError("invalid memory allowance")
        budget = replace(budget, required_input=budget.required_input + budget.available - available)
        matches = self._read(req, keywords)
        result = pack(self.access.attempt, self.snapshot, matches, self.access.required,
                      budget, self.count, self.binding,
                      optimize=self.access.strategy in ("p1-text-v2", "p1-text-v3", "p1-text-v4"),
                      compact=self.access.strategy in ("p1-text-v3","p1-text-v4"),
                      positional=self.access.strategy=="p1-text-v4", keywords=keywords)
        # Tokenization may run for longer than a database snapshot. Check from a
        # fresh transaction so withdrawals committed while packing take precedence.
        if matches != self._read(req, keywords):
            raise ConflictError("memory changed while composing context")
        if not self.history.issubset(result.revision_ids):
            raise ConflictError("history requires a fresh authorized context")
        return result

    def assemble(self, req: Request, recall: Recall, available_tokens: int) -> Context:
        if (recall.binding_id, recall.attempt_id, recall.snapshot) != (
                self.binding, self.access.attempt, self.snapshot):
            raise PermissionError("foreign recall")
        if recall.status == "unavailable":
            raise ConflictError("retry unavailable recall")
        # Never trust a caller-supplied body, list of IDs, cost or rank.
        return self._pack(req, available_tokens, recall.keywords)

    def validate_context(self, req: Request, context: Context) -> Literal["pause", "rebuild", "send"]:
        if context.binding_id != self.binding or context.attempt_id != self.access.attempt:
            return "pause"
        try:
            rebuilt = self._pack(req, context.available_tokens, context.keywords)
            with self.store.read(self.access.project,req) as r:
                if mode(r.items.db)!="p1":
                    return "pause"
        except ConflictError:
            return "rebuild"
        except (sqlite3.Error, OSError, ValueError):
            return "pause"
        if rebuilt != context:
            return "rebuild"
        return "pause" if context.missing_required else "send"
