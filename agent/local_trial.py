"""Stateless helpers and per-attempt event accounting for local evaluations."""

from collections import Counter
from pathlib import Path

from agent.local_benchmarks import stage
from agent.loop import Tool
from agent.tools.sandbox import python_tool


def read_cards(module_file, *names):
    root = Path(module_file).with_name("local_skills")
    return "\n\n".join((root / f"{name}.md").read_text(encoding="utf-8").strip()
                       for name in names)


def local_python(workdir=None):
    tool = python_tool(workdir, allow_network=False)
    tool.description = "在本地评测子进程中运行 Python，限制运行时间并请求禁网。"
    if workdir is not None:
        tool.description += "本题工作目录在调用间保留。"
    return tool


class Trial:
    """Only store counts of explicitly selected tools. Never retain tool content."""

    def __init__(self, category, tracked, on_event):
        self.category = category
        self.tracked = tuple(tracked)
        self.counts = Counter()
        self.emit = on_event or (lambda event: None)

    def phase(self, suffix, label):
        return stage(self.emit, f"{self.category}-{suffix}", label)

    def observer(self, suffix):
        node = f"{self.category}-{suffix}"

        def observe(event):
            tool = event.get("tool")
            if event.get("type") == "tool_result" and tool in self.tracked:
                self.counts[tool] += 1
            self.emit(dict(event, node=node, role_id=node))

        return observe

    def recall(self, args):
        selected = args.get("tool")
        return ", ".join(f"{name}={self.counts[name]}" for name in self.tracked
                         if not selected or selected == name)

    def history_tool(self):
        return Tool(f"local_{self.category}_history", "按工具查询本次评测的调用次数。",
                    {"type": "object", "properties": {
                        "tool": {"type": "string", "enum": list(self.tracked)}}},
                    self.recall, flag_source=False)

    def review(self, label, result, expected):
        with self.phase("review", label):
            verdict = "通过" if result.flag == expected else "未通过"
            self.emit({"type": "message", "from": label, "node": f"{self.category}-review",
                       "text": f"本地校验{verdict}。{self.recall({})}"})


def evaluate_local(challenges, names, run):
    """Reuse the existing benchmark without constructing resources outside the trial."""
    from agent.evaluate import benchmark

    def attempt(case, description, on_event=None):
        module, expected = case
        return run(module, expected, on_event=on_event)

    return benchmark(challenges, names, make=lambda module, flag: (module, flag), solve=attempt)
