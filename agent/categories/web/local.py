"""Local benchmark policy. No platform roles, skill catalog or persistent lessons."""

from collections import deque
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from agent.attachments import prepare_attachments
from agent.local_benchmarks import stage
from agent.loop import Tool, solve
from agent.tools.http import http_tool, new_http_client
from agent.tools.sandbox import python_tool


def accepts(spec):
    from .registry import CHALLENGES
    return (spec.get("name") in CHALLENGES
            and not any(spec.get(k) for k in ("targets", "urls", "remote_service")))


def run_spec(spec, **options):
    from .registry import CHALLENGES
    from .fixtures import close_fixture, start_fixture

    challenge = CHALLENGES[spec["name"]]
    fixture = start_fixture(challenge, spec["known_flag"])
    try:
        return run_fixture(fixture, challenge.DESCRIPTION, spec["known_flag"],
                           attachments=spec.get("attachments"), **options)
    finally:
        close_fixture(fixture)


def run_fixture(fixture, description, expected, *, attachments=None, **options):
    server, url = fixture
    if url != f"http://127.0.0.1:{server.server_port}":
        raise ValueError("fixture URL does not match its server")
    with ExitStack() as resources:
        workdir = Path(resources.enter_context(TemporaryDirectory(prefix="web-local-")))
        _, block = prepare_attachments(workdir, attachments or [])
        tools, system = prepare(url, workdir, resources)
        user = f"{block}Challenge description: {description}"
        return _run(tools, system, user, expected, **options)


class RunMemory:
    """Only record status codes. Never retain headers, bodies or user data."""

    def __init__(self):
        self.statuses = deque(maxlen=32)

    def observe(self, event):
        if event.get("type") == "tool_result" and event.get("tool") == "http_request":
            parts = str(event.get("output", "")).split(maxsplit=2)
            if len(parts) >= 2 and parts[0] == "HTTP" and parts[1].isdigit():
                self.statuses.append(parts[1])

    def recall(self, args):
        code = str(args.get("status", ""))
        return ", ".join(s for s in self.statuses if not code or s == code) or "(empty)"


def local_prompt():
    # Explicit bindings keep unrelated cards out, including newly imported ones.
    root = Path(__file__).with_name("local_skills")
    cards = [(root / name).read_text(encoding="utf-8").strip()
             for name in ("evaluation.md", "history.md")]
    return "\n\n".join(["你正在参加本地 Web 模拟评测。", *cards])


def prepare(url, workdir, resources):
    parsed = urlsplit(url)
    if not parsed.port or url != f"http://127.0.0.1:{parsed.port}":
        raise ValueError("expected a local Web fixture")
    client = resources.enter_context(new_http_client())
    return [http_tool(url, client), python_tool(workdir, allow_network=False)], local_prompt()


def _run(tools, system, user, expected, *, on_event=None, **options):
    emit = on_event or (lambda event: None)
    memory = RunMemory()

    def observe(event):
        memory.observe(event)
        emit(dict(event, role_id="web-local", node="web-local"))

    recall = Tool("local_http_history", "本轮 HTTP 状态码，可按状态码过滤。",
                  {"type": "object", "properties": {"status": {"type": "string"}}},
                  memory.recall, flag_source=False)
    with stage(emit, "web-local", "Web 本地执行"):
        result = solve([*tools, recall], system, user, on_event=observe, **options)
    with stage(emit, "web-review", "本地结果核对"):
        verdict = "通过" if result.flag == expected else "未通过"
        emit({"type": "message", "from": "本地结果核对", "node": "web-review",
              "text": f"本地校验{verdict}。HTTP 状态（最近 32 条） {memory.recall({})}"})
    return result
