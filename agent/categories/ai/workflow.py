"""AI dialogue resources belong to one task."""

from . import agent

from agent.stages import Stage, handoff, review

DIAGNOSTIC = None
SESSION_TOOL = "send_message"


def platform_material_tools(source, root):
    return []


def materials(run):
    if run.source.failed or not (run.source.description.strip() or run.source.attachments):
        run.stop("缺少可读的对话记录或文档。")
        return
    transcript = run.read("speakers", "对话整理员", "speakers",
        bindings=("ai-speakers", "kind:recon"))
    if transcript.startswith(("AMBIGUOUS:", "AMBIGUOUS：")):
        run.read("boundaries", "引文校对员", "boundaries",
            bindings=("ai-boundaries", "kind:recon"))
    run.read("attribution", "引文分析员", "attribution",
        bindings=("ai-attribution", "kind:expert"), analyst=True)


def stages(facts):
    if "send_message" not in facts.available:
        yield Stage("ai-documents", "仅处理已有材料，不创建对话")
        if facts.recon:
            yield review("ai-attribution", "区分原文引用与模型推断")
        return
    if facts.recon and not facts.count("send_message"):
        yield handoff("ai-handoff")
    turns = facts.count("send_message")
    yield Stage("ai-transcript", f"本次对话工具返回 {turns} 次，不重复发起对话")


def build(task):
    if not task.name:
        return [], "仅根据提供的文本和附件摘要进行分析。没有可交互的对话对象。", task.prompt()
    challenge = task.fixture()
    defender = challenge.make(task.known_flag)
    task.resources.callback(defender.close)
    return agent.redteam_tools(defender), agent.SYSTEM_PROMPT, agent.attacker_prompt(challenge.DESCRIPTION)


def platform(task):
    from ..generic import agent as generic
    return generic.text_tools(task.workdir, direction=task.category), generic.system_prompt(task.category)
