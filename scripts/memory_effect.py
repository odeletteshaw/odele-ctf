"""Sealed, offline paired library sorting benchmark. Never connects to a model provider."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import random
import secrets
import shutil
import sqlite3
import sys
import tempfile
import time
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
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
from scripts.memory_release import build_id
from scripts.memory_sampling import Ledger, Runner, initialize, Policy as SamplingPolicy
from scripts.migrate_memory import migrate

DESIGN = Path(__file__).resolve().parents[1]/"docs/design"
SCENES = (*SCENARIOS,"weak","tight","tiny","distractor")
FILES = ("library.db","inputs.json","answers.json","exclusions.jsonl","policy.json")


def exclusions():
    rows = set()
    for name in ("eval","retest","cost"):
        paths = sorted((DESIGN/f"memory-{name}-sample").glob("plan*.json"))
        if not paths:
            raise ValueError("missing prior evaluation")
        for path in paths:
            for c in Plan.model_validate_json(path.read_bytes()).cases:
                rows.add(Excluded(group=c.group,input_hash=c.input_hash).model_dump_json())
    previous = DESIGN/"memory-effect-sample"/"bundle"/"plan-C.json"
    for c in Plan.model_validate_json(previous.read_bytes()).cases:
        rows.add(Excluded(group=c.group,input_hash=c.input_hash).model_dump_json())
    for path in (DESIGN/"memory-effect-sample").glob("prior-*.jsonl"):
        rows.update(Excluded.model_validate_json(line).model_dump_json()
                    for line in path.read_bytes().splitlines())
    return ("\n".join(sorted(rows))+"\n").encode()


def manifest(root,tokenizer):
    import tokenizers
    return dict(tokenizers_version=tokenizers.__version__,files={name:sha((root/name).read_bytes()) for name in FILES},
                tokenizer=sha(tokenizer.read_bytes()),code=build_id(),
                plans={a:sha((root/"locked"/f"plan-{a}.json").read_bytes()) for a in "BC"},
                pin=sha((root/"registry.json").read_bytes()),
                lock=sha((root/"locked"/"lock.json").read_bytes()))


def prepare(root,tokenizer,*,frequency=False):
    root.mkdir(mode=0o700)
    seed = secrets.randbits(48)
    rng = random.Random(seed)
    source = root/"library.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1);")
        migrate(db)
    store = Store(source)
    cases,inputs,answers = [],{},{}
    subjects = ("poetry","travel","science","music","design","drama","maps","history",
                "art","nature","sports","gardening")
    scenes = SCENES
    if frequency:
        scenes += ("repeated","short")
        subjects = subjects[:6]+("地图","历史","艺术","自然","体育","园艺")
    for subject in subjects:
        for scene in rng.sample(scenes,len(scenes)):
            group = "library-"+uuid4().hex
            mm = LongTerm(store,group if scene!="foreign" else "elsewhere-"+group)
            field = rng.choice(("year","pages","copies"))
            wrong = "pages" if field=="year" else "year"
            phrase = f"{subject} shelf returns"
            cond = {"branch":"west" if scene=="mismatch" else "east"}
            positive = scene in ("corrected","relevant","tight","tiny","distractor","repeated","short")
            gold,blocked = [],[]
            previous = None
            if scene=="corrected":
                previous,old = publish(mm,f"{phrase} | {wrong}",cond,key="order")
                blocked.append(old)
            title = {"weak":f"{subject} book covers","empty":"journal archive"}.get(scene,phrase)
            item,rid = publish(mm,f"{title} | {field}",cond,previous,key="order")
            if positive:
                gold.append(rid)
            elif scene not in ("weak","empty"):
                blocked.append(rid)
            if scene=="conflict":
                _,other = publish(mm,f"{phrase} | {wrong}",{},key="order")
                blocked.append(other)
            if scene=="revoked":
                mm.revoke(req(),item,1)
            if scene=="deleted":
                mm.cleanup(req(),mm.delete(req(),item,1))
            if scene=="distractor":
                publish(mm,f"{subject} labels | {wrong}",cond,key="labels")

            batches,expected = [],[]
            repeated = scene in ("repeated","short")
            for _ in range(4 if repeated else 2):
                records = [dict(id=i,year=rng.randint(1940,2025),pages=rng.randint(48,720),
                                copies=rng.randint(1,15)) for i in range(1,rng.randint(3,4) if scene=="short" else rng.randint(4,11))]
                rng.shuffle(records)
                batches.append(records)
                # Score against a reference ordering determined before recall.
                order = field if positive else "id"
                expected.append([r["id"] for r in sorted(records,key=lambda x:(x[order],x["id"]))])
            for team in ("single","parallel"):
                cid = "return-"+uuid4().hex
                data = dict(project=group,team=team,batches=batches,topic=phrase,
                            allowance={"tight":64,"tiny":1}.get(scene,600))
                if repeated:
                    data["independent_requests"] = True
                inputs[cid],answers[cid] = data,expected
                cases.append(Case(case=cid,group=group,team=team,scenario=scene,
                    input_hash=sha(encode(data).encode()),labels=[
                        Label(query=f"q{i}",relevant=gold,forbidden=blocked)
                        for i in range(4 if repeated else (1 if team=="single" else 2))]))
    rng.shuffle(cases)
    for name,values in (("inputs",inputs),("answers",answers)):
        (root/f"{name}.json").write_text(encode(values))
    plan = Plan(experiment="library-frequency-v1" if frequency else "library-sort-v1",split="synthetic",model="offline-drill",
                token_source="tokenizer",tokenizer=sha(tokenizer.read_bytes()),scorer="exact-list-v1",
                strategy="p1-text-v4" if frequency else "p1-text-v3",seed=seed,repeats=1,token_limit=4096,timeout_ms=10000,
                snapshot=sha(source.read_bytes()),cases=cases)
    policy = drill_policy().model_copy(update=dict(max_nano=5_000_000_000,max_tokens=2_000_000,
                                                  max_calls=3*sum(len(c.labels) for c in cases),expires=int(time.time())+86400))
    (root/"policy.json").write_text(policy.model_dump_json())
    excluded = exclusions()
    (root/"exclusions.jsonl").write_bytes(excluded)
    frozen = lock(plan,excluded,root/"locked",mode="drill")
    enroll(root/"locked",excluded,frozen,root/"registry.json")
    data = encode(manifest(root,tokenizer)).encode()
    (root/"manifest.json").write_bytes(data)
    return sha(data)


def assert_frozen(root,tokenizer,seal):
    data = (root/"manifest.json").read_bytes()
    if sha(data)!=seal or json.loads(data)!=manifest(root,tokenizer):
        raise ValueError("changed holdout, code or tokenizer")
    return json.loads(data)


def mock_model(message):
    # No access to the strategy, labels, reference answers or source database.
    lines = message.splitlines()
    task = json.loads(lines[0])
    field = "id"
    for line in lines[2:]:
        card = parse_card(line)
        field = card["claim"].split(" | ")[-1]
    answer = []
    for batch in task["batches"]:
        by_id = {r["id"]:r for r in batch}
        answer.append(sorted(sorted(by_id),key=lambda k:by_id[k][field]))
    return encode(answer)


def execute(path,data,strategy,count,invoke):
    project = data["project"]
    store = Store(path)
    run = RunService(store,project).start(req(),Start(project,1,"library"),
                                          (Step("sort","1"),),goal_ref="library")
    batches = data["batches"]
    chunks = [[b] for b in batches] if data["team"]=="parallel" or data.get("independent_requests") else [batches]
    prompts = [encode(dict(task="Sort each batch by remembered field ascending, tie by id. Default id. Return ids.",
                           branch="east",topic=data["topic"],batches=chunk)) for chunk in chunks]
    query = Query("shelve","sort",(),tuple(data["topic"].split()))
    policies = tuple(Policy(Node(f"q{i}","reader"),Access(project,"host",query,
        Budget(2048,256,count(prompt),32,allowance=data["allowance"]),
        lessons=() if strategy=="none" else ("order","labels"),conditions=(("branch","east"),),
        strategy="p1-text-v2" if strategy=="none" else strategy)) for i,prompt in enumerate(prompts))
    traces,answers = [],[]
    with MemoryServer(store,project,run,count_tokens=count) as server:
        peer,grants = server.open_wave(req(),policies)
        with MemoryClient(peer,grants) as client:
            def assemble(policy):
                node = client.bind(policy.node.node_id)
                start = time.perf_counter()
                hits = node.recall(req(),query)
                ctx = node.assemble(req(),hits,policy.access.budget.available)
                return node,hits,ctx,(time.perf_counter()-start)*1000

            # Retrieve concurrently. Each outbound call gets its own serial budget reservation.
            with ThreadPoolExecutor(len(chunks) if data["team"]=="parallel" else 1) as pool:
                prepared = list(pool.map(assemble,policies))
            for i,(node,hits,ctx,latency) in enumerate(prepared):
                message = prompts[i]+("\n"+ctx.rendered if ctx.rendered else "")
                n = count(message)
                refs = {c.ref:c.revision_id for c in ctx.citations}
                cards = [parse_card(s) for s in message.splitlines()[2:]]
                sent = [refs[x["ref"]] if "ref" in x else x["revision"] for x in cards]
                if (sent!=list(ctx.revision_ids) or count(ctx.rendered)!=ctx.token_cost
                        or ctx.token_cost>data["allowance"]):
                    raise ValueError("dispatch mismatch")

                def send(model,max_input,max_output):
                    if node.validate_context(req(),ctx)!="send":
                        raise ValueError("context changed")
                    output = mock_model(message)
                    m = count(output)
                    return dict(id=uuid4().hex,model=model,answer=output,
                                usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))

                response = invoke(n,256,send)
                answers.extend(json.loads(response["answer"]))
                traces.append(Trace(query=f"q{i}",candidates=[e.revision_id for e in hits.entries],
                                    selected=list(ctx.revision_ids),sent=sent,memory_tokens=ctx.token_cost,
                                    retrieval_ms=latency))
        server.finish_wave(req(),tuple(g.attempt for g in grants))
    return answers,traces


def sample(root,tokenizer,seal):
    from tokenizers import Tokenizer
    frozen = assert_frozen(root,tokenizer,seal)
    tok = Tokenizer.from_file(str(tokenizer))
    tok.no_padding()
    tok.no_truncation()

    def count(text):
        return len(tok.encode(text,add_special_tokens=False).ids)

    folder,registry,vault = root/"locked",root/"registry.json",root/"vault"
    entry = Registry.model_validate_json(registry.read_bytes())
    if entry.mode!="drill" or sha(exclusions())!=entry.exclusions:
        raise ValueError("mock model restricted to drill bundles")
    policy = SamplingPolicy.model_validate_json((root/"policy.json").read_bytes())
    ledger = Ledger(vault,initialize(folder,registry,frozen["pin"],policy,vault))
    runner = Runner(folder,registry,ledger)
    inputs = json.loads((root/"inputs.json").read_text())
    expected = json.loads((root/"answers.json").read_text())
    rng = random.Random(runner.plan.seed)
    for case in runner.plan.cases:
        for arm in rng.sample("ABC",3):
            def executor(strategy,task,invoke):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp)/"isolated.db"
                    shutil.copyfile(root/"library.db",path)
                    answers,traces = execute(path,json.loads(task),strategy,count,invoke)
                return dict(outcome="completed",passed=answers==expected[case.case],
                            traces=traces,boundary_events=0)
            runner.execute(case.case,0,arm,encode(inputs[case.case]).encode(),executor)
    assert_frozen(root,tokenizer,seal)
    ledger.export(root/"events.jsonl")
    gate = pack(folder,registry,frozen["pin"],root/"events.jsonl",root/"bundle")
    if gate["eligible"]:
        raise RuntimeError("synthetic data eligible")
    if set(gate["formal_blockers"])=={"locked","provider_usage"} and all(gate["checks"].values()):
        release = exercise_release(root,frozen["lock"],frozen["pin"],entry,ledger,gate)
    else:
        from scripts.memory_release import preflight
        release = preflight(root/"bundle",entry.registration,root/"absent",root/"absent",
                            "demo","drill",registry=registry,pin=frozen["pin"],ledger=ledger)
        release.pop("gate")
    assert_frozen(root,tokenizer,seal)
    result = dict(seal=seal,release=release,gate=gate)
    (root/"report.json").write_text(json.dumps(result,indent=2))
    return result


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("prepare","sample"))
    parser.add_argument("root",type=Path)
    parser.add_argument("--tokenizer",type=Path,required=True)
    parser.add_argument("--seal")
    parser.add_argument("--frequency",action="store_true")
    args = parser.parse_args()
    if args.action=="prepare":
        print(prepare(args.root,args.tokenizer,frequency=args.frequency))
    else:
        result = sample(args.root,args.tokenizer,args.seal)
        print(json.dumps(result["release"],indent=2))
        if result["release"]["reason"]!="drill_only":
            raise SystemExit(2)
