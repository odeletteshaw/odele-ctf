"""Reverse task assembly and ownership of compiled fixtures."""

from agent.tools.files import find_elf
from agent.tools.sandbox import python_tool

from . import agent

from agent.stages import Stage, handoff, review

DIAGNOSTIC = None


def accepts_materials(source):
    return source.documents_only


def platform_material_tools(source, root):
    return []


def materials(run):
    if run.source.failed or not (run.source.description.strip() or run.source.attachments):
        run.stop("未提供可阅读的程序说明或输出样例。")
        return
    examples = run.read("examples", "样例整理员", "examples",
        bindings=("reverse-examples", "kind:recon"))
    if examples.startswith(("MULTIPLE:", "MULTIPLE：")):
        run.read("compare", "样例比对员", "compare",
            bindings=("reverse-compare", "kind:recon"))
    run.read("behavior", "行为说明员", "behavior",
        bindings=("reverse-behavior", "kind:expert"), analyst=True)


def validate_input(source):
    if source.failed:
        return "样本下载不完整，等待补齐原始文件。"
    if not (source.named or source.attachments or source.description.strip() or source.remote):
        return "没有可供检查的样本或说明。"


def stages(facts):
    if facts.recon:
        yield handoff("reverse-handoff")
    static = facts.count("disassemble")
    runtime = facts.count("run_binary")
    if static:
        yield Stage("reverse-static", f"静态记录 {static} 条")
    if runtime:
        yield Stage("reverse-runtime", f"运行记录 {runtime} 条")
    if static and runtime:
        yield review("reverse-compare", "核对静态记录与运行记录的一致性")
    elif not static and not runtime:
        yield Stage("reverse-no-sample", "无样本工具记录，不推断样本运行结果")


def build(task):
    from agent.tools import pwn_bin
    description = task.description
    if task.name:
        challenge = task.fixture()
        target = challenge.make(task.known_flag)
        task.resources.callback(target.cleanup)
        binary = target.binary
        description = challenge.DESCRIPTION
    else:
        binary = find_elf(task.workdir)
    tools = [python_tool(task.workdir, allow_network=task.allow_network)]
    if binary is not None:
        tools[:0] = [pwn_bin.disassemble_tool(binary), pwn_bin.run_binary_tool(binary)]
    return tools, agent.SYSTEM_PROMPT, task.prompt(description)


def platform(task):
    return [python_tool(task.workdir, allow_network=True)], agent.SYSTEM_PROMPT
