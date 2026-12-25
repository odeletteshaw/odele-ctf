"""Host-only task input. Keep provenance while composing, flatten only for the Worker."""
from dataclasses import dataclass, field
from typing import Callable

from .contracts import ConflictError
from .formation import digest


@dataclass(frozen=True, slots=True)
class Origin:
    """Non-body metadata committed by the step revision and checked before IPC."""
    size: int
    fingerprint: str
    user_event: str | None
    confirmations: tuple[str,...]


@dataclass(frozen=True, slots=True, init=False)
class Fragment:
    project: str
    node: str | None
    text: str = field(repr=False)
    origin: Origin

    def __init__(self):
        raise TypeError("capture a user event or obtain a confirmed output")


def _fragment(project,node,text,event,refs):
    if type(text) is not str or not text.strip():
        raise ConflictError("missing input text")
    part = object.__new__(Fragment)
    object.__setattr__(part,"project",project)
    object.__setattr__(part,"node",node)
    object.__setattr__(part,"text",text)
    object.__setattr__(part,"origin",Origin(len(text),digest(text),event,refs))
    return part


def capture_user(project: str,node: str,event_id: str,text: str) -> Fragment:
    """Trusted user ingress only, before any system edits. Never read from a transcript."""
    if not all(type(x) is str and x.strip() for x in (project,node,event_id)):
        raise ConflictError("missing user event identity")
    return _fragment(project,node,text,digest([project,node,event_id]),())


def _confirmed(project,text,ref):
    return _fragment(project,None,text,None,(ref,))


def transform(render: Callable[...,str], *sources: Fragment) -> Fragment:
    """A local summary, wrapper or rewrite inherits every contributing confirmation."""
    if not sources or any(type(p) is not Fragment or not p.origin.confirmations for p in sources):
        raise ConflictError("system text requires confirmed inputs")
    project = sources[0].project
    if any(p.project!=project for p in sources):
        raise PermissionError("mixed input projects")
    refs = tuple(dict.fromkeys(ref for p in sources for ref in p.origin.confirmations))
    return _fragment(project,None,render(*(p.text for p in sources)),None,refs)


def assemble(project,node,parts):
    if type(parts) is not tuple or not parts or any(type(p) is not Fragment for p in parts):
        raise ConflictError("unattributed task text")
    if any(p.project!=project or p.node not in (None,node) for p in parts):
        raise PermissionError("foreign input")
    origins = tuple(p.origin for p in parts)
    text = "\n".join(p.text for p in parts)
    return text,origins,verify(text,origins)


def verify(text,origins):
    """Check the exact ordered segments, separators and union of upstream handles."""
    cursor = 0
    refs = {}
    for i,origin in enumerate(origins):
        if i:
            if text[cursor:cursor+1]!="\n":
                raise ConflictError("changed input separator")
            cursor += 1
        if (type(origin) is not Origin or bool(origin.user_event)==bool(origin.confirmations)
                or origin.size<=0 or digest(text[cursor:cursor+origin.size])!=origin.fingerprint):
            raise ConflictError("changed or unbound fragment")
        cursor += origin.size
        refs.update(dict.fromkeys(origin.confirmations))
    if not origins or cursor!=len(text):
        raise ConflictError("unattributed input suffix")
    return tuple(refs)
