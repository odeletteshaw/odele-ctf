"""Web task assembly and local HTTP fixture ownership."""

from agent.categories.web import agent as web
from agent.categories.web.fixtures import close_fixture, start_fixture
from agent.knowledge import with_techniques

from agent.stages import Stage, handoff

DIAGNOSTIC = web.DIAGNOSTIC
ALLOW_FINDINGS = True


def accepts_materials(source):
    return source.documents_only


def platform_material_tools(source, root):
    return []


def materials(run):
    if run.source.failed or not (run.source.description.strip() or run.source.attachments):
        run.stop("缺少网页文档或页面摘录。")
        return
    if run.source.attachments or "<" in run.source.description:
        run.read("document", "页面整理员", "document",
            bindings=("web-document", "kind:recon"))
    run.read("content", "内容分析员", "content",
        bindings=("web-content", "kind:expert"), analyst=True)


def validate_input(source):
    if not (source.remote or source.named or source.description.strip() or source.attachments):
        return "未提供网页材料、题面或目标。"


def stages(facts):
    if facts.recon:
        yield handoff("web-handoff", explore=True)
    requests = facts.count("http_request", "http_batch")
    if requests:
        yield Stage("web-responses", f"HTTP 工具返回 {requests} 次，批量调用按一次记录")
    if facts.count("download_file"):
        yield Stage("web-downloads", f"下载工具返回 {facts.count('download_file')} 次")
    if not requests:
        yield Stage("web-no-response", "没有 HTTP 工具返回记录，不推断响应状态")


def build(task):
    description, targets = task.description, task.targets
    allow_network = task.allow_network and not task.name
    if task.name:
        challenge = task.fixture()
        description = challenge.DESCRIPTION
        fixture = start_fixture(challenge, task.known_flag)
        task.resources.callback(close_fixture, fixture)
        targets = [fixture[1]]

    client = web.new_http_client()
    task.resources.callback(client.close)
    tools = web.web_tools_multi(targets, client, task.workdir, allow_network=allow_network)
    listing = "\n".join(f"[{i}] {url}" for i, url in enumerate(targets))
    user = f"Targets:\n{listing}\n\n{task.prompt(description)}"
    return tools, with_techniques(web.SYSTEM_PROMPT, "web"), user


def platform(task):
    client = web.new_http_client()
    task.resources.callback(client.close)
    tools = web.web_tools_multi(task.platform["targets"], client, task.workdir, allow_network=True)
    return tools, with_techniques(web.SYSTEM_PROMPT, "web")
