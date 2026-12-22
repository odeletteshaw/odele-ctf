"""Local forensics evaluation. Each attempt owns its resources and history."""

from agent.local_benchmarks import registered_fixture
from agent.local_trial import Trial, local_python, read_cards
from agent.loop import solve
from .workspace import Workspace
from agent.categories.forensics.challenges import gzip_nested, http_chunked, image_lsb, large_blob, magic_bytes, pcap_stream, polyglot, trailing_data, wav_lsb, zip_nested


CHALLENGES = {
    "trailing_data": trailing_data,
    "zip_nested": zip_nested,
    "pcap_stream": pcap_stream,
    "wav_lsb": wav_lsb,
    "large_blob": large_blob,
    "magic_bytes": magic_bytes,
    "gzip_nested": gzip_nested,
    "polyglot": polyglot,
    "image_lsb": image_lsb,
    "http_chunked": http_chunked,
}


def accepts(spec):
    return registered_fixture(spec, "forensics", CHALLENGES)


def run_spec(spec, **options):
    if not accepts(spec):
        raise ValueError("expected a registered local forensics fixture")
    return run(CHALLENGES[spec["name"]], spec["known_flag"], **options)


def run(module, expected, *, on_event=None, **options):
    trial = Trial("forensics", ("run_python",), on_event)
    with trial.phase("prepare", "准备取证材料"):
        target = module.make(expected)
    workspace = target if isinstance(target, Workspace) else None
    try:
        mode = "workspace" if workspace else "inline"
        with trial.phase(mode, "工作目录取证" if workspace else "内嵌材料取证"):
            tools = [local_python(workspace.dir if workspace else None), trial.history_tool()]
            prompt = read_cards(__file__, "evidence", mode)
            result = solve(tools, prompt, module.DESCRIPTION if workspace else target,
                           on_event=trial.observer(mode), **options)
        trial.review("取证结果核对", result, expected)
        return result
    finally:
        if workspace:
            workspace.cleanup()
