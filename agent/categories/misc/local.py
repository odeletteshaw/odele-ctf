"""Local misc evaluation. Each attempt owns its resources and history."""

from agent.local_benchmarks import registered_fixture
from agent.local_trial import Trial, local_python, read_cards
from agent.loop import solve
from agent.tools.ctc import ctc_decode_tool
from agent.categories.misc.challenges import brainfuck, compression_layers, morse, pyjail, xor_sequence

CHALLENGES = {
    "brainfuck": brainfuck,
    "compression_layers": compression_layers,
    "xor_sequence": xor_sequence,
    "morse": morse,
    "pyjail": pyjail,
}


def accepts(spec):
    return registered_fixture(spec, "misc", CHALLENGES) and spec["name"] != "pyjail"


def run_spec(spec, **options):
    if not accepts(spec):
        raise ValueError("expected a registered local misc fixture")
    return run(CHALLENGES[spec["name"]], spec["known_flag"], **options)


def run(module, expected, *, on_event=None, **options):
    interactive = module is pyjail
    mode = "interactive" if interactive else "text"
    trial = Trial("misc", ("send_code" if interactive else "ctc_decode", "run_python"), on_event)
    with trial.phase("prepare", "准备杂项题面"):
        target = module.make(expected)
        if interactive:
            from .agent import code_tool
            tools = [code_tool(target), local_python()]
            user = module.DESCRIPTION
        else:
            tools = [local_python(), ctc_decode_tool()]
            user = target
        prompt = read_cards(__file__, "evaluation", mode)
    with trial.phase(mode, "受限交互评测" if interactive else "文本评测"):
        result = solve([*tools, trial.history_tool()], prompt, user,
                       on_event=trial.observer(mode), **options)
    trial.review("杂项结果核对", result, expected)
    return result
