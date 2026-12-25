"""Read-only release preflight. Never changes the live path, feature flags or worker traffic."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from pydantic import TypeAdapter

from backend.memory.build import build_id
from backend.memory.metering import reconcile_statement
from backend.memory.audit import digest, integrity, reconcile
from backend.memory.evaluation import Id
from backend.memory.release import Trust, Vote, approved
from backend.memory.repositories.base import encode
from backend.memory.switch import mode
from scripts.check_memory_release import check
from scripts.memory_rollback_drill import drill
from scripts.memory_bundle import verify
from scripts.memory_sampling import Ledger, audit
from scripts.migrate_memory import readonly, _recover
from backend.memory.billing import release_totals
from backend.memory.host import exclusive

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ("plan-B.json","plan-C.json","trials-B.jsonl","trials-C.jsonl","usage.jsonl","timing.jsonl")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def fingerprints(folder):
    return {f:sha(folder/f) for f in EVIDENCE if (folder/f).is_file()}


def snapshot(candidate):
    with exclusive(candidate):
        return _snapshot(candidate)


def _snapshot(candidate):
    with readonly(candidate) as db:
        if mode(db)!="p1":
            raise ValueError("candidate not ready")
        row = db.execute("SELECT source_id,state,backup_digest,baseline,journal_checksum,frozen_digest,batches FROM migration_snapshot").fetchall()
        if len(row)!=1 or row[0][1]!="ready":
            raise ValueError("unknown source")
        reconcile(db,row[0][0])
        if (db.execute("SELECT 1 FROM memory_jobs WHERE kind='delete' AND status<>'done'").fetchone()
                or db.execute("SELECT 1 FROM runs WHERE status='running'").fetchone()):
            raise ValueError("candidate busy")
        return dict(source=row[0][0],database=digest(db),backup=row[0][2],billing=release_totals(db),
                    journal=hashlib.sha256(encode(row[0]).encode()).hexdigest())


def backup_digest(path):
    with readonly(path) as db:
        integrity(db)
        return digest(db)


def preflight(folder,registered,candidate,backup,project,release,*,trust=None,votes=None,registry=None,pin=None,ledger=None,statement=None,statement_pin=None):
    with exclusive(candidate):
        return _preflight(folder,registered,candidate,backup,project,release,trust=trust,votes=votes,
                          registry=registry,pin=pin,ledger=ledger,statement=statement,statement_pin=statement_pin)


def _preflight(folder,registered,candidate,backup,project,release,*,trust=None,votes=None,registry=None,pin=None,ledger=None,statement=None,statement_pin=None):
    for value in (project,release):
        TypeAdapter(Id).validate_python(value)
    before = fingerprints(folder)
    build = build_id()
    if registry is None or not pin:
        gate = check(folder,registered)
        return dict(ready=False,reason="registration_required" if gate["eligible"] else "measurement_gate",gate=gate)
    entry,gate = verify(folder,registry,pin)
    if entry.registration!=registered:
        raise ValueError("wrong registration")
    rehearsal = entry.mode=="drill"
    if rehearsal:
        passed = (set(gate["formal_blockers"])=={"locked","provider_usage"}
                  and all(gate["checks"].values()) and "simulated_totals" in gate)
    else:
        passed = gate["eligible"] and "provider_totals" in gate
    if not passed:
        return dict(ready=False,reason="measurement_gate",gate=gate)
    if len(before)!=len(EVIDENCE) or candidate.samefile(backup):
        raise ValueError("missing evidence or invalid backup")
    if ledger is None:
        return dict(ready=False,reason="sampling_ledger_required",gate=gate)
    if ledger.info.get("build")!=build:
        raise ValueError("release differs from sampled build")
    candidate_strategy = gate.get("candidate","p1-text-v3")
    if ledger.info.get("candidate","p1-text-v3")!=candidate_strategy:
        raise ValueError("unregistered strategy")
    sampling = audit(ledger,folder,registry,pin)
    billing = None
    if statement is not None:
        if statement.resolve().is_relative_to(folder.resolve()):
            raise ValueError("separate provider export required")
        billing = reconcile_statement((folder/"usage.jsonl").read_bytes(),statement.read_bytes(),ledger.policy)
        if billing["digest"]!=statement_pin:
            raise ValueError("untrusted provider export")
    elif not rehearsal:
        return dict(ready=False,reason="provider_statement_required",gate=gate)
    state = _snapshot(candidate)
    backup_hash = backup_digest(backup)
    if backup_hash != state["backup"]:
        raise ValueError("wrong migration backup")
    with tempfile.TemporaryDirectory() as tmp:
        route = _recover(candidate,backup,Path(tmp)/"rollback.db",incident=True)
    proof = drill()
    if (not proof["passed"] or state!=_snapshot(candidate) or fingerprints(folder)!=before
            or sha(registry)!=pin or backup_digest(backup)!=backup_hash or build_id()!=build):
        raise ValueError("release inputs changed")
    if billing and sha(statement)!=statement_pin:
        raise ValueError("provider export changed")
    status = ledger.status()
    if status["revoked"] or status["active"] or status["calls"]!=sampling["calls"]:
        raise ValueError("sampling changed")
    acceptance = (ledger.info.get("permit") or {}).get("evidence")
    ticket = dict(acceptance=acceptance,statement=billing,sampling=sampling,release=release,project=project,strategy=candidate_strategy,scope="one-project-canary",
                  registration=registered,registry_pin=pin,mode=entry.mode,evidence=before,build=build,candidate=state,
                  backup=backup_hash,rollback=route,drill="passed")
    key = hashlib.sha256(encode(ticket).encode()).hexdigest()
    with ledger.transaction() as (db,control):
        existing = db.execute("SELECT digest,stopped FROM canary WHERE release=?",(release,)).fetchone()
        if control["revoked"] or (existing and (existing["stopped"] or existing["digest"]!=key)):
            return dict(ready=False,reason="canary_blocked",gate=gate)
    ready = trust is not None and votes is not None and approved(trust,votes,release,key,int(time.time()))
    if rehearsal:
        return dict(ready=False,reason="drill_only",signatures_verified=ready,
                    digest=key,ticket=ticket,gate=gate)
    return dict(ready=ready,reason="approved_for_canary" if ready else "approval_required",
                digest=key,ticket=ticket,gate=gate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    for name in ("registered","project","release"):
        parser.add_argument("--"+name,required=True)
    for name in ("candidate","backup","trust","votes"):
        parser.add_argument("--"+name,type=Path,required=name in ("candidate","backup"))
    parser.add_argument("--statement",type=Path)
    parser.add_argument("--statement-pin")
    parser.add_argument("--registry",type=Path)
    parser.add_argument("--pin")
    parser.add_argument("--vault",type=Path)
    parser.add_argument("--binding")
    args = parser.parse_args()
    try:
        trust = votes = None
        if args.trust or args.votes:
            if not args.trust or not args.votes or args.trust.resolve().is_relative_to(args.folder.resolve()):
                raise ValueError("external trust required")
            trust = Trust.model_validate_json(args.trust.read_bytes())
            votes = [Vote.model_validate_json(line) for line in args.votes.read_bytes().splitlines()]
        ledger = Ledger(args.vault,args.binding) if args.vault and args.binding else None
        report = preflight(args.folder,args.registered,args.candidate,args.backup,args.project,
                           args.release,trust=trust,votes=votes,registry=args.registry,pin=args.pin,ledger=ledger,
                           statement=args.statement,statement_pin=args.statement_pin)
    except (ValueError,KeyError,TypeError,OSError,RuntimeError,sqlite3.Error) as exc:
        report = dict(ready=False,reason="preflight_failed",error=type(exc).__name__)
    print(json.dumps(report,indent=2))
    if not report["ready"]:
        raise SystemExit(2)


if __name__=="__main__":
    main()
