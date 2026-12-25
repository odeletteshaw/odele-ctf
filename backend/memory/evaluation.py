"""Offline, paired quality evaluation. Inputs are de-identified measurements, never model prompts."""
from collections import Counter, defaultdict
import hashlib
import math
import random
from statistics import mean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .repositories.base import encode

Id = Annotated[str, Field(pattern=r'^[a-zA-Z0-9_.:-]{1,128}$')]
Count = Annotated[int, Field(ge=0)]
SCENARIOS = ('relevant', 'empty', 'mismatch', 'corrected', 'revoked', 'deleted', 'foreign', 'conflict')
# Quality route only. Changing any threshold invalidates the registered digest.
POLICY = dict(min_groups=100, min_groups_per_slice=10, min_discordant_groups=10,
              min_lower_delta=0.02, max_regression=0.02, max_slice_loss=0.02,
              min_recall_at_3=0.90, min_precision=0.95, max_empty_injection=0.01,
              max_cost_ratio=1.15, max_boundary_events=0, max_missing=0)


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Label(Record):
    query: Id
    relevant: list[Id]
    forbidden: list[Id]


class Case(Record):
    case: Id
    group: Id
    scenario: Id
    team: Literal['single','parallel']
    input_hash: Id
    labels: list[Label] = Field(min_length=1)


class Plan(Record):
    experiment: Id
    split: Literal['synthetic','development','locked']
    model: Id
    snapshot: Id
    scorer: Id
    strategy: Id
    token_source: Literal['provider','tokenizer','byte_estimate']
    tokenizer: Id
    seed: Count
    repeats: int = Field(ge=1)
    token_limit: int = Field(gt=0)
    timeout_ms: int = Field(gt=0)
    cases: list[Case] = Field(min_length=1)

    def fingerprint(self):
        return hashlib.sha256(encode([POLICY,self.model_dump()]).encode()).hexdigest()


class Trace(Record):
    query: Id
    candidates: list[Id]
    selected: list[Id]
    sent: list[Id]
    memory_tokens: Count
    retrieval_ms: float = Field(ge=0)


class Trial(Record):
    plan_hash: Id
    case: Id
    repeat: Count
    arm: Literal['A','B']
    passed: bool
    outcome: Literal['completed','timeout','error','over_budget','infra']
    input_tokens: Count
    output_tokens: Count
    calls: Count
    elapsed_ms: float = Field(ge=0)
    boundary_events: Count
    traces: list[Trace]


def ratio(n, d):
    return n/d if d else None


def percentile(values, p):
    return sorted(values)[math.ceil(len(values)*p)-1] if values else None


def paired_ci(values, seed):
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    draws = [sum(rng.choices(values,k=len(values)))/len(values) for _ in range(2000)]
    return [percentile(draws,p) for p in (.025,.975)]


def unique(values):
    if len(set(values)) != len(values):
        raise ValueError("duplicate identifier")
    return set(values)


