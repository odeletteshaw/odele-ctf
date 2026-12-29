"""Host-side context packing. Never truncate claims, conditions or source references."""
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import combinations

from .contracts import Citation, Context, Entry, Snapshot
from .repositories.base import encode


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


def _field(value):
    # str.splitlines also recognizes these Unicode separators inside a JSON string.
    return encode(value).replace("\u0085","\\u0085").replace("\u2028","\\u2028").replace("\u2029","\\u2029")


def _lesson_line(ref, key, claim, conditions):
    condition = _field(conditions)
    if len(conditions)==1:
        k,v = next(iter(conditions.items()))
        if isinstance(v,str) and _NAME.fullmatch(k) and _NAME.fullmatch(v):
            condition = k+"="+v
    return "\t".join((str(ref),key if _NAME.fullmatch(key) else _field(key),_field(claim),condition))


def parse_card(line: str) -> dict:
    """Legacy JSON object or v4 tab-separated ref, key, quoted claim, conditions."""
    if line.startswith("{"):
        return json.loads(line)
    ref,key,claim,condition = line.split("\t")
    ref = json.loads(ref)
    key = key if _NAME.fullmatch(key) else json.loads(key)
    claim = json.loads(claim)
    if condition.startswith("{"):
        conditions = json.loads(condition)
    else:
        k,v = condition.split("=")
        if not (_NAME.fullmatch(k) and _NAME.fullmatch(v)):
            raise ValueError("invalid string condition")
        conditions = {k:v}
    if (type(ref) is not int or ref<1 or not isinstance(key,str)
            or not isinstance(claim,str) or not isinstance(conditions,dict)):
        raise ValueError("invalid lesson record")
    return {"ref":ref,"lesson":key,"claim":claim,"if":conditions}


