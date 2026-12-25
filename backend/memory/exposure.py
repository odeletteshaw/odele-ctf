"""Pre-registered cost slices for the v4 candidate. Always compare the same task pairs."""
from collections import defaultdict

V4 = "p1-text-v4"
FREQUENCY_POLICY = dict(min_repeated_groups=10, min_queries=3, max_increase_percent=15,
                        max_lost_deliveries=0)


def exposure(plan, trials):
    rows = {}
    for strategy,entries in trials.items():
        for trial in entries:
            arm = "A" if trial.arm=="A" else strategy
            rows[trial.case,trial.repeat,arm] = trial
    cases = {c.case:c for c in plan.cases}
    totals = defaultdict(lambda:dict(pairs=0,groups=set(),A=0,B=0,C=0))
    lost = 0
    for (cid,n,arm),candidate in rows.items():
        if arm!="C":
            continue
        case = cases[cid]
        prior = rows[cid,n,"B"]
        gold = {(label.query,rid) for label in case.labels for rid in label.relevant}
        def delivered(t):
            return {(trace.query,rid) for trace in t.traces for rid in trace.sent}
        old,new = delivered(prior),delivered(candidate)
        lost += len((gold & old)-new)
        slices = ["all"]
        if gold:
            slices.append("positive")
        if old or new:
            slices += ["union","union_"+case.team]
        if new:
            slices.append("injected")
        if (len(case.labels)>=FREQUENCY_POLICY["min_queries"]
                and all(label.relevant for label in case.labels)):
            slices += ["repeated","repeated_"+case.team]
            if all(any((label.query,r) in new for r in label.relevant) for label in case.labels):
                slices.append("repeated_delivered")
        for name in slices:
            t = totals[name]
            t["groups"].add(case.group)
            t["pairs"] += 1
            for a in "ABC":
                row = rows[cid,n,a]
                t[a] += row.input_tokens+row.output_tokens
    for t in totals.values():
        t["groups"] = len(t["groups"])
        t["ratio"] = {a:t[a]/t["A"] if t["A"] else None for a in "BC"}
        t["within_limit"] = bool(t["A"] and t["C"]*100<=t["A"]*(100+FREQUENCY_POLICY["max_increase_percent"]))
    checks = {name+"_cost":bool(totals.get(name,{}).get("within_limit"))
              for name in ("union","injected","repeated","repeated_delivered")}
    checks["repeated_coverage"] = all(totals.get(name,{}).get("groups",0)>=FREQUENCY_POLICY["min_repeated_groups"]
                                      for name in ("repeated","repeated_delivered","repeated_single","repeated_parallel"))
    checks["delivery_preserved"] = lost<=FREQUENCY_POLICY["max_lost_deliveries"]
    return dict(slices=dict(totals),lost_deliveries=lost,checks=checks)
