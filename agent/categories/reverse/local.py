"""Local reverse evaluation. Each attempt owns its resources and history."""

from agent.local_benchmarks import registered_fixture
from agent.local_trial import Trial, local_python, read_cards
from agent.loop import solve
from agent.tools.bin import disassemble_tool, run_binary_tool, strings_tool, triage_tool
from .target import ReverseTarget
from agent.categories.reverse.challenges import crackme_serial, crackme_xor, crackme_z3, custom_vm, run_me

CHALLENGES = {
    "run_me": run_me,
    "crackme_xor": crackme_xor,
    "crackme_serial": crackme_serial,
    "crackme_z3": crackme_z3,
    "custom_vm": custom_vm,
}


def accepts(spec):
    return registered_fixture(spec, "reverse", CHALLENGES)


def run_spec(spec, **options):
    if not accepts(spec):
        raise ValueError("expected a registered local reverse fixture")
    return run(CHALLENGES[spec["name"]], spec["known_flag"], **options)


def run(module, expected, *, on_event=None, **options):
    trial = Trial("reverse", ("triage", "strings", "disassemble", "run_binary"), on_event)
    with trial.phase("compile", "编译本地样例"):
        target = module.make(expected)
    try:
        with trial.phase("inspect", "检查本地样例"):
            if not isinstance(target, ReverseTarget) or not target.binary.is_file():
                raise ValueError("missing compiled fixture")
            binary = target.binary
            tools = [triage_tool(binary), strings_tool(binary), disassemble_tool(binary),
                     run_binary_tool(binary), local_python(), trial.history_tool()]
            prompt = read_cards(__file__, "sample", "evidence")
            result = solve(tools, prompt, module.DESCRIPTION,
                           on_event=trial.observer("inspect"), **options)
        trial.review("样例结果校验", result, expected)
        return result
    finally:
        target.cleanup()
