"""Register paired plans before sampling, then check trusted external trial measurements."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.memory.exposure import FREQUENCY_POLICY, V4, exposure
from backend.memory.metering import reconcile_calls
from backend.memory.evaluation import Plan, Trial, evaluate
from backend.memory.repositories.base import encode
from scripts.memory_cost_holdout import ARMS, EXTRA
from scripts.evaluate_memory_cost import compare


def strategies(candidate):
    if candidate==V4:
        return dict(A="none",B=ARMS["C"],C=V4)
    if candidate!=ARMS["C"]:
        raise ValueError("unknown candidate")
    return ARMS


def register(folder):
    plans = {a:Plan.model_validate_json((folder/f"plan-{a}.json").read_bytes()) for a in "BC"}
    arms = strategies(plans["C"].strategy)
    if any(p.strategy != arms[a] for a,p in plans.items()):
        raise ValueError("unexpected strategies")
    if plans["B"].model_dump(exclude={"strategy"})!=plans["C"].model_dump(exclude={"strategy"}):
        raise ValueError("different inputs, budgets, scorer or model")
    spec = dict(plans={a:p.fingerprint() for a,p in plans.items()}, extra=EXTRA, arms=arms)
    if arms["C"]==V4:
        spec["frequency"] = FREQUENCY_POLICY
    return plans,hashlib.sha256(encode(spec).encode()).hexdigest()


def check(folder,registered):
    plans,expected = register(folder)
    if registered!=expected:
        raise ValueError("changed registration")
    reports, trials = {}, {}
    for a,p in plans.items():
        rows = [Trial.model_validate_json(x) for x in (folder/f"trials-{a}.jsonl").read_text().splitlines()]
        reports[a] = evaluate(p,rows,registered=p.fingerprint())
        trials[a] = rows
    failed = [a for a,r in reports.items() if not r["checks"]["complete"]]
    if failed:
        return dict(eligible=False,incomplete=failed)
    summary = compare(plans["C"],reports,trials,[])
    summary.pop("shared_block_diagnostic")
    summary["cost_ratio"] = reports["C"]["cost_ratio"]
    summary["comparisons"] = {
        "A_vs_"+arm: dict(quality={k:r["quality"][k] for k in
                            ("groups","pairs","pass_A","pass_B","ci95","delta","cells","regression_rate")},
                          retrieval=r["retrieval"],cost_ratio=r["cost_ratio"],checks=r["checks"])
        for arm,r in reports.items()
    }
    summary["checks"]["prior_boundary"] = reports["B"]["checks"]["boundary"]
    if plans["C"].strategy==V4:
        summary["candidate"] = V4
        summary["exposure"] = exposure(plans["C"],trials)
        summary["checks"].update(summary["exposure"]["checks"])
        summary["formal_blockers"].extend(k for k,v in summary["checks"].items()
                                          if not v and k not in summary["formal_blockers"])
    if plans["C"].token_source=="provider":
        ledger = folder/"usage.jsonl"
        summary["checks"]["receipts"] = ledger.is_file()
        if ledger.is_file():
            summary["provider_totals"] = reconcile_calls(ledger,registered,plans["C"].model,trials)
        else:
            summary["formal_blockers"].append("receipts")
    summary["eligible"] = summary["eligible"] and all(summary["checks"].values())
    return summary


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--register",action="store_true")
    action.add_argument("--registered")
    args = parser.parse_args()
    try:
        if args.register:
            print(register(args.folder)[1])
            raise SystemExit(0)
        result = check(args.folder,args.registered)
    except (ValueError,KeyError,TypeError,OSError) as exc:
        result = dict(eligible=False,reason="invalid_measurements",error=type(exc).__name__)
    print(json.dumps(result,indent=2))
    if not result["eligible"]:
        raise SystemExit(2)
