"""Offline representativeness diagnostics. No prompts, credentials or live traffic."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.memory.evaluation import Id, Plan, Record
from backend.memory.metering import Call
from scripts.memory_bundle import verify
from pydantic import Field
from typing import Annotated


class Population(Record):
    """Independent counts of logical tasks in the same observation window."""
    window: Id
    team: dict[Id,Annotated[int,Field(ge=0)]]
    scenario: dict[Id,Annotated[int,Field(ge=0)]]
    queries: dict[Id,Annotated[int,Field(ge=0)]]


def compare_population(plan,reference):
    sample = dict(team=Counter(c.team for c in plan.cases),
                  scenario=Counter(c.scenario for c in plan.cases),
                  queries=Counter(str(len(c.labels)) for c in plan.cases))
    result = dict(tasks=len(plan.cases),groups=len({c.group for c in plan.cases}),counts=sample)
    if reference is None:
        return dict(**result,reference="missing")
    sizes = {sum(getattr(reference,k).values()) for k in sample}
    if len(sizes)!=1 or 0 in sizes:
        raise ValueError("population totals must match")
    n = sizes.pop()
    distances = {}
    for name,counts in sample.items():
        target = getattr(reference,name)
        distance = sum(abs(counts[k]/len(plan.cases)-target.get(k,0)/n)
                       for k in set(counts)|set(target))/2
        distances[name] = dict(total_variation=distance,
                               missing=sorted(k for k,v in target.items() if v and not counts[k]))
    return dict(**result,reference=reference.window,population_tasks=n,comparison=distances)


def distribution(costs):
    if not costs:
        return None
    ratios = sorted(c/a-1 for a,c in costs)
    return dict(count=len(costs),over_15=sum(c*100>a*115 for a,c in costs),
                max_increase=ratios[-1],p95_increase=ratios[(95*len(costs)-1)//100])


def review(folder,registry,pin,reference=None):
    entry,gate = verify(folder,registry,pin)
    plan = Plan.model_validate_json((folder/"plan-C.json").read_bytes())
    calls = {}
    for line in (folder/"usage.jsonl").read_bytes().splitlines():
        call = Call.model_validate_json(line)
        calls.setdefault((call.case,call.repeat,call.arm),{})[call.call] = call.usage.total_tokens
    tails = {}
    for name in ["all",*sorted({c.scenario for c in plan.cases})]:
        pairs,individual = [],[]
        unaligned = 0
        for case in plan.cases:
            if name!="all" and name!=case.scenario:
                continue
            for n in range(plan.repeats):
                a,c = (calls[case.case,n,arm] for arm in "AC")
                pairs.append((sum(a.values()),sum(c.values())))
                # Parallel completion order and retry counts can differ in provider exports.
                if (len(a)==len(c)==1 or
                        (entry.mode=="drill" and plan.experiment=="library-frequency-v1"
                         and len(a)==len(c)==len(case.labels))):
                    individual.extend((a[i],c[i]) for i in a)
                else:
                    unaligned += 1
        tails[name] = dict(tasks=distribution(pairs),calls=distribution(individual),
                           unaligned_tasks=unaligned)
    return dict(mode=entry.mode,candidate=plan.strategy,registration=entry.registration,
                profile=compare_population(plan,reference),tails=tails,
                measurement_blockers=gate["formal_blockers"],measurement_eligible=gate["eligible"])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--registry",type=Path,required=True)
    parser.add_argument("--pin",required=True)
    parser.add_argument("--reference",type=Path)
    args = parser.parse_args()
    ref = Population.model_validate_json(args.reference.read_bytes()) if args.reference else None
    print(json.dumps(review(args.folder,args.registry,args.pin,ref),indent=2))
