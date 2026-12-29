"""agent 层不得 import backend（依赖方向 backend → agent 单向）。

红锚测试：当前 agent/memory.py 仍 import backend，Task 6 退役 legacy 教训层后转绿。
"""
from pathlib import Path

AGENT = Path(__file__).resolve().parent


def _sources():
    for p in AGENT.rglob("*.py"):
        if "test" in p.stem or p.name.startswith("test_"):
            continue
        yield p


def _violations():
    return [f"{p.relative_to(AGENT)}: {s.strip()}" for p in _sources()
            for s in p.read_text(errors="replace").splitlines()
            if s.strip().startswith(("from backend", "import backend"))]


def test_agent_has_no_backend_import():
    v = _violations()
    assert v == [], "agent 层非测试文件不得 import backend:\n" + "\n".join(v)


if __name__ == "__main__":
    test_agent_has_no_backend_import()
    print("PASS no-backend-import test")
