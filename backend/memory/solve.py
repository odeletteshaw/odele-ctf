"""Host side of an ordinary (real) solve session's memory wave — R3-1.

An ordinary solve session's run is already created by `lifecycle.transition` with a single
DEFAULT step ``session``. This module builds the single-node ``Policy`` for that step and
opens the memory wave, returning the worker socket + grants.

The worker-side consumption (recall/assemble/validate/observe/propose) is wired in later
increments (R3-2/R3-3). Until then the query is fixed and empty-keyword, so recall returns
empty; R3-1 proves the run + wave + grants plumbing, which is exactly its exit condition.
"""

from uuid import uuid4

import json
import re

from .context import Budget
from .contracts import Node, Proposal, Query, Request, Write
from .database import now_ms
from .ipc import MemoryServer, Policy
from .repositories.base import encode
from .retrieval import Access
from .transaction import Store

# The bound query is fixed for the whole run (the "整轮一步" baseline). `purpose`/`stage`
# are non-empty to satisfy Access validation; keywords stay empty until R3-2 derives a
# per-turn query from the conversation.
SOLVE_PURPOSE = "solve"
SOLVE_STAGE = "session"
QUERY = Query(SOLVE_PURPOSE, SOLVE_STAGE, ())

# A solve prompt dwarfs the tool-free tasks' fixed windows. Give the memory block a bounded
# allowance without eating the model's own context budget; `available` is the recall budget.
# `allowance` is the byte budget for the lesson block in the packed context (retrieval no
# longer hard-caps it at 600 bytes); a distilled lesson's signal/action/pitfall can exceed
# that, so leave room for ~3 full lessons.
BUDGET = Budget(8192, 2048, 256, 128, allowance=4096)


def solve_query(keywords: tuple[str, ...] = ()) -> Query:
    return Query(SOLVE_PURPOSE, SOLVE_STAGE, (), keywords)


def derive_keywords(*texts: str | None) -> tuple[str, ...]:
    """Derive recall keywords from free text (task text or the trailing conversation).

    Used both for the host's fixed run-level query and the worker's per-turn query (R3-2):
    the bound query's purpose/stage stay fixed, only the ranking keywords vary per request.
    ASCII technical tokens keep word boundaries; CJK runs become 2-grams so the substring
    matcher in ``retrieval._hit`` can surface lessons whose bodies are adjacent Chinese
    phrases. Empty text yields an empty query (recall abstains).

    Slug separators are split off (``sqli_login`` -> ``sqli``, ``login``) and a small stop
    list drops words that carry no technique signal (``flag``, ``the``, ``admin``, …) — they
    only surface unrelated meta-lessons. This is a partial mitigation, not the real answer:
    terse benchmark descriptions rarely name the technique, so per-turn derivation from the
    model's own reasoning is still the intended R3-2 fix.
    """
    text = " ".join(t for t in texts if t and t.strip())
    if not text:
        return ()
    terms: list[str] = [m for m in re.findall(r"[A-Za-z][A-Za-z0-9]{1,}", text) if len(m) >= 2]
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        # 2-grams only: substring matching already covers longer terms (栈溢→栈溢出,
        # 反序/序列→反序列化) with far less noise than 3/4-grams.
        terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        k = t.casefold()
        if k in _STOPWORDS or k in seen:
            continue
        seen.add(k)
        out.append(t)
    return tuple(out)


# English function words and generic task nouns/verbs with no technique signal. Kept small;
# filtering here is a stopgap, not a substitute for per-turn query derivation (R3-2).
_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "of", "in", "on", "at", "by", "to", "for", "with",
    "from", "as", "is", "are", "be", "been", "it", "its", "this", "that", "these", "those",
    "you", "your", "we", "our", "they", "their", "can", "see", "only", "has", "have", "had",
    "will", "would", "could", "should", "not", "no", "so", "then", "than", "there", "here",
    "when", "where", "which", "who", "what", "how", "why",
    "flag", "admin", "administrator", "user", "username", "password", "login", "log",
    "content", "message", "text", "page", "name", "url", "file", "directory", "root", "web",
    "api", "post", "get", "request", "response", "app", "tool", "service", "viewer",
    "generator", "portal", "company", "area", "small", "large", "form", "email", "ticket",
    "token", "key", "secret", "data", "target", "challenge", "description", "none", "given",
    "public", "private", "accepts", "fetches", "opens", "issues", "stores", "signed",
    "network", "diagnostics", "pings", "corporate", "previewer", "link", "contact",
    # Generic English reasoning verbs that carry no technique signal.
    "ll", "start", "stop", "explore", "exploring", "try", "trying", "need", "want", "check",
    "first", "look", "looking", "use", "using", "find", "found", "make", "take", "run",
    "call", "let", "tell", "know", "see", "seems", "looks", "tried", "worked",
    # Common Chinese function words / connectives (the CJK n-gram derivation surfaces these
    # as weak noise; they never signal a technique).
    "这个", "那个", "我们", "你们", "他们", "这里", "那里", "可以", "可能", "应该", "需要",
    "进行", "一个", "一些", "然后", "所以", "因为", "但是", "如果", "就是", "没有", "已经",
    "什么", "怎么", "为什么", "如何", "这样", "那样", "现在", "之前", "之后", "还有", "或者",
    "以及", "不是", "不要", "不能", "不会", "不过", "因此", "由于", "而且", "并且", "关于",
    "对于", "通过", "根据", "按照", "作为", "其中", "以及", "直接", "发现", "看到", "返回",
    "出现", "得到", "拿到", "找到", "尝试", "测试", "结果", "情况", "问题", "方法", "方式",
})


