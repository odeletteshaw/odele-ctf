"""Select a registered benchmark without loading platform or team modules."""

from contextlib import contextmanager
from importlib import import_module


_RUNNERS = {name: f"agent.categories.{name}.local"
            for name in ("web", "pwn", "reverse", "misc", "forensics", "ai")}


def local_runner(spec):
    if (spec.get("ctf2_token") or spec.get("manual") or not spec.get("name")
            or spec.get("known_flag") is None):
        return None
    module = _RUNNERS.get(spec.get("category") or "web")
    if not module:
        return None
    runner = import_module(module)
    return runner.run_spec if runner.accepts(spec) else None


def registered_fixture(spec, category, challenges):
    """Only an internal named fixture, never an external service or input file."""
    return (spec.get("category") == category and spec.get("name") in challenges
            and spec.get("known_flag") is not None
            and not any(spec.get(k) for k in (
                "manual", "ctf2_token", "targets", "urls", "remote_service", "attachments")))


@contextmanager
def stage(emit, node, name):
    event = dict(type="role", role="worker", role_id=node, node=node, name=name)
    emit(dict(event, status="start"))
    try:
        yield
    except Exception:
        emit(dict(event, status="error"))
        raise
    else:
        emit(dict(event, status="end"))
