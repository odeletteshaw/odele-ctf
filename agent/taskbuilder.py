"""Dispatch a task to one category and own its lifetime inside the worker."""

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, NamedTuple

from agent.attachments import prepare_attachments
from agent.loop import Tool


class Built(NamedTuple):
    known_flag: str | None
    tools: list[Tool]
    system: str
    user: str
    cleanup: Callable[[], None]
    challenge_ctx: dict | None


_RUN_ROOT = Path(__file__).resolve().parent.parent / ".task-runs"
_DIRECTIONS = frozenset(("web", "pwn", "reverse", "misc", "forensics", "ai", "crypto"))
EXTRA_DIRECTIONS = {"cloud", "blockchain", "ics", "iot", "ir", "pentest", "others"}


@dataclass
class Task:
    spec: dict[str, Any]
    category: str
    workdir: Path
    resources: ExitStack
    platform: dict | None = None
    attachment_block: str = ""

    def close(self) -> None:
        self.resources.close()

    @property
    def name(self):
        return self.spec.get("name")

    @property
    def known_flag(self):
        return self.spec.get("known_flag")

    @property
    def description(self):
        return self.spec.get("description", "")

    @property
    def targets(self):
        return list(self.spec.get("targets") or self.spec.get("urls") or [])

    @property
    def allow_network(self):
        return self.known_flag is None

    def fixture(self):
        if not self.name.isidentifier():
            raise ValueError("invalid fixture name")
        return import_module(f"agent.categories.{self.category}.challenges.{self.name}")

    def prompt(self, description=None, *, files=True):
        text = self.description if description is None else description
        return (self.attachment_block if files else "") + f"Challenge description: {text or '(none given)'}"


def _platform_context(spec, category, workdir):
    # The platform fetcher updates this same object after assembly.
    return {
        "targets": [],          # fetch 后 append access_url，http 工具动态读
        "attachments": [],      # fetch 后 append 下载的附件路径
        "challenge_id": spec.get("challenge_id"),   # retry 时带原题 id，跳过拿新题
        "ground_id": spec.get("ground_id"),
        "name": None,
        "description": "",
        "token_busy": False,
        "category": category,
        "difficulty": spec.get("difficulty"),
        "failed": deepcopy(spec.get("failed") or []),
        "solved": deepcopy(spec.get("solved") or []),
        "workdir": str(workdir),
    }


def workflow_for(category):
    """Only registry entries can select a Python module."""
    module = category if category in _DIRECTIONS else "generic"
    return import_module(f"agent.categories.{module}.workflow")


def _allocate(spec, resources: ExitStack, *, platform: bool) -> Task:
    spec = deepcopy(spec)
    category = spec.get("category") or "web"
    _RUN_ROOT.mkdir(exist_ok=True)
    workdir = Path(resources.enter_context(TemporaryDirectory(prefix="ctf-", dir=_RUN_ROOT)))
    context = _platform_context(spec, category, workdir) if platform else None
    return Task(spec, category, workdir, resources, platform=context)


def prepare_platform(spec: dict[str, Any]) -> Task:
    """Return a live stack that can acquire more resources after dispatch."""
    with ExitStack() as resources:
        task = _allocate(spec, resources, platform=True)
        task.resources = resources.pop_all()
        return task


def build_task(spec: dict[str, Any]) -> Built:
    category = spec.get("category") or "web"
    platform = bool(spec.get("ctf2_token"))
    if category not in _DIRECTIONS and category not in EXTRA_DIRECTIONS and not platform:
        raise ValueError(f"unsupported category: {category}")
    workflow = workflow_for(category)
    with ExitStack() as resources:
        task = _allocate(spec, resources, platform=platform)
        spec = task.spec
        if platform:
            tools, system = workflow.platform(task)
            user = task.description or f"用指定 token 打 {category} 方向的题"
        else:
            _, task.attachment_block = prepare_attachments(task.workdir, spec.get("attachments") or [])
            # For document-only routes, do not even construct a target client or binary tools.
            if spec.get("team") and hasattr(workflow, "accepts_materials"):
                from agent.materials import Intake
                if Intake.manual(spec).handles(workflow):
                    return Built(task.known_flag, [], "", task.prompt(), resources.pop_all().close, None)
            tools, system, user = workflow.build(task)
        known = task.known_flag if not platform and category in _DIRECTIONS else None
        return Built(known, tools, system, user, resources.pop_all().close, task.platform)
