"""P1.6C. Offline, tool-free business scenarios. No provider or credential input."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import gzip
import json
from pathlib import Path
import random
import secrets
import sqlite3
import sys
import tempfile
import time
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
from backend.memory.build import inventory
from backend.memory.client import MemoryClient
from backend.memory.context import Budget, parse_card
from backend.memory.contracts import Node, Query, Start
from backend.memory.evaluation import Case, Label, Plan, SCENARIOS, Trace
from backend.memory.ipc import MemoryServer, Policy
from backend.memory.longterm import LongTerm
from backend.memory.repositories.base import encode
from backend.memory.retrieval import Access
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.evaluate_memory import publish, req
from scripts.memory_acceptance_drill import drill_policy, exercise_release
from scripts.memory_bundle import Excluded, Registry, enroll, lock, pack, sha
from scripts.migrate_memory import migrate
from scripts.memory_effect import DESIGN, exclusions
from scripts.memory_release import build_id, preflight
from scripts.memory_sampling import Ledger, Runner, initialize, Policy as Limits


FAMILIES = {
    "support": ("客服交接，筛选等待时间达到阈值的未结工单，按影响人数从多到少排列", "hours", "users"),
    "stock": ("仓库补货，筛选库存天数不超过阈值的商品，按日销量从多到少排列", "days", "sales"),
    "billing": ("账单跟进，筛选逾期天数达到阈值的账单，按待收金额从高到低排列", "overdue", "amount"),
    "meeting": ("安排会议，筛选剩余天数不超过阈值的议题，按参与人数从多到少排列", "remaining", "attendees"),
}
SCENES = (*SCENARIOS,"joint","batch","long")
ZERO = dict(real_calls=0,real_tokens=0,real_cost_nano=0,provider_enabled=False)
VERSION = "P1.6C-rc1"
FILES = ("snapshot.db.gz","inputs.json","answers.json","policy.json","exclusions.jsonl",
         "locked/lock.json","locked/plan-B.json","locked/plan-C.json","registry.json")


def prior(plan):
    return {Excluded(group=x.group,input_hash=x.input_hash).model_dump_json() for x in plan.cases}


def reference(family,rows,rules,previous):
    _,metric,weight = FAMILIES[family]
    selected = []
    for row in rows:
        if "threshold" in rules:
            low = family in ("stock","meeting")
            if (row[metric]>rules["threshold"] if low else row[metric]<rules["threshold"]):
                continue
        selected.append(row)
    ranked = sorted(selected,key=lambda x:(-x[weight],x["id"]))
    ids = [x["id"] for x in ranked[:rules.get("limit",len(rows))]]
    return dict(ids=ids,queue=rules.get("queue","default"),total=previous+len(ids))


def model(message):
    """Only the actual serialized task, carried state and rendered cards are visible."""
    lines = message.splitlines()
    task = json.loads(lines[0])
    values = {}
    for line in lines[2:]:
        card = parse_card(line)
        name = card["lesson"]
        value = card["claim"].split(" = ")[-1]
        values[name] = value if name=="queue" else int(value)
    items = task["rows"]
    if "threshold" in values:
        cutoff = values["threshold"]
        if task["comparison"]=="min":
            items = [r for r in items if r[task["metric"]]>=cutoff]
        else:
            items = [r for r in items if r[task["metric"]]<=cutoff]
    items = sorted(sorted(items,key=lambda r:r["id"]),key=lambda r:r[task["weight"]],reverse=True)
    ids = [r["id"] for r in items[:values.get("limit",len(items))]]
    return encode(dict(ids=ids,total=task["previous"]+len(ids),queue=values.get("queue","default")))


def make_case(rng,store,family,scene,index):
    group = "biz-"+uuid4().hex
    project = "outside-"+group if scene=="foreign" else group
    mm = LongTerm(store,project)
    team = "parallel" if scene=="batch" or (scene!="long" and index%2) else "single"
    turns = 16 if scene=="long" else (4 if scene=="batch" else (2 if team=="parallel" else 1))
    active = scene in ("relevant","corrected","joint","batch","long")
    threshold = rng.randint(3,9)
    rules = dict(threshold=threshold)
    if scene in ("joint","batch","long"):
        rules["limit"] = rng.randint(2,4)
    if scene in ("batch","long"):
        rules["queue"] = rng.choice(("north","west","central"))
    gold,forbidden = [],[]
    for key,value in rules.items():
        condition = dict(site="away" if scene=="mismatch" else "local")
        title = "archive colors" if scene=="empty" else family+" routing"
        previous = None
        if scene=="corrected":
            previous,old = publish(mm,f"{title} {key} = 99",condition,key=key)
            forbidden.append(old)
        item,rid = publish(mm,f"{title} {key} = {value}",condition,previous,key=key)
        if active:
            gold.append(rid)
        elif scene!="empty":
            forbidden.append(rid)
        if scene=="conflict":
            _,other = publish(mm,f"{title} {key} = 98",{},key=key)
            forbidden.append(other)
        if scene=="revoked":
            mm.revoke(req(),item,1)
        if scene=="deleted":
            mm.cleanup(req(),mm.delete(req(),item,1))
    _,metric,weight = FAMILIES[family]
    batches,answers,labels = [],[],[]
    for t in range(turns):
        rows = [{metric:rng.randint(0,14),weight:rng.randint(1,1000)}
                for _ in range(rng.randint(6,12))]
        for i,row in enumerate(rows):
            row["id"] = t*100+i+1
        rng.shuffle(rows)
        batches.append(rows)
        previous = answers[-1]["total"] if answers and team=="single" else 0
        answers.append(reference(family,rows,rules if active else {},previous))
        labels.append(Label(query=f"turn{t}",relevant=gold,forbidden=forbidden))
    # Opaque project IDs must not hide identical business inputs during deduplication.
    task = dict(family=family,team=team,batches=batches)
    case = Case(case=uuid4().hex,group=group,scenario=scene,team=team,
                input_hash=sha(encode(task).encode()),labels=labels)
    return case,task,answers


def freeze_set(root,tokenizer,held,exclude,*,blind=False):
    root.mkdir(mode=0o700)
    seed = secrets.randbits(48)
    rng = random.Random(seed)
    inputs,answers,cases = {},{},[]
    with tempfile.TemporaryDirectory() as tmp:
        dbpath = Path(tmp)/"fixture.db"
        with closing(sqlite3.connect(dbpath)) as db:
            db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        store = Store(dbpath)
        for j,family in enumerate(FAMILIES):
            for scene in SCENES:
                for i in range(3):
                    case,task,answer = make_case(rng,store,family,scene,3*j+i)
                    cases.append(case)
                    inputs[case.case],answers[case.case] = task,answer
        dbdata = dbpath.read_bytes()
    rng.shuffle(cases)
    (root/"snapshot.db.gz").write_bytes(gzip.compress(dbdata,mtime=0))
    (root/"inputs.json").write_text(encode(inputs))
    (root/"answers.json").write_text(encode(answers))
    experiment = "business-reserved-v1" if held else ("business-blind-v1" if blind else "business-drill-v1")
    plan = Plan(experiment=experiment,
                split="synthetic",model="offline-drill",snapshot=sha(dbdata),
                strategy="p1-text-v4",scorer="business-exact-v1",token_source="tokenizer",
                tokenizer=sha(tokenizer.read_bytes()),seed=seed,repeats=1,token_limit=65536,
                timeout_ms=60000,cases=cases)
    limits = drill_policy().model_copy(update=dict(max_nano=12_000_000_000,max_tokens=6_000_000,
                max_calls=3*sum(len(c.labels) for c in cases),expires=int(time.time())+86400))
    (root/"policy.json").write_text(encode(dict(authorization=ZERO,simulation=None if held else limits.model_dump())))
    excluded = ("\n".join(sorted(exclude))+"\n").encode()
    (root/"exclusions.jsonl").write_bytes(excluded)
    seal = lock(plan,excluded,root/"locked",mode="drill")
    enroll(root/"locked",excluded,seal,root/"registry.json")
    return plan


def manifest(root):
    import tokenizers
    return dict(version=VERSION,build=build_id(),sources=inventory(),authorization=ZERO,tokenizers=tokenizers.__version__,
                files={f"{part}/{name}":sha((root/part/name).read_bytes())
                       for part in ("drill","reserved") for name in FILES})


def freeze(root,tokenizer):
    root.mkdir(mode=0o700)
    old = set(exclusions().decode().splitlines())
    old.update(prior(Plan.model_validate_json((DESIGN/"memory-frequency-sample/bundle/plan-C.json").read_bytes())))
    plan = freeze_set(root/"drill",tokenizer,False,old)
    freeze_set(root/"reserved",tokenizer,True,old|prior(plan))
    data = encode(manifest(root)).encode()
    (root/"manifest.json").write_bytes(data)
    return sha(data)


def check_freeze(root,seal):
    raw = (root/"manifest.json").read_bytes()
    if sha(raw)!=seal or encode(manifest(root)).encode()!=raw:
        raise ValueError("untrusted or changed release inputs")
    for part in ("drill","reserved"):
        limits = json.loads((root/part/"policy.json").read_text())
        if limits["authorization"]!=ZERO or (part=="reserved")!=(limits["simulation"] is None):
            raise ValueError("unauthorized budget")
    return json.loads(raw)


def execute(path,project,task,strategy,count,invoke,*,submit=None):
    family = task["family"]
    description,metric,weight = FAMILIES[family]
    batches = task["batches"]
    parallel = task["team"]=="parallel"
    store = Store(path)
    service = RunService(store,project)
    steps = tuple(Step(f"turn{t}","1",() if parallel or not t else (f"turn{t-1}",))
                  for t in range(len(batches)))
    run = service.start(req(),Start(project,1,"business"),steps,goal_ref="handover")
    version = 1
    results,traces = [],[]
    query = Query("handover","review",(),(family,"routing"))
    for wave in ([range(len(batches))] if parallel else [[i] for i in range(len(batches))]):
        prompts,policies = [],[]
        for t in wave:
            key = steps[t].key
            version = service.advance(req(),run,version,key,"begin")
            message = encode(dict(task=description,metric=metric,weight=weight,
                comparison="max" if family in ("stock","meeting") else "min",
                instruction="按项目记忆筛选、截取和分派，缺省不筛选、不限条数、队列 default。同分按编号升序。返回编号列表、队列及累计条数。",
                turn=t+1,previous=results[-1]["total"] if results and not parallel else 0,rows=batches[t]))
            budget = Budget(4096,256,count(message),64)
            history = tuple(service.history_ref(req(),run,k) for k in steps[t].depends_on)
            access = Access(project,"host",query,budget,history=history,conditions=(("site","local"),),
                            lessons=() if strategy=="none" else ("threshold","limit","queue"),
                            strategy="p1-text-v3" if strategy=="none" else strategy)
            policy = Policy(Node(key,"reader"),access)
            policies.append(policy.bind_derived(message,history) if history else policy.bind_fresh(message))
            prompts.append(message)
        with MemoryServer(store,project,run,count_tokens=count) as server:
            peer,grants = server.open_wave(req(),tuple(policies))
            if submit is not None:
                from backend.memory.task_worker import Task
                tasks = tuple(Task(p.node.node_id,query,msg,p.access.budget.available)
                              for p,msg in zip(policies,prompts,strict=True))
                with closing(peer):
                    for output,trace in submit(peer,grants,tasks,invoke,server=server):
                        results.append(json.loads(output))
                        traces.append(trace)
            else:
                with MemoryClient(peer,grants) as client:
                    def retrieve(policy):
                        node = client.bind(policy.node.node_id)
                        start = time.perf_counter()
                        hits = node.recall(req(),query)
                        ctx = node.assemble(req(),hits,policy.access.budget.available)
                        return node,hits,ctx,(time.perf_counter()-start)*1000
                    if parallel:
                        with ThreadPoolExecutor(len(wave)) as pool:
                            prepared = list(pool.map(retrieve,policies))
                    else:
                        prepared = [retrieve(policies[0])]
                    for i,(node,hits,ctx,latency) in enumerate(prepared):
                        message = prompts[i]+("\n"+ctx.rendered if ctx.rendered else "")
                        refs = {c.ref:c.revision_id for c in ctx.citations}
                        cards = [parse_card(s) for s in message.splitlines()[2:]]
                        sent = [refs[card["ref"]] for card in cards]
                        if (sent!=list(ctx.revision_ids) or count(ctx.rendered)!=ctx.token_cost
                                or ctx.token_cost>600):
                            raise ValueError("dispatch mismatch")

                        def send(name,max_input,max_output):
                            from backend.memory.calls import acknowledge
                            dispatch = req()
                            plan = dict(input_digest=policies[i].input_digest,base=count(prompts[i]),prompt=count(message),
                                        candidates=[e.revision_id for e in hits.entries])
                            if name!="offline-drill" or node.validate_context(dispatch,ctx,dispatch=plan)!="send":
                                raise ValueError("unsafe dispatch")
                            output = model(message)
                            valid = node.validate_context(req(),ctx,after=True)=="send"
                            n,m = count(message),count(output)
                            response = dict(id=uuid4().hex,model=name,answer=output,
                                            usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))
                            acknowledge(server,grants[i],dispatch.request_id,response,
                                        "returned" if valid else "discarded",m,expected_model=name)
                            if not valid:
                                raise ValueError("stale model result")
                            return response

                        results.append(json.loads(invoke(count(message),256,send)["answer"]))
                        traces.append(Trace(query=policies[i].node.node_id,
                            candidates=[e.revision_id for e in hits.entries],selected=list(ctx.revision_ids),
                            sent=sent,memory_tokens=ctx.token_cost,retrieval_ms=latency))
            version = server.publish_results(req(),tuple(g.attempt for g in grants),version)
    service.finish(req(),run,version,"completed")
    return results,traces


def diagnostics(plan,inputs,bundle):
    from backend.memory.evaluation import Trial
    cases = {c.case:c for c in plan.cases}
    data = {}
    for arm in "BC":
        for line in (bundle/f"trials-{arm}.jsonl").read_bytes().splitlines():
            t = Trial.model_validate_json(line)
            if t.arm=="A" and arm=="C":
                continue
            c = cases[t.case]
            expected = {x.query:set(x.relevant) for x in c.labels}
            joint = [x for x in t.traces if len(expected[x.query])>=2]
            ok = t.passed and t.outcome=="completed" and t.elapsed_ms<=plan.timeout_ms and (
                t.input_tokens+t.output_tokens<=plan.token_limit)
            for name in ("all",inputs[t.case]["family"],c.scenario):
                metrics = data.setdefault(name,{}).setdefault("A" if t.arm=="A" else arm,Counter())
                metrics.update(tasks=1,passed=int(ok),tokens=t.input_tokens+t.output_tokens,
                               queries=len(t.traces),joint_queries=len(joint),
                               joint_complete=sum(set(x.sent)==expected[x.query] for x in joint))
    for values in data.values():
        values["within_15_percent"] = values["C"]["tokens"]*100<=values["A"]["tokens"]*115
    return data


def rehearse(root,seal,tokenizer,output):
    from tokenizers import Tokenizer
    frozen = check_freeze(root,seal)
    if output.resolve().is_relative_to(root.resolve()):
        raise ValueError("keep results outside the frozen set")
    source = root/"drill"
    plan = Plan.model_validate_json((source/"locked/plan-C.json").read_bytes())
    if (plan.experiment!="business-drill-v1" or plan.tokenizer!=sha(tokenizer.read_bytes())
            or plan.split!="synthetic" or plan.model!="offline-drill"):
        raise ValueError("unexpected sampler or tokenizer")
    tok = Tokenizer.from_file(str(tokenizer))
    tok.no_padding()
    tok.no_truncation()

    def count(text):
        return len(tok.encode(text,add_special_tokens=False).ids)

    output.mkdir(mode=0o700)
    registry = output/"registry.json"
    registry.write_bytes((source/"registry.json").read_bytes())
    registry.chmod(0o600)
    pin = frozen["files"]["drill/registry.json"]
    entry = Registry.model_validate_json(registry.read_bytes())
    if entry.mode!="drill":
        raise ValueError("offline only")
    limits = Limits.model_validate(json.loads((source/"policy.json").read_text())["simulation"])
    inputs = json.loads((source/"inputs.json").read_text())
    expected = json.loads((source/"answers.json").read_text())
    snapshot = gzip.decompress((source/"snapshot.db.gz").read_bytes())
    if sha(snapshot)!=plan.snapshot:
        raise ValueError("fixture mismatch")
    rng = random.Random(plan.seed)
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)/"vault"
        ledger = Ledger(vault,initialize(source/"locked",registry,pin,limits,vault))
        runner = Runner(source/"locked",registry,ledger)
        for case in plan.cases:
            for arm in rng.sample("ABC",3):
                def executor(strategy,raw,invoke):
                    with tempfile.TemporaryDirectory(dir=tmp) as isolated:
                        path = Path(isolated)/"trial.db"
                        path.write_bytes(snapshot)
                        answers,traces = execute(path,case.group,json.loads(raw),strategy,count,invoke)
                    return dict(outcome="completed",passed=answers==expected[case.case],
                                traces=traces,boundary_events=0)
                runner.execute(case.case,0,arm,encode(inputs[case.case]).encode(),executor)
        check_freeze(root,seal)
        raw = Path(tmp)/"events.jsonl"
        ledger.export(raw)
        bundle = output/"bundle"
        gate = pack(source/"locked",registry,pin,raw,bundle)
        if gate["eligible"]:
            raise RuntimeError("unexpected formal release")
        if set(gate["formal_blockers"])=={"locked","provider_usage"} and all(gate["checks"].values()):
            release = exercise_release(output,frozen["files"]["drill/locked/lock.json"],pin,entry,ledger,gate)
        else:
            release = preflight(bundle,entry.registration,output/"absent",output/"absent","demo","drill",
                                registry=registry,pin=pin,ledger=ledger)
            release.pop("gate")
        check_freeze(root,seal)
        report = dict(version=VERSION,seal=seal,authorization=ZERO,release=release,gate=gate,
                      usage=ledger.status(),slices=diagnostics(plan,inputs,bundle))
        (output/"report.json").write_text(json.dumps(report,indent=2))
        return report


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["freeze","check","rehearse"])
    parser.add_argument("root",type=Path)
    parser.add_argument("--seal")
    parser.add_argument("--tokenizer",type=Path)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    if args.action!="check" and not args.tokenizer:
        parser.error("local tokenizer required")
    if args.action=="freeze":
        print(freeze(args.root,args.tokenizer))
    elif args.action=="check":
        print(json.dumps(check_freeze(args.root,args.seal),indent=2))
    elif args.output:
        result = rehearse(args.root,args.seal,args.tokenizer,args.output)
        print(json.dumps(dict(release=result["release"],metrics=result["slices"]["all"]),indent=2))
        if result["release"]["reason"]!="drill_only":
            raise SystemExit(2)
    else:
        parser.error("output required")
