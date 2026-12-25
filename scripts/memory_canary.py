"""Fail-closed routing for one approved project. Host submits completed paired windows."""
import time

from backend.memory.build import build_id
from backend.memory.evaluation import Count, Id, Record
from backend.memory.release import approved
from backend.memory.repositories.base import encode
from scripts.memory_bundle import sha
from scripts.memory_sampling import Positive
from scripts.migrate_memory import recover


class Window(Record):
    release: Id
    project: Id
    sequence: Positive
    observed: Positive
    pairs: Count
    baseline_tokens: Count
    candidate_tokens: Count
    regressions: Count
    errors: Count
    boundary_events: Count
    invalid_memory: Count
    inconsistent: bool


def issue(window, policy, previous, now):
    if window.inconsistent:
        return "database"
    if window.boundary_events or window.invalid_memory:
        return "unsafe_memory"
    seq,last = previous
    if (window.sequence!=seq+1 or not last<window.observed<=now
            or now-window.observed>=policy.window_seconds
            or (last and now-last>=policy.window_seconds)):
        return "telemetry_gap"
    if (window.pairs<policy.min_pairs or not window.baseline_tokens or not window.candidate_tokens):
        return "incomplete"
    if window.errors*10000>policy.max_error_bps*window.pairs:
        return "errors"
    if window.regressions*100>2*window.pairs:
        return "quality"
    if window.candidate_tokens*100>115*window.baseline_tokens:
        return "cost"
    return None


def route(ledger,ticket,trust,votes,project,window=None,*,acceptance=None):
    """Use on each routing decision, including when no new telemetry arrives."""
    now = int(time.time())
    digest = sha(encode(ticket).encode())
    release = ticket["release"]
    if (project!=ticket["project"] or ticket["scope"]!="one-project-canary"
            or ticket["strategy"] not in ("p1-text-v3","p1-text-v4")
            or ticket["strategy"]!=ledger.info.get("candidate","p1-text-v3") or ticket["mode"]!=ledger.info["mode"]
            or ticket["sampling"]["binding"]!=ledger.binding
            or ticket["registry_pin"]!=ledger.info["pin"]):
        return dict(strategy=None,action="deny",reason="scope")
    if ticket["mode"]=="formal":
        expected = (ledger.info.get("permit") or {}).get("evidence")
        if (not expected or expected.get("entry")!="tool_free" or acceptance!=expected
                or ticket.get("acceptance")!=expected):
            return dict(strategy=None,action="deny",reason="acceptance")
    with ledger.transaction() as (db,control):
        row = db.execute("SELECT * FROM canary WHERE release=?",(release,)).fetchone()
        seq,last,stop = (row["seq"],row["observed"],row["stopped"]) if row else (0,0,None)
        if row and row["digest"]!=digest:
            return dict(strategy=None,action="deny",reason="different_ticket")
        if not stop:
            if ticket["mode"]=="formal" and (ticket.get("build")!=ledger.info.get("build")
                    or ticket.get("build")!=build_id() or not ticket.get("statement")):
                stop = "release_evidence"
            elif control["revoked"] or (ticket["mode"]=="formal" and (trust is None or votes is None)) or not approved(trust,votes,release,digest,now):
                stop = "approval"
            elif window is not None:
                try:
                    window = Window.model_validate(window)
                except ValueError:
                    stop = "invalid_window"
                else:
                    if window.release!=release or window.project!=project:
                        stop = "wrong_source"
                    else:
                        stop = issue(window,ledger.policy,(seq,last),now)
                        seq,last = window.sequence,window.observed
            elif not row and ticket["mode"]=="formal":
                return dict(strategy=None,action="observe_only",reason="first_window_required")
            elif not row:
                # First dispatch starts the bounded observation period.
                last = now
            elif now-last>=ledger.policy.window_seconds or now<last:
                stop = "telemetry_gap"
            db.execute("INSERT OR REPLACE INTO canary VALUES(?,?,?,?,?)",
                       (release,digest,seq,last,stop))
        if stop:
            return dict(strategy=None,action="freeze_and_recover" if stop=="database" else "stop",
                        reason=stop)
        if ticket["mode"]!="formal":
            return dict(strategy=None,action="observe_only",reason="drill")
        return dict(strategy=ticket["strategy"],action="canary",reason="approved")


def recovery_copy(ledger,ticket,current,backup,output):
    """Run after the host has frozen writes. Recovery always creates a separate image."""
    from scripts.memory_release import backup_digest
    digest = sha(encode(ticket).encode())
    with ledger.transaction() as (db,_):
        row = db.execute("SELECT stopped FROM canary WHERE release=? AND digest=?",
                         (ticket["release"],digest)).fetchone()
        if not row or row[0]!="database" or backup_digest(backup)!=ticket["backup"]:
            raise ValueError("unverified recovery")
        from scripts.migrate_memory import readonly
        with readonly(current) as live:
            sources = live.execute("SELECT source_id,backup_digest FROM migration_snapshot").fetchall()
            if sources!=[(ticket["candidate"]["source"],ticket["backup"])]:
                raise ValueError("different migration")
        return recover(current,backup,output,incident=True)
