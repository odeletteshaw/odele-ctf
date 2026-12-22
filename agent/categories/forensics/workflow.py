"""Forensics owns the choice of inline or workspace material."""

from agent.knowledge import with_techniques
from agent.tools.sandbox import python_tool

from . import agent

from agent.stages import Stage, handoff, review

DIAGNOSTIC = None


def platform_material_tools(source, root):
    return [python_tool(root, allow_network=False)]


def materials(run):
    source = run.source
    if source.failed:
        run.stop("附件下载不完整，保留原始材料，等待补齐。")
    elif source.attachments:
        run.read("inventory", "材料登记员", "inventory",
            bindings=("forensics-inventory", "kind:recon"))
        if source.attachments > 1:
            run.read("sources", "来源整理员", "sources",
                bindings=("forensics-sources", "kind:recon"))
        run.read("evidence", "证据分析员", "evidence",
            bindings=("forensics-evidence", "kind:expert"), analyst=True, allowed=("run_python",))
    elif source.description.strip():
        run.read("inline", "题面取证员", "inline",
            bindings=("forensics-inline", "kind:expert"), analyst=True, allowed=("run_python",))
    else:
        run.stop("未收到题面或取证材料。")


def stages(facts):
    if facts.attachments:
        yield Stage("forensics-files", f"登记用户或平台附件 {facts.attachments} 份")
    else:
        yield Stage("forensics-inline", "无外部附件，单独记录题面和内置材料")
    if facts.recon:
        yield handoff("forensics-handoff")
    if facts.attachments > 1 and facts.count("run_python"):
        yield review("forensics-sources", "核对多份材料的出处与引用")
    if facts.attachments and not facts.count("run_python"):
        yield Stage("forensics-unread", "未见工作区工具返回，附件内容未经工具核对")


def build(task):
    description = task.description
    workspace = task.workdir
    system = agent.SYSTEM_PROMPT
    if task.name:
        challenge = task.fixture()
        material = challenge.make(task.known_flag)
        if hasattr(material, "dir"):
            task.resources.callback(material.cleanup)
            workspace = material.dir
            description = challenge.DESCRIPTION
            system = agent.WORKSPACE_SYSTEM_PROMPT
        else:
            description = material
    tools = [python_tool(workspace, allow_network=False)]
    return tools, with_techniques(system, task.category), task.prompt(description)


def platform(task):
    return [python_tool(task.workdir, allow_network=False)], agent.WORKSPACE_SYSTEM_PROMPT
