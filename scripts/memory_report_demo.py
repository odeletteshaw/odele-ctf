"""Loopback-only report console. Synthetic keys, isolated database, no provider credentials."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.memory.authorization import Evidence, commitment
from backend.memory.build import build_id
from backend.memory.release import Trust, Vote
from backend.memory.report_gate import ReportGate, MODEL
from backend.memory.report_console import report_router
from backend.memory.api import memory_router
from backend.memory.repositories.base import encode
from scripts.memory_sampling import Policy, Ledger, _create_vault, sha


class SimulatedRoles:
    """Throwaway signatures for a non-formal rehearsal only."""
    def __init__(self):
        self.keys = {r:Ed25519PrivateKey.generate() for r in ("operator","evaluator")}
        self.trust = Trust(revoked=[],**{r:k.public_key().public_bytes_raw().hex() for r,k in self.keys.items()})

    def votes(self,release,digest,expires):
        result = []
        for role,key in self.keys.items():
            v = Vote(role=role,release=release,digest=digest,decision="approve",
                     issued=int(time.time()),expires=expires,signature="0"*128)
            result.append(v.model_copy(update={"signature":key.sign(v.payload()).hex()}))
        return result

    def permit(self,info,vault):
        if info["mode"] not in ("interactive","drill") or info["model"]!=MODEL:
            raise ValueError("simulation only")
        evidence = Evidence(entry="tool_free",isolation=sha(b"isolated-report-simulation"),
                            coverage=sha(b"simulated-report-http"))
        votes = self.votes("sample-"+info["registration"],commitment(info,vault,evidence),
                           info["policy"]["expires"])
        return dict(trust=self.trust.model_dump(),votes=[v.model_dump() for v in votes],
                    evidence=evidence.model_dump())

    def gate(self,ledger,project,sample=None):
        ticket = dict(release="mock-"+ledger.binding[:24],project=project,scope="one-project-canary",
                      mode=ledger.info["mode"],build=ledger.info["build"],strategy=ledger.info["candidate"],
                      sampling=dict(binding=ledger.binding),registry_pin=ledger.info["pin"])
        votes = self.votes(ticket["release"],sha(encode(ticket).encode()),ledger.policy.expires)
        return ReportGate(ledger,ticket,self.trust,votes,sample)


def interactive(root,project,**limits):
    policy = Policy(currency="USD",input_nano=1000,output_nano=2000,max_nano=500_000_000,
                    max_tokens=400000,max_calls=2000,expires=int(time.time())+23*3600,
                    window_seconds=86400,min_pairs=100,max_error_bps=100)
    policy = Policy.model_validate(policy.model_dump()|limits)
    vault = root/"web-vault"
    roles = SimulatedRoles()
    info = dict(build=build_id(),registration=sha(os.urandom(32)),pin=sha(os.urandom(32)),
                model=MODEL,mode="interactive",candidate="p1-text-v3",policy=policy.model_dump())
    info["permit"] = roles.permit(info,vault)
    return roles.gate(Ledger(vault,_create_vault(vault,info)),project)


def site(manager,gate,ui):
    from backend.controller import Controller

    class LocalController(Controller):
        def _cleanup_stale_envs(self):
            pass  # No platform connection in this app.

    controller = LocalController(manager)
    app = FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=["127.0.0.1","localhost"])

    @app.middleware("http")
    async def local_only(request: Request,call_next):
        if request.method!="GET" and request.headers.get("origin") not in (None,str(request.base_url).rstrip("/")):
            return JSONResponse({"detail":"仅限本机同源操作"},403)
        return await call_next(request)

    app.include_router(report_router(controller,gate))
    app.include_router(memory_router(manager))

    @app.get("/api/sessions/{sid}")
    def session(sid: int):
        with manager._persistence:
            s = controller.get_session(sid)
            if not s:
                raise HTTPException(404)
            return dict(id=s.id,title=s.title,status=s.state["status"],memory_task=True,
                        progress=manager.session_progress(s,history=True))

    @app.post("/api/sessions/{sid}/stop")
    def stop(sid: int):
        s = controller.get_session(sid)
        if not s:
            raise HTTPException(404)
        manager.stop(s)
        return dict(ok=True)

    app.mount("/assets",StaticFiles(directory=ui/"assets"))
    html = (ui/"index.html").read_text().replace('<html ', '<html data-report-demo="true" ')

    @app.get("/")
    def home():
        return RedirectResponse("/reports")

    @app.get("/reports")
    @app.get("/sessions/{sid}")
    @app.get("/memory")
    def page():
        return HTMLResponse(html,headers={"Cache-Control":"no-store"})
    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=18763)
    parser.add_argument("--ui",type=Path,default=Path("frontend/dist"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="report-demo-") as folder:
        root = Path(folder)
        path = root/"reports.db"
        os.environ.update(ODELE_DB=str(path),ODELE_MEMORY_PROJECT="demo",ODELE_REPORT_TASKS="governed",
                          DEEPSEEK_API_KEY="",CTF_API_KEY="",HF_HUB_OFFLINE="1",ODELE_MEMORY_MODE="auto")
        import uvicorn
        from backend.db import SCHEMA
        from backend.manager import Manager
        from scripts.migrate_memory import migrate
        with closing(sqlite3.connect(path)) as db:
            db.executescript(SCHEMA)
            migrate(db)
        with closing(Manager(path)) as manager:
            app = site(manager,interactive(root,manager.memory_project),args.ui)
            uvicorn.run(app,host="127.0.0.1",port=args.port,access_log=False,proxy_headers=False)


if __name__=="__main__":
    main()
