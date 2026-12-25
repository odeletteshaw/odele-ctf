"""Separate, expiring pre-spend approval for one registered sample and one vault."""
from hashlib import sha256
from typing import Literal

from pydantic import Field

from .evaluation import Record
from .release import Trust, Vote, approved
from .repositories.base import encode


class Evidence(Record):
    entry: Literal["tool_free"]
    isolation: str = Field(pattern=r"^[a-f0-9]{64}$")
    coverage: str = Field(pattern=r"^[a-f0-9]{64}$")


def commitment(info,vault,evidence):
    scope = {k:info[k] for k in ("registration","pin","build","model","mode","candidate","policy")}
    scope.update(domain="memory-sampling-v1",vault=str(vault.resolve()),evidence=evidence.model_dump())
    return sha256(encode(scope).encode()).hexdigest()


def verify_permit(info,vault,now):
    grant = info.get("permit")
    if not grant:
        if info["mode"]=="formal":
            raise ValueError("sampling authorization required")
        return
    trust = Trust.model_validate(grant["trust"])
    votes = [Vote.model_validate(v) for v in grant["votes"]]
    digest = commitment(info,vault,Evidence.model_validate(grant["evidence"]))
    if (not approved(trust,votes,"sample-"+info["registration"],digest,now)
            or any(v.expires<info["policy"]["expires"] for v in votes)):
        raise ValueError("invalid sampling authorization")