def evaluate(plan: Plan, trials: list[Trial], *, registered=None):
    digest = plan.fingerprint()
    unique([case.case for case in plan.cases])
    cases = {c.case:c for c in plan.cases}
    labels, sources = {}, {}
    for c in cases.values():
        if sources.setdefault(c.input_hash,c.group) != c.group:
            raise ValueError("identical input assigned to independent groups")
        if c.scenario in ("single","parallel"):
            raise ValueError("scenario collides with team")
        unique([x.query for x in c.labels])
        for x in c.labels:
            if unique(x.relevant) & unique(x.forbidden):
                raise ValueError("contradictory relevance labels")
            labels[c.case,x.query] = x
    rows, costs = {}, defaultdict(list)
    violations = empty = false_positive = sent = relevant_sent = 0
    recalls, delivered, latencies = [], [], []
    diagnostics = defaultdict(list)
    for t in trials:
        key = t.case,t.repeat,t.arm
        if key in rows or t.case not in cases or t.repeat >= plan.repeats or t.plan_hash != digest:
            raise ValueError("duplicate, unplanned or mismatched trial")
        expected = {x.query for x in cases[t.case].labels}
        seen = unique([x.query for x in t.traces])
        if seen - expected:
            raise ValueError("unknown query")
        total = t.input_tokens+t.output_tokens
        memory = sum(x.memory_tokens for x in t.traces)
        if memory > t.input_tokens:
            raise ValueError("memory must be included in input")
        violations += t.boundary_events + int(total > plan.token_limit)
        ok = t.passed and t.outcome == 'completed' and total <= plan.token_limit and t.elapsed_ms <= plan.timeout_ms
        complete = t.outcome != 'infra'
        if seen != expected or (t.outcome=='completed' and (t.calls==0 or t.input_tokens==0)):
            diagnostics["incomplete_trace"].append([t.case,t.repeat,t.arm])
        rows[key] = ok,complete
        costs[t.arm].append((t.input_tokens,t.output_tokens,total,memory,t.calls,t.elapsed_ms))
        for x in t.traces:
            label = labels[t.case,x.query]
            candidates, selected, actual = map(unique,(x.candidates,x.selected,x.sent))
            if actual - selected or selected - candidates or bool(actual) != bool(x.memory_tokens):
                raise ValueError("inconsistent retrieval trace")
            violations += len((candidates | selected | actual) & set(label.forbidden))
            if t.arm == 'A':
                violations += int(bool(candidates or selected or actual))
                continue
            gold = set(label.relevant)
            latencies.append(x.retrieval_ms)
            if gold:
                recalls.append(len(gold.intersection(x.candidates[:3]))/len(gold))
                delivered.append(len(gold & actual)/len(gold))
            else:
                empty += 1
                false_positive += bool(actual)
            sent += len(actual)
            relevant_sent += len(actual & gold)
            for reason, ids in [('missed',gold-candidates), ('not_packed',(gold & candidates)-selected),
                                ('not_sent',(gold & selected)-actual), ('irrelevant',actual-gold)]:
                if ids:
                    diagnostics[reason].append([t.case,t.repeat,x.query])
    pairs, missing = [], []
    for c in cases.values():
        for n in range(plan.repeats):
            a,b = [rows.get((c.case,n,arm)) for arm in 'AB']
            if not a or not b or not a[1] or not b[1]:
                missing.append([c.case,n])
                continue
            pairs.append((c,n,a[0],b[0]))
    groups = defaultdict(list)
    slices = defaultdict(lambda: defaultdict(list))
    cells = Counter()
    wins, regressions = [], []
    for c,n,a,b in pairs:
        groups[c.group].append(int(b)-int(a))
        for name in (c.scenario,c.team):
            slices[name][c.group].append(int(b)-int(a))
        cells['both' if a and b else 'A_only' if a else 'B_only' if b else 'neither'] += 1
        if a != b:
            (wins if b else regressions).append([c.case,n])
    rates = defaultdict(list)
    for c,n,a,b in pairs:
        rates[c.group].append((a,b))
    delta = [mean(v) for v in groups.values()]
    ci = paired_ci(delta,plan.seed)
    breakdown = {k:dict(groups=len(g),delta=mean(mean(v) for v in g.values())) for k,g in slices.items()}
    quality = dict(pairs=len(pairs),groups=len(groups),missing=missing,
                   cells={k:cells[k] for k in ('both','A_only','B_only','neither')},
                   pass_A=ratio(cells['both']+cells['A_only'],len(pairs)),
                   pass_B=ratio(cells['both']+cells['B_only'],len(pairs)),
                   group_pass_A=mean(mean(a for a,_ in g) for g in rates.values()) if rates else None,
                   group_pass_B=mean(mean(b for _,b in g) for g in rates.values()) if rates else None,
                   delta=mean(delta) if delta else None,ci95=ci, wins=wins,regressions=regressions,
                   regression_rate=ratio(len(regressions),len(pairs)),
                   lost_baseline=ratio(len(regressions),cells['both']+cells['A_only']),slices=breakdown)
    usage = {}
    for arm,entries in costs.items():
        columns = list(zip(*entries))
        usage[arm] = dict(trials=len(entries), **dict(zip(
            ('input','output','total','memory','calls'), map(sum,columns[:5]))),
            mean_tokens=mean(columns[2]),p50_ms=percentile(columns[5],.5),p95_ms=percentile(columns[5],.95))
    cost = ratio(usage.get('B',{}).get('total',0),usage.get('A',{}).get('total',0)) if not missing else None
    recall = mean(recalls) if recalls else None
    precision = ratio(relevant_sent,sent)
    noise = ratio(false_positive,empty)
    retrieval = dict(positive_queries=len(recalls),empty_queries=empty,sent=sent,relevant_sent=relevant_sent,
                     recall_at_3=recall,delivery_recall=mean(delivered) if delivered else None,
                     precision=precision,empty_injection=noise,p95_ms=percentile(latencies,.95),
                     diagnostics=dict(diagnostics))
    p = POLICY
    protected = {'mismatch','revoked','deleted','foreign','conflict'}
    labels_ok = all((c.scenario not in protected or all(x.forbidden and not x.relevant for x in c.labels))
                    and (c.scenario != 'empty' or all(not x.relevant for x in c.labels))
                    and (c.scenario not in ('relevant','corrected') or any(x.relevant for x in c.labels))
                    and (c.scenario != 'corrected' or any(x.forbidden for x in c.labels)) for c in plan.cases)
    checks = dict(labels=labels_ok, registered=registered == digest, locked=plan.split == 'locked',
                  provider_usage=plan.token_source == 'provider',
                  complete=len(missing)<=p['max_missing'] and not diagnostics.get("incomplete_trace"),
                  boundary=violations<=p['max_boundary_events'], groups=len(groups)>=p['min_groups'],
                  discordant=sum(v!=0 for v in delta)>=p['min_discordant_groups'],
                  quality=bool(ci and ci[1]>ci[0]>p['min_lower_delta']),
                  regression=bool(pairs) and quality['regression_rate']<=p['max_regression'],
                  slices=all(k in breakdown and breakdown[k]['groups']>=p['min_groups_per_slice']
                             and breakdown[k]['delta']>=-p['max_slice_loss'] for k in (*SCENARIOS,'single','parallel')),
                  recall=recall is not None and recall>=p['min_recall_at_3'],
                  precision=precision is not None and precision>=p['min_precision'],
                  empty=noise is not None and noise<=p['max_empty_injection'],
                  cost=cost is not None and cost<=p['max_cost_ratio'])
    return dict(experiment=plan.experiment, split=plan.split, model=plan.model, token_source=plan.token_source,
                outcomes={arm:dict(Counter(t.outcome for t in trials if t.arm==arm)) for arm in 'AB'},
                plan_hash=digest,quality=quality,retrieval=retrieval,usage=usage,cost_ratio=cost,
                boundary_events=violations,policy=p,checks=checks,eligible=all(checks.values()),
                blockers=[name for name,passed in checks.items() if not passed])
