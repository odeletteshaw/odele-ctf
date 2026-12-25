"""Versioned working state. Only structured progress and opaque references cross runs."""
from dataclasses import asdict, dataclass, replace
import json
from typing import Literal

from .contracts import ConflictError


def _ref(value: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("expected non-empty short reference")


@dataclass(frozen=True, slots=True)
class Step:
    key: str
    revision: str
    depends_on: tuple[str, ...] = ()

    def __post_init__(self):
        _ref(self.key)
        _ref(self.revision)
        if not isinstance(self.depends_on, tuple):
            raise ValueError("expected immutable dependencies")
        for key in self.depends_on:
            _ref(key)


@dataclass(frozen=True, slots=True)
class Progress:
    step: Step
    status: Literal["pending", "started", "confirmed", "review"] = "pending"
    artifact_ref: str | None = None

    def __post_init__(self):
        if self.status not in ("pending", "started", "confirmed", "review"):
            raise ValueError("bad progress status")
        if self.artifact_ref is not None:
            _ref(self.artifact_ref)
        if (self.status == "confirmed") != (self.artifact_ref is not None):
            raise ValueError("only confirmed work has an artifact")


@dataclass(frozen=True, slots=True)
class WorkingState:
    goal_ref: str
    progress: tuple[Progress, ...]
    constraint_refs: tuple[str, ...] = ()

    def __post_init__(self):
        _ref(self.goal_ref)
        if not isinstance(self.progress, tuple) or not isinstance(self.constraint_refs, tuple):
            raise ValueError("expected immutable state")
        for ref in self.constraint_refs:
            _ref(ref)
        seen = set()
        done = set()
        for entry in self.progress:
            step = entry.step
            if step.key in seen or not seen.issuperset(step.depends_on):
                raise ValueError("steps must be unique and in dependency order")
            seen.add(step.key)
            if entry.status in ("started", "confirmed") and not done.issuperset(step.depends_on):
                raise ValueError("unconfirmed prerequisite")
            if entry.status == "confirmed":
                done.add(step.key)

    @property
    def ready(self) -> tuple[str, ...]:
        done = {p.step.key for p in self.progress if p.status == "confirmed"}
        return tuple(p.step.key for p in self.progress
                     if p.status == "pending" and done.issuperset(p.step.depends_on))

    @property
    def complete(self) -> bool:
        return all(p.status == "confirmed" for p in self.progress)

    def change(self, key: str, action: str, artifact: str | None = None) -> "WorkingState":
        """Only an explicit reconciliation may release uncertain work."""
        transitions = {
            "begin": ({"pending"}, "started"),
            "confirm": ({"started", "review"}, "confirmed"),
            "invalidate": ({"started", "confirmed"}, "review"),
            "reset_reviewed": ({"review"}, "pending"),
        }
        if action not in transitions:
            raise ValueError("unknown progress action")
        allowed, target = transitions[action]
        changed = set()
        result = []
        for p in self.progress:
            if p.step.key == key:
                if p.status not in allowed or (action == "begin" and key not in self.ready):
                    raise ConflictError("invalid step transition")
                p = Progress(p.step, target, artifact)
                changed.add(key)
            elif changed.intersection(p.step.depends_on):
                changed.add(p.step.key)
                if p.status != "pending":
                    p = Progress(p.step, "review")
            result.append(p)
        if not changed:
            raise KeyError(key)
        return replace(self, progress=tuple(result))

    def resume(self, steps: tuple[Step, ...], invalid: tuple[str, ...]) -> "WorkingState":
        previous = {p.step.key: p for p in self.progress}
        changed = set(invalid)
        if not changed.issubset(previous):
            raise ValueError("unknown invalidated step")
        result = []
        for step in steps:
            old = previous.get(step.key)
            if old is None:
                result.append(Progress(step))
            elif (old.step != step or step.key in changed or old.status == "started"
                  or changed.intersection(step.depends_on)):
                changed.add(step.key)
                result.append(Progress(step, "pending" if old.status == "pending" else "review"))
            else:
                result.append(old)
        return replace(self, progress=tuple(result))

    def dump(self) -> dict:
        return asdict(self)

    @classmethod
    def load(cls, text: str) -> "WorkingState":
        data = json.loads(text)
        if not (isinstance(data, dict) and isinstance(data.get("progress"), list)
                and data["progress"] and isinstance(data.get("constraint_refs"), list)):
            raise ValueError("invalid working state")
        entries = []
        for p in data.pop("progress"):
            spec = p.pop("step")
            if not isinstance(spec["depends_on"], list):
                raise ValueError("invalid dependency list")
            spec["depends_on"] = tuple(spec["depends_on"])
            entries.append(Progress(Step(**spec), **p))
        data["constraint_refs"] = tuple(data["constraint_refs"])
        return cls(progress=tuple(entries), **data)