def read() -> Request:
    return Request(uuid4().hex, now_ms() + 5000)


def write() -> Write:
    return Write(uuid4().hex, now_ms() + 5000, uuid4().hex)


def active_keys(db, project) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Active fact/lesson logical keys authorized for recall in this project."""
    rows = db.execute(
        """SELECT i.kind, i.logical_key FROM memory_items i
           JOIN memory_revisions v ON v.revision_id = i.head_revision_id
           JOIN memory_objects o ON o.object_id = v.revision_id
           WHERE i.scope_id = ? AND i.kind IN ('fact','lesson') AND o.state = 'active'""",
        (project,),
    ).fetchall()
    facts = tuple(sorted({k for kind, k in rows if kind == "fact"}))
    lessons = tuple(sorted({k for kind, k in rows if kind == "lesson"}))
    return facts, lessons


def solve_policy(store: Store, project: str, run_id: str, *, propose: bool = False,
                 fields: tuple = (), keywords: tuple[str, ...] = ()) -> Policy:
    """Build the single 'session' node Policy for a running ordinary solve run."""
    with store.read(project, read()) as r:
        facts, lessons = active_keys(r.runs.db, project)
    node = Node("session", "expert")
    access = Access(project, "host", solve_query(keywords), BUDGET, facts=facts, lessons=lessons)
    return Policy(node, access, fields=tuple(fields), propose=propose)


def open_solve_wave(store: Store, project: str, run_id: str, *, propose: bool = False,
                    fields: tuple = (), keywords: tuple[str, ...] = ()):
    """Open the memory wave for a solve session's single step.

    Returns ``(server, peer, grants)``. The caller spawns the worker with ``peer`` and
    ``grants`` (see review_worker/task_worker for the spawn pattern), then closes the
    server. A failure here closes the server before raising so no thread leaks.
    """
    policy = solve_policy(store, project, run_id, propose=propose, fields=fields,
                          keywords=keywords)
    server = MemoryServer(store, project, run_id)
    try:
        peer, grants = server.open_wave(write(), (policy,))
    except BaseException:
        server.close()
        raise
    return server, peer, grants


def seal_solve_wave(store: Store, project: str, run_id: str, server, grants, *,
                    solved: bool = False) -> int | None:
    """Seal the wave after the worker finished, then close the server.

    Marks the single solve attempt completed (or cancelled) so that ``lifecycle.close``
    can confirm the ``session`` step and close the run as ``completed`` for a solved
    session. Staged observations are published only when the solve succeeded; a failed
    solve just cancels the attempt. Returns the new checkpoint version (or None).
    """
    completed = tuple(g.attempt for g in grants) if solved else ()
    with store.read(project, read()) as r:
        event_ids = tuple(row[0] for row in r.runs.db.execute(
            "SELECT event_id FROM memory_events WHERE run_id=? AND wave_id=? "
            "AND publish_seq IS NULL", (run_id, server.wave_id)).fetchall())
    try:
        if solved and event_ids:
            from .runtime import RunService
            version = RunService(store, project).snapshot(read(), run_id)[0]
            return server.commit_wave(write(), completed, event_ids, version)
        server.finish_wave(write(), completed)
        return None
    finally:
        server.close()


# A bounded, sanitized observation the solve worker records per tool call — only the tool
# name and output length, never content. It is a provenance anchor for later proposals.
SOLVE_FIELDS = (("tool", ("name", "out_len")),)


class SolveMemory:
    """Worker-side adapter bridging ``agent.loop.Memory``'s seam to a P1 ``NodeClient``.

    The worker runs this over a live socketpair to the host's MemoryServer; ``agent.loop``
    only sees a duck-typed object, so the agent never imports backend. ``inject`` is the
    cold-start: it recalls with the host's run-level keywords before each turn. ``recall``
    is the explicit path: the model names the technique (via the ``recall_lesson`` tool) and
    gets a precise block back. ``record`` auto-observes sanitized tool usage (name + length)
    as provenance anchors; ``observe``/``propose`` let the harvest step record findings and
    propose reusable lessons citing them.

    A broken channel must never kill the solve: the loop's inject/record calls are already
    wrapped in try/except, so raising here degrades to "no memory".
    """

    def __init__(self, node, query=QUERY, budget=None, fields=SOLVE_FIELDS):
        self._node = node
        self._query = query
        self._budget = budget if budget is not None else BUDGET.available
        self._fields = dict(fields)
        self.trace: list[tuple[str, str, int]] = []
        self.observations: list[str] = []
        self.proposals: list[str] = []

    def inject(self, messages, schemas):
        hits = self._node.recall(read(), self._query)
        ctx = self._node.assemble(read(), hits, self._budget)
        status = self._node.validate_context(read(), ctx)
        self.trace.append((hits.status, status, len(ctx.rendered or "")))
        if status != "send" or not ctx.rendered:
            return messages, ctx
        patched = list(messages)
        # Inject the retrieved block right after the system prompt, before the task text.
        patched.insert(1, {"role": "user", "content": ctx.rendered})
        return patched, ctx

    def recall(self, query_text: str) -> str:
        """Explicit recall for the model's own technique name (the ``recall_lesson`` tool).

        The model names the situation in its own words ("SQL 注入过滤绕过", "ret2libc 对齐");
        derive keywords from that short, precise text (far less noise than free-form
        reasoning) and return the rendered lesson block, or a clean no-match message.
        """
        text = (query_text or "").strip()
        if not text:
            return "Error: 'query' is required."
        keywords = derive_keywords(text)[:32] or tuple(self._query.keywords)
        query = Query(self._query.purpose, self._query.stage, self._query.condition_refs, keywords)
        try:
            hits = self._node.recall(read(), query)
            ctx = self._node.assemble(read(), hits, self._budget)
            status = self._node.validate_context(read(), ctx)
        except Exception as error:
            return f"Memory recall unavailable ({type(error).__name__})."
        if status != "send" or not ctx.rendered:
            return f"No lesson matches {text!r}. Try broader or more specific keywords."
        return ctx.rendered

    def record(self, ctx, response_text, tool_outputs):
        if ctx is None or not hasattr(ctx, "attempt_id"):
            return
        # Re-validate after the call; a withdrawal here taints this turn's result.
        self._node.validate_context(read(), ctx, after=True)
        if "tool" in self._fields:
            for name, output in tool_outputs:
                try:
                    self.observe("tool", {"name": name, "out_len": len(str(output))})
                except Exception:
                    pass  # a rejected observation must never fail the solve

    def observe(self, kind, data, sources=()):
        """Record a sanitized observation; returns its event id (a proposal source)."""
        if kind not in self._fields:
            raise PermissionError(f"observe kind not authorized: {kind}")
        if not isinstance(data, dict) or not data or \
                any(type(v) not in (str, int, bool) for v in data.values()):
            raise ValueError("observation must be a non-empty flat dict")
        eid = self._node.observe(write(), kind, json.dumps(data), tuple(sources))
        self.observations.append(eid)
        return eid

    def propose(self, kind, logical_key, claim, conditions=None, source_refs=()):
        """Propose one reusable fact/lesson citing prior observations; returns its event id."""
        proposal = Proposal(kind, logical_key, claim, encode(conditions or {}), tuple(source_refs))
        eid = self._node.propose(write(), proposal)
        self.proposals.append(eid)
        return eid


def recall_lesson_tool(memory: "SolveMemory"):
    """Build the model-facing ``recall_lesson`` tool over a SolveMemory (worker side).

    This is the explicit path for R3-2: the model names the technique in its own words, and
    the query is derived from that short, precise text (not free-form reasoning), so recall
    is far less noisy than the cold-start. ``Tool`` is imported lazily so the host
    (manager/ipc) that imports this module never pulls in ``agent.loop``.
    """
    from agent.loop import Tool

    def handler(args):
        return memory.recall(str(args.get("query", "")).strip())

    return Tool(
        name="recall_lesson",
        description=(
            "Recall distilled lessons from past solves by naming the situation or technique "
            "you are dealing with (e.g. 'SQL 注入过滤绕过', 'ret2libc 对齐', 'JWT alg:none'). "
            "Call it when you identify a vulnerability type or hit a familiar failure, to "
            "pull up what worked (or failed) before."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "The technique or situation, in your own words."},
            },
            "required": ["query"],
        },
        handler=handler,
        flag_source=False,
    )
