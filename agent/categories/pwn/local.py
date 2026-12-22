"""Evaluation policy exclusively for the in-memory Python process fixtures."""

from collections import Counter
from pathlib import Path

from agent.local_benchmarks import stage
from agent.loop import Tool, solve
from agent.tools.process import process_tool
from agent.tools.sandbox import python_tool

from .challenges import (
    canary_bypass, format_leak, integer_overflow, off_by_one, overflow_auth,
    ret2win, shellcode, use_after_free,
)
from .process import Process


SIMULATED = {module.__name__.split(".")[-1]: module for module in (
    overflow_auth, ret2win, format_leak, integer_overflow, canary_bypass,
    shellcode, use_after_free, off_by_one,
)}


def accepts(spec):
    return (spec.get("name") in SIMULATED and spec.get("known_flag") is not None
            and spec.get("category") == "pwn"
            and not any(spec.get(key) for key in (
                "manual", "ctf2_token", "targets", "urls", "remote_service", "attachments")))


def local_prompt():
    root = Path(__file__).with_name("local_skills")
    rules = [root.joinpath(name).read_text(encoding="utf-8").strip()
             for name in ("evaluation.md", "history.md")]
    return "\n\n".join(["你正在参加本地 Pwn 模拟进程评测。", *rules])


class RunMemory:
    kinds = ("returned", "error", "crashed")

    def __init__(self):
        self.counts = Counter()

    def observe(self, event):
        if event.get("type") != "tool_result" or event.get("tool") != "send_input":
            return
        output = str(event.get("output", ""))
        kind = "returned"
        if output.startswith("[process crashed]"):
            kind = "crashed"
        elif output.startswith("Error:"):
            kind = "error"
        self.counts[kind] += 1

    def recall(self, args):
        selected = args.get("kind")
        return ", ".join(f"{k}={self.counts[k]}" for k in self.kinds
                         if not selected or k == selected)


def run_spec(spec, **options):
    if not accepts(spec):
        raise ValueError("expected a registered simulated Pwn task")
    module = SIMULATED[spec["name"]]
    expected = spec["known_flag"]
    return run_fixture(module.make(expected), module.DESCRIPTION, expected, **options)


def run_fixture(proc, description, expected, *, on_event=None, **options):
    if not isinstance(proc, Process) or hasattr(proc, "binary"):
        raise ValueError("expected a simulated Process")
    emit = on_event or (lambda event: None)
    memory = RunMemory()

    def observe(event):
        memory.observe(event)
        emit(dict(event, role_id="pwn-local", node="pwn-local"))

    with stage(emit, "pwn-setup", "模拟进程检查"):
        prompt = local_prompt()
        history = Tool("local_process_history", "查询本轮模拟调用计数。",
                       {"type": "object", "properties": {
                           "kind": {"type": "string", "enum": list(memory.kinds)}}},
                       memory.recall, flag_source=False)
        tools = [process_tool(proc), python_tool(allow_network=False), history]
    with stage(emit, "pwn-local", "模拟进程评测"):
        result = solve(tools, prompt, description, on_event=observe, **options)
    with stage(emit, "pwn-review", "模拟结果核对"):
        verdict = "通过" if result.flag == expected else "未通过"
        emit({"type": "message", "from": "模拟结果核对", "node": "pwn-review",
              "text": f"本地校验{verdict}。{memory.recall({})}"})
    return result
