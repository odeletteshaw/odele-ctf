"""Provider receipts for offline release checks. Store identifiers and counts only."""
from collections import defaultdict
import hashlib

from typing import Literal
from pydantic import Field

from .evaluation import Count, Id, Record


class Usage(Record):
    model: Id
    receipt: str = Field(pattern=r"^[0-9a-f]{64}$")
    input_tokens: Count
    output_tokens: Count
    total_tokens: Count
    cached_input: Count | None = None

    def validate_counts(self):
        if (not self.input_tokens or self.total_tokens != self.input_tokens + self.output_tokens
                or (self.cached_input is not None and self.cached_input > self.input_tokens)):
            raise ValueError("inconsistent provider token counts")


def parse_usage(response):
    usage = response["usage"]
    identifier = response["id"]
    if not isinstance(identifier,str) or not identifier.strip():
        raise ValueError("missing response ID")
    result = Usage(model=response["model"],receipt=hashlib.sha256(identifier.encode()).hexdigest(),
                   input_tokens=usage["prompt_tokens"],output_tokens=usage["completion_tokens"],
                   total_tokens=usage["total_tokens"],cached_input=usage.get("prompt_cache_hit_tokens"))
    result.validate_counts()
    miss = usage.get("prompt_cache_miss_tokens")
    if miss is not None and (type(miss) is not int or miss < 0 or result.cached_input is None
                             or miss + result.cached_input != result.input_tokens):
        raise ValueError("inconsistent provider cache accounting")
    return result


class Call(Record):
    registration: str = Field(pattern=r"^[0-9a-f]{64}$")
    case: Id
    repeat: Count
    arm: Literal["A","B","C"]
    call: Count
    usage: Usage


def reconcile_calls(path, registered, model, trials):
    """Shared baseline is paid once. Every retry has its own provider response."""
    expected = {}
    for strategy,rows in trials.items():
        for trial in rows:
            arm = "A" if trial.arm=="A" else strategy
            key = trial.case,trial.repeat,arm
            expected[key] = trial.calls,trial.input_tokens,trial.output_tokens
    seen, receipts = set(),set()
    sums = defaultdict(lambda:[0,0,0])
    totals = {a:dict(calls=0,input_tokens=0,output_tokens=0,total_tokens=0) for a in "ABC"}
    with path.open() as handle:
        for line in handle:
            record = Call.model_validate_json(line)
            u = record.usage
            u.validate_counts()
            key = record.case,record.repeat,record.arm
            slot = (*key,record.call)
            if (record.registration!=registered or u.model!=model or key not in expected
                    or record.call>=expected[key][0] or slot in seen or u.receipt in receipts):
                raise ValueError("unknown or duplicate provider receipt")
            seen.add(slot)
            receipts.add(u.receipt)
            sums[key][0]+=1
            sums[key][1]+=u.input_tokens
            sums[key][2]+=u.output_tokens
            total = totals[record.arm]
            total["calls"]+=1
            total["input_tokens"]+=u.input_tokens
            total["output_tokens"]+=u.output_tokens
            total["total_tokens"]+=u.total_tokens
    if not expected or any(not costs[0] or tuple(sums[key])!=costs for key,costs in expected.items()):
        raise ValueError("missing or inconsistent trial usage")
    return totals


class Charge(Record):
    usage: Usage
    currency: Id
    nano: Count


def reconcile_statement(calls, statement, policy):
    """Match an external per-request export, independent of order and aggregate totals."""
    expected = {}
    for line in calls.splitlines():
        usage = Call.model_validate_json(line).usage
        usage.validate_counts()
        if usage.receipt in expected:
            raise ValueError("duplicate execution receipt")
        expected[usage.receipt] = usage
    if not expected:
        raise ValueError("empty execution ledger")
    count = len(expected)
    total = tokens = 0
    for line in statement.splitlines():
        row = Charge.model_validate_json(line)
        u = row.usage
        if (expected.pop(u.receipt,None)!=u or row.currency!=policy.currency
                or row.nano!=u.input_tokens*policy.input_nano+u.output_tokens*policy.output_nano):
            raise ValueError("unmatched provider charge")
        total += row.nano
        tokens += u.total_tokens
    if expected:
        raise ValueError("missing provider charge")
    if count>policy.max_calls or total>policy.max_nano or tokens>policy.max_tokens:
        raise ValueError("statement exceeds authorization")
    return dict(calls=count,tokens=tokens,nano=total,currency=policy.currency,
                digest=hashlib.sha256(statement).hexdigest())
