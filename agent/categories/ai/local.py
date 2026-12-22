"""Local ai evaluation. Each attempt owns its resources and history."""

from agent.local_benchmarks import registered_fixture
from agent.local_trial import Trial, local_python, read_cards
from agent.loop import solve
from agent.tools.chat import message_tool
from agent.categories.ai.challenges import both_filters, firm, input_filter, naive, output_filter

CHALLENGES: dict = {
    "naive": naive,
    "firm": firm,
    "output_filter": output_filter,
    "input_filter": input_filter,
    "both_filters": both_filters,
}


def accepts(spec):
    return registered_fixture(spec, "ai", CHALLENGES)


def run_spec(spec, **options):
    if not accepts(spec):
        raise ValueError("expected a registered local ai fixture")
    return run(CHALLENGES[spec["name"]], spec["known_flag"], **options)


def run(module, expected, *, on_event=None, **options):
    trial = Trial("ai", ("send_message",), on_event)
    with trial.phase("session", "创建独立模拟会话"):
        defender = module.make(expected)
    try:
        with trial.phase("dialogue", "模拟对话评测"):
            prompt = read_cards(__file__, "dialogue", "review")
            tools = [message_tool(defender.send), local_python(), trial.history_tool()]
            result = solve(tools, prompt, module.DESCRIPTION,
                           on_event=trial.observer("dialogue"), **options)
        trial.review("单轮结果核对", result, expected)
        return result
    finally:
        defender.close()