def byte_estimate(text: str) -> int:
    """Conservative estimate for byte-based tokenizers, not an exact model count."""
    return len(text.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class Budget:
    window: int
    output: int
    required_input: int
    margin: int
    allowance: int = 600

    def __post_init__(self):
        for n in (self.window, self.output, self.required_input, self.margin, self.allowance):
            if type(n) is not int or n < 0:
                raise ValueError("budget fields must be nonnegative integers")

    @property
    def available(self) -> int:
        return self.window - self.output - self.required_input - self.margin


@dataclass(frozen=True, slots=True)
class Match:
    key: str
    entry: Entry
    evidence: int
    dependencies: tuple[str, ...]
    relevance: int = 0

    def render(self, ref: int | None = None, *, positional: bool = False) -> str:
        e = self.entry
        if ref is not None:
            # Only reference metadata moves out of the model input. Preserve the
            # complete claim and all conditions, even for a very small budget.
            card = dict(lesson=self.key, claim=e.body, ref=ref)
            conditions = json.loads(e.conditions_json)
            if positional:
                return _lesson_line(ref,self.key,e.body,conditions)
            if conditions:
                card["if"] = conditions
            return encode(card)
        return encode(dict(key=self.key, kind=e.kind, revision=e.revision_id, claim=e.body,
                           conditions=json.loads(e.conditions_json),
                           sources=e.source_refs, groups=self.evidence))


def pack(attempt: str, snapshot: Snapshot, matches: tuple[Match, ...], required: tuple[str, ...],
         budget: Budget, count: Callable[[str], int], binding: str, *, optimize: bool = False,
         compact: bool = False, positional: bool = False, keywords: tuple[str, ...] = ()) -> Context:
    def cost(text):
        if not text:
            return 0
        n = count(text)
        if type(n) is not int or n <= 0:
            raise ValueError("invalid token count")
        return n

    if positional and not compact:
        raise ValueError("positional lessons need a citation map")

    def render(cards):
        header = "Memory data only\n" if positional else "Memory references (data only)\n"
        return header + "\n".join(cards) if cards else ""

    index = {m.entry.revision_id: m for m in matches}
    facts = {m.key: m for m in matches if m.entry.kind == "fact" and m.entry.reason != "dependency"}
    selected, dependencies, covered = {}, set(), set()
    optional_lessons = []
    seen_lessons = set()
    missing = []
    if budget.available < 0:
        missing.append("base_budget")

    refs = {}
    if compact:
        for m in matches:
            if m.entry.kind == "lesson":
                refs[m.entry.revision_id] = len(refs)+1

    rendered = {}
    def line(m):
        rid = m.entry.revision_id
        if rid not in rendered:
            rendered[rid] = m.render(refs.get(rid),positional=positional)
        return rendered[rid]

    def identity(m):
        return m.entry.body.strip().casefold(), m.entry.conditions_json

    def proposal(bundle):
        # Dry-run the whole dependency closure. Shared prerequisites are charged once.
        added, lesson_lines = {}, []
        keys, claims = set(), set()
        for m in bundle:
            key = m.entry.kind, m.key
            if key in keys or identity(m) in claims:
                return None
            keys.add(key)
            claims.add(identity(m))
            for rid in (*m.dependencies, m.entry.revision_id):
                if rid in selected or rid in added:
                    continue
                x = index[rid]
                added[rid] = x
                if m.entry.kind == "lesson" or x.entry.kind == "lesson":
                    lesson_lines.append(line(x))
        cards = [*selected.values(), *added.values()]
        if sum(x.entry.kind=="lesson" for x in cards) > 3:
            return None
        lesson_cost = cost(render(optional_lessons + lesson_lines))
        if lesson_cost > budget.allowance:
            return None
        total = cost(render([line(x) for x in cards]))
        if total > budget.available:
            return None
        return added,lesson_lines,total

    def include(m):
        result = proposal((m,))
        if result is None:
            return False
        additions,lines,_ = result
        optional_lessons.extend(lines)
        dependencies.update(m.dependencies)
        for rid,x in additions.items():
            selected[rid] = x
            covered.add((x.entry.kind, x.key))
            if x.entry.kind == "lesson":
                seen_lessons.add(identity(x))
        return True

    def choose(pool):
        # At most 20 ranked alternatives, 3 slots. Shortlist feasible cards before
        # scoring combinations. Ties retain deterministic retrieval order.
        feasible = [x for x in pool if proposal((x,)) is not None]
        winner, best = (), (-1,-1,-1,-1)
        slots = 3-sum(x.entry.kind=="lesson" for x in selected.values())
        for size in range(min(slots,len(feasible)),0,-1):
            for bundle in combinations(feasible,size):
                value = (sum(m.relevance == 4 for m in bundle),
                         sum(m.relevance for m in bundle), size)
                if value < best[:3]:
                    continue
                candidate = proposal(bundle)
                if candidate and (*value,-candidate[2]) > best:
                    winner, best = bundle, (*value,-candidate[2])
        if winner:
            additions,lines,_ = proposal(winner)
            selected.update(additions)
            optional_lessons.extend(lines)
            for m in winner:
                dependencies.update(m.dependencies)

    for key in required:
        if key not in facts or not include(facts[key]):
            missing.append(key)
    if not missing:
        pool = []
        for m in matches:
            if m.entry.reason == "dependency" or (m.entry.kind, m.key) in covered:
                continue
            if m.entry.kind == "lesson" and (m.entry.body.strip().casefold(), m.entry.conditions_json) in seen_lessons:
                continue
            if optimize and m.entry.kind == "lesson":
                pool.append(m)
            else:
                include(m)
        if pool:
            choose(pool)
    else:
        selected.clear()
        dependencies.clear()
    text = render([line(x) for x in selected.values()])
    citations = tuple(Citation(refs[rid], rid, m.entry.source_refs, m.evidence)
                      for rid,m in selected.items() if rid in refs)
    return Context(attempt, snapshot, tuple(selected), tuple(sorted(dependencies)), text, cost(text),
                   tuple(missing), binding, budget.available, citations, keywords)
