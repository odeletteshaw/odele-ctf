"""Detached approvals. Trusted keys are supplied by the release operator, outside the evaluated bundle."""
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field

from .evaluation import Count, Id, Record
from .repositories.base import encode


class Trust(Record):
    evaluator: str = Field(pattern=r"^[0-9a-f]{64}$")
    operator: str = Field(pattern=r"^[0-9a-f]{64}$")
    revoked: list[Id]


class Vote(Record):
    role: Literal["operator","evaluator"]
    release: Id
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approve","reject"]
    issued: Count
    expires: Count
    signature: str = Field(pattern=r"^[0-9a-f]{128}$")

    def payload(self):
        return ("memory-canary-v1\n"+encode(self.model_dump(exclude={"signature"}))).encode()


def approved(trust, votes, release, digest, now):
    if (trust.operator==trust.evaluator or release in trust.revoked or len(votes)!=2
            or {v.role for v in votes}!={"evaluator","operator"}):
        return False
    for vote in votes:
        if (vote.decision!="approve" or vote.release!=release or vote.digest!=digest
                or not vote.issued<=now<vote.expires or vote.expires-vote.issued>86400):
            return False
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(getattr(trust,vote.role)))
            key.verify(bytes.fromhex(vote.signature),vote.payload())
        except (InvalidSignature,ValueError):
            return False
    return True
