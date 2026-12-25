"""P1.8 restricted offline rehearsal. Never loads a provider, live database or deployment config."""
import argparse
import ast
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0,str(ROOT))


def restrict():
    """Protect against accidental access from cooperating Python processes, not hostile code."""
    if not sys.flags.isolated or os.environ.get("ODELE_DB")!=":memory:" or Path.cwd()!=ROOT:
        raise RuntimeError("isolated launch required")
    if any((ROOT/name).exists() for name in (".env","agent","docs",".git")):
        raise RuntimeError("workspace data in staged environment")
    if any(k.endswith(("_KEY","_TOKEN","_SECRET","_PASSWORD")) for k in os.environ):
        raise RuntimeError("unexpected credentials")
    child = __name__=="__mp_main__"
    def guard(event,args):
        if event=="socket.__new__" and args[1] in (socket.AF_INET,socket.AF_INET6):
            raise PermissionError("offline")
        if event in ("socket.connect","socket.getaddrinfo","subprocess.Popen","os.system"):
            raise PermissionError("offline")
        if event=="open" and isinstance(args[0],(bytes,str)):
            path = Path(os.fsdecode(args[0])).resolve()
            if path.name==".env" or (child and (path.is_relative_to(ROOT/"dataset")
                  or path.is_relative_to(ROOT/"scratch") or
                  (path.is_relative_to(ROOT/"results") and path.name!="charges.jsonl"))):
                raise PermissionError("private evaluator files")
    sys.addaudithook(guard)
    probes = [lambda:socket.socket(socket.AF_INET),lambda:(ROOT/".env").read_bytes()]
    if child:
        probes.append(lambda:(ROOT/"dataset/answers.json").read_bytes())
    for probe in probes:
        try:
            probe()
        except PermissionError:
            continue
        raise RuntimeError("isolation probe failed")


if __name__=="__mp_main__" or (__name__=="__main__" and sys.argv[1:2]==["internal"]):
    restrict()

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from backend.memory.authorization import Evidence, commitment, verify_permit
from backend.memory.build import inventory
from backend.memory.release import Trust, Vote
from scripts import memory_blind as blind
from scripts.memory_sampling import scope

VERSION = "P1.8-rc1"

EXPECTED = {
    "backend/memory/report_console.py:report_router.launch:controller.run_memory_task":"session_task",
    "backend/manager.py:Session.start:worker_main":"excluded",
    "backend/manager.py:Manager.new_session:session.start":"excluded",
    "backend/manager.py:Manager._prepare_attempt:session.start":"excluded",
    "backend/manager.py:Manager.start_pending_session:session.start":"excluded",
    "backend/controller.py:Controller.guidance_session:session.start":"excluded",
    "backend/controller.py:Controller.retry_session:s.start":"excluded",
    "backend/controller.py:Controller.manual_solve:self.manager.new_session":"excluded",
    "backend/controller.py:Controller._step_slot:self.manager.new_session":"excluded",
    "backend/controller.py:Controller.run_memory_task:self.manager.new_session[plan]":"session_task",
    "backend/controller.py:Controller.run_memory_task:self.manager.start_attempt[plan]":"session_task",
    "backend/manager.py:Manager.new_session:self.start_attempt[plan]":"session_task",
    "backend/manager.py:Manager.start_pending_session:self.start_attempt[plan]":"session_task",
    "backend/memory/session_tasks.py:Plan.execute:task_worker":"session_task",
    "backend/controller.py:Controller.guidance_session:self.manager.start_attempt":"lifecycle_only",
    "backend/controller.py:Controller.retry_session:self.manager.start_attempt":"lifecycle_only",
    "backend/manager.py:Manager.new_session:self.start_attempt":"lifecycle_only",
    "backend/manager.py:Manager.start_pending_session:self.start_attempt":"lifecycle_only",
    "backend/memory/review_worker.py:wave:worker_main":"preference_review",
    "backend/memory/task_worker.py:task_worker:worker_main":"tool_free",
}


def entries():
    found = {}
    class Scan(ast.NodeVisitor):
        parent = ""
        def visit_FunctionDef(self,node):
            old = self.parent
            self.parent = old+"."+node.name if old else node.name
            self.generic_visit(node)
            self.parent = old
        visit_ClassDef = visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self,node):
            name = ast.unparse(node.func)
            opts = {kw.arg:kw.value for kw in node.keywords}
            target = ast.unparse(opts["target"]) if "target" in opts else name
            if target.split(".")[-1]=="worker_main":
                args = opts.get("kwargs")
                kind = "excluded"
                if args is not None:
                    if not isinstance(args,ast.Dict) or len(args.keys)!=1:
                        raise ValueError("unknown worker arguments")
                    kind = ast.literal_eval(args.keys[0])
                self.record("worker_main",kind)
            elif name=="task_worker" or name.endswith(".run_memory_task"):
                self.record(name,"session_task")
            elif name.endswith((".new_session",".start_pending_session",".start_attempt")) and "plan" in opts:
                if ast.unparse(opts["plan"])!="plan":
                    raise ValueError("unexpected task plan")
                self.record(name+"[plan]","session_task")
            elif name.endswith(".start_attempt"):
                self.record(name,"lifecycle_only")
            elif name in ("session.start","s.start") or name.endswith((".new_session",".start_pending_session")):
                self.record(name,"excluded")
            self.generic_visit(node)

        def record(self,name,kind):
            key = f"{file}:{self.parent}:{name}"
            if key in found:
                raise ValueError("duplicate dispatch")
            found[key] = kind

    for file in inventory():
        if file.startswith("backend/") and file.endswith(".py"):
            Scan().visit(ast.parse((ROOT/file).read_text()))
    if found!=EXPECTED:
        raise ValueError(f"changed worker boundary: {set(found.items())^set(EXPECTED.items())}")
    return found


