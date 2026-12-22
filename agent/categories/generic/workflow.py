"""Fallback for directions without a dedicated task builder."""

from . import agent

from agent.stages import Stage, handoff

DIAGNOSTIC = None


def stages(facts):
    if facts.recon:
        yield handoff("generic-handoff")
    yield Stage("generic-summary", f"本次记录可信工具返回 {len(facts.results)} 次")


def build(task):
    if task.targets:
        client = agent.new_http_client()
        task.resources.callback(client.close)
        tools = agent.target_tools(task.targets, client, task.workdir, direction=task.category)
    else:
        tools = agent.text_tools(task.workdir, direction=task.category)
    return tools, agent.system_prompt(task.category), task.prompt()


def platform(task):
    return agent.text_tools(task.workdir, direction=task.category), agent.system_prompt(task.category)
