"""Text task assembly."""

from agent.knowledge import with_techniques
from agent.tools.sandbox import python_tool
from agent.tools.ctc import ctc_decode_tool

from . import agent

from agent.stages import Stage, handoff, review

DIAGNOSTIC = None
SESSION_TOOL = "send_code"


def platform_material_tools(source, root):
    if source.attachments:
        return [python_tool(root, allow_network=False)]
    return [ctc_decode_tool()]


def materials(run):
    source = run.source
    if source.failed:
        run.stop("附件未全部取得，无法确定输入。")
    elif source.attachments:
        run.read("format", "格式登记员", "format",
            bindings=("misc-format", "kind:recon"))
        run.read("table", "文件整理员", "table",
            bindings=("misc-table", "kind:expert"), analyst=True, allowed=("run_python",))
    elif source.description.strip():
        lines = source.description.strip().splitlines()
        if len(lines) > 1:
            run.read("layout", "排版记录员", "layout",
                bindings=("misc-layout", "kind:recon"))
        if "电码" in source.description or "telegraph" in source.description.lower():
            run.read("dictionary", "字典查阅员", "dictionary",
                bindings=("misc-dictionary", "kind:expert"), analyst=True, allowed=("ctc_decode",))
        else:
            run.read("text", "文本分析员", "text",
                bindings=("misc-text", "kind:expert"), analyst=True)
    else:
        run.stop("没有可处理的文本或文件。")


def stages(facts):
    if facts.recon and not facts.count("send_code"):
        yield handoff("misc-handoff")
    if facts.count("send_code"):
        yield Stage("misc-interactive", "单独记录交互返回，不重复提交输入")
    elif facts.attachments:
        yield Stage("misc-files", f"附件输入 {facts.attachments} 份")
    else:
        yield Stage("misc-text", "文本输入，仅核对本轮记录")
    if facts.candidates > 1:
        yield review("misc-conflict", "标记候选结果冲突")


def build(task):
    description = task.fixture().make(task.known_flag) if task.name else task.description
    tools = [python_tool(task.workdir, allow_network=False), ctc_decode_tool()]
    return tools, with_techniques(agent.SYSTEM_PROMPT, task.category), task.prompt(description)


def platform(task):
    tools = [python_tool(task.workdir, allow_network=False), ctc_decode_tool()]
    return tools, with_techniques(agent.SYSTEM_PROMPT, task.category)