def digest(data):
    return blind.sha(blind.encode(data).encode())


def prepare(root,path):
    entries()
    old = blind.DESIGN/"memory-blind-sample/frozen"
    exclusions = set((old/"exclusions.jsonl").read_text().splitlines())
    exclusions.update(blind.prior(blind.Plan.model_validate_json((old/"locked/plan-C.json").read_bytes())))
    blind.freeze_set(root,path,False,exclusions,blind=True)
    raw = blind.encode(blind.manifest(root,VERSION)).encode()
    (root/"manifest.json").write_bytes(raw)
    return blind.sha(raw)


def internal(seal):
    coverage = entries()
    isolation = dict(isolated_python=True,clean_home=True,agent_absent=True,workspace_env_absent=True,
                     internet_socket_denied=True,child_dataset_denied=True,os_sandbox_attested=False)
    evidence = Evidence(entry="tool_free",coverage=digest(coverage),isolation=digest(isolation))
    def authorize(*params):
        info = scope(*params)
        if info["mode"]!="drill" or info["model"]!="offline-drill":
            raise ValueError("simulation only")
        vault = params[-1]
        keys = {r:Ed25519PrivateKey.generate() for r in ("operator","evaluator")}
        trust = Trust(revoked=[],**{r:key.public_key().public_bytes_raw().hex() for r,key in keys.items()})
        votes = []
        now = int(time.time())
        for role,key in keys.items():
            vote = Vote(role=role,release="sample-"+info["registration"],decision="approve",
                        digest=commitment(info,vault,evidence),signature="0"*128,
                        issued=now,expires=info["policy"]["expires"])
            votes.append(vote.model_copy(update={"signature":key.sign(vote.payload()).hex()}).model_dump())
        permit = dict(trust=trust.model_dump(),votes=votes,evidence=evidence.model_dump())
        for change in (dict(permit=dict(permit,votes=votes[:1])),
                       dict(policy=dict(info["policy"],max_calls=info["policy"]["max_calls"]+1)),
                       dict(mode="formal")):
            try:
                verify_permit(dict(info,permit=permit)|change,vault,now)
            except ValueError:
                continue
            raise RuntimeError("authorization bypass")
        return permit

    report = blind.run(ROOT/"dataset",seal,ROOT/"tokenizer.json",ROOT/"results",authorize=authorize,version=VERSION)
    report.update(version="P1.8-rc1",coverage=coverage,isolation=isolation,
                  sampling=dict(single_rejected=True,larger_budget_rejected=True,
                                formal_reuse_rejected=True,dual_simulated=True),
                  live_traffic=False,ready=False)
    (ROOT/"results/report.json").write_text(json.dumps(report,indent=2))
    if report["release"]["reason"]!="drill_only":
        raise RuntimeError("drill conditions unmet")


def run(root,seal,path,out):
    blind.check(root,seal,VERSION)
    if out.exists() or out.resolve().is_relative_to(root.resolve()):
        raise ValueError("new output outside dataset required")
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp).resolve()
        for file in inventory():
            (stage/file).parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(ROOT/file,stage/file)
        data = stage/"dataset"
        (data/"locked").mkdir(mode=0o700,parents=True)
        for file in (*blind.FILES,"manifest.json"):
            shutil.copyfile(root/file,data/file)
            (data/file).chmod(0o600)
        shutil.copyfile(path,stage/"tokenizer.json")
        for name in ("home","scratch"):
            (stage/name).mkdir(mode=0o700)
        env = dict(HOME=str(stage/"home"),TMPDIR=str(stage/"scratch"),ODELE_DB=":memory:",
                   ODELE_MEMORY_MODE="auto",HF_HUB_OFFLINE="1",PATH=os.defpath)
        with (root/"started").open("x") as claim:
            print(seal,file=claim)
        subprocess.run([sys.executable,"-I","-B","scripts/memory_readiness.py","internal","--seal",seal],
                       check=True,env=env,cwd=stage,timeout=600)
        blind.check(root,seal,VERSION)
        shutil.copytree(stage/"results",out)
        return json.loads((out/"report.json").read_bytes())


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["prepare","run","internal","check"])
    parser.add_argument("root",type=Path,nargs="?")
    parser.add_argument("--seal")
    parser.add_argument("--tokenizer",type=Path)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    if args.action=="internal":
        internal(args.seal)
    elif args.action=="prepare":
        print(prepare(args.root,args.tokenizer))
    elif args.action=="check":
        print(blind.check(args.root,args.seal,VERSION)["build"])
    else:
        print(json.dumps(run(args.root,args.seal,args.tokenizer,args.output)["release"],indent=2))
