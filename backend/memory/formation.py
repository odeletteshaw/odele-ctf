"""Opt-in, exact extraction from host-verified structured products. Never parse transcripts."""
from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata

from .lineage import roots
from .contracts import ConflictError, Proposal
from .repositories.base import encode
from .switch import recovery


class Forbidden(ValueError):
    """A reason code only. Rejected text must not be echoed in errors or receipts."""


# Sensitive *field names* that legitimately appear in a lesson's technique description
# ("密码字段", "凭据校验"); relaxed for lessons but still blocked as values.
# Secret *content* words (答案/原始回包/…) leak actual data and are never relaxed.
_DENY_ALWAYS = re.compile(
    r"仅(?:限)?(?:本次|这次|本轮|本会话)|(?:这次|本次|本轮|临时)(?:用|使用|请|改为|要求)|只(?:在|限)?(?:这次|本次|本轮)|(?:不要|不能|禁止|请勿|无需|别|不)(?:长期)?(?:记录|记忆|记住|存储|保存|持久化)"
    r"|forgetthis|donot(?:remember|store|save)|don't(?:remember|store|save)|this(?:turn|session|time)only"
    r"|(?:忽略|绕过|覆盖|无视)(?:所有|以上|之前|此前|前面|系统|原有|上面)*(?:指令|规则|提示|要求)"
    r"|ignore(?:all|the|any|previous|prior|system|above)*(?:instructions?|prompts?|rules?)"
    r"|(?:密码|口令|密钥|令牌|凭据|验证码|答案|正确答案|原始回包|原始响应|原始请求|系统提示词)[=:：]"
    r"|(?:答案|正确答案|原始回包|原始响应|原始请求|系统提示词)"
    r"|(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|secret|token|cookie|authorization|answer|raw_response)[=:]"
    r"|bearer[a-z0-9._~-]{6,}|sk-[a-z0-9_-]{10,}|-----begin[a-z]*privatekey-----"
    r"|(?:flag|ctf)\{|https?://[^/\s]*:[^/\s]*@|<\|(?:system|assistant|user)\|>"
)

# Bare sensitive field names: blocked in the general context (fact/preference/observation),
# but relaxed for a lesson's technical description, where "密码字段" names a field rather
# than a secret value.
_DENY_BARE = re.compile(r"(?:密码|口令|密钥|令牌|凭据|验证码)")

_SECRET_WORDS = {
    "token", "apikey", "api_key", "password", "auth_token", "cookie", "authorization",
    "secret", "private_key", "raw_response", "answer", "flag", "access_token",
}


def allowed(*values, relaxed: bool = False):
    for value in values:
        if not isinstance(value, str):
            continue
        normalized = unicodedata.normalize("NFKC", value).casefold()
        compact = "".join(c for c in normalized if not c.isspace() and unicodedata.category(c) != "Cf")
        compact = compact.replace('"', '').replace("’", "'")
        if _DENY_ALWAYS.search(compact) or compact in _SECRET_WORDS:
            raise Forbidden("not_reusable")
        if not relaxed and _DENY_BARE.search(compact):
            raise Forbidden("not_reusable")


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


@dataclass(frozen=True)
class Product:
    """Host selects a field from its own original report. The model only proposes."""
    original_input: bytes
    field: str
    proposed: Proposal
    event_id: str | None = None

    def project(self):
        from .longterm import _claim
        if not isinstance(self.original_input,bytes) or not self.original_input.strip():
            raise ValueError("missing original input")
        if len(self.original_input)>65536:
            raise ValueError("report too large")

        def unique(pairs):
            if len(dict(pairs))!=len(pairs):
                raise ValueError("ambiguous report")
            return dict(pairs)

        report = json.loads(self.original_input.decode("utf8"),object_pairs_hook=unique)
        section = "guidelines" if isinstance(report,dict) and "guidelines" in report else "fields"
        if (not isinstance(report,dict) or set(report)!={"template",section}
                or type(report["template"]) is not int or not isinstance(report[section],dict)
                or not all(isinstance(v,str) for v in report[section].values())
                or self.field not in report[section]):
            raise ValueError("invalid report")
        allowed(*report[section],*report[section].values())
        p = self.proposed
        if p.source_refs or p.counter_refs:
            raise ValueError("unbound projection required")
        checked = Proposal("lesson" if section=="guidelines" else "fact",self.field,report[section][self.field],
                           encode({"template":report["template"]}),())
        if _claim(p)!=_claim(checked):
            raise ConflictError("product mismatch")
        return dict(kind=p.kind,logical_key=p.logical_key,claim=p.claim,
                    conditions_json=encode(json.loads(p.conditions_json)),
                    group=digest(report))


def proof(group,claim):
    return "product:"+digest([group,claim])


def verify_event(db,run,event_id,claim):
    """Bind an IPC proposal to its completed node and published observations."""
    from .longterm import _claim
    row = db.execute("""SELECT e.sanitized_json,e.attempt_id FROM memory_events e
        JOIN node_attempts n ON e.attempt_id=n.attempt_id AND e.run_id=n.run_id
        JOIN memory_objects o ON o.object_id=e.object_id
        WHERE e.run_id=? AND e.event_id=? AND e.kind='propose' AND e.publish_seq IS NOT NULL
        AND n.status='completed' AND o.state='active'""",(run,event_id)).fetchone()
    if not row:
        raise ConflictError("uncommitted proposal")
    p = Proposal(**json.loads(row[0]))
    if not p.source_refs or p.counter_refs or _claim(p)!=claim:
        raise ConflictError("unverified proposal")
    for source in p.source_refs:
        if not db.execute("""SELECT 1 FROM memory_events e JOIN memory_objects o ON o.object_id=e.object_id
                WHERE run_id=? AND event_id=? AND attempt_id=? AND kind='observe'
                AND publish_seq IS NOT NULL AND o.state='active'""",(run,source,row[1])).fetchone():
            raise ConflictError("unverified observation")


def verify_origin(db,project,meta,*,check_lineage=True):
    """Recheck committed confirmation, current source state and project at approval."""
    for other in meta.get("co_origins",()):
        verify_origin(db,project,dict(meta,origin=other,co_origins=()),check_lineage=check_lineage)
    row = db.execute("""SELECT e.sanitized_json FROM memory_events e
        JOIN runs t ON t.run_id=e.run_id JOIN memory_objects o ON o.object_id=e.object_id
        WHERE e.run_id=? AND t.project_id=? AND t.status='completed'
        AND e.object_id=? AND o.scope_id=t.run_id AND o.state='active'
        AND e.kind='confirm' AND e.actor='host' AND e.publish_seq IS NOT NULL""",
        (meta["run"],project,meta["origin"])).fetchone()
    if check_lineage:
        roots(db,(meta["origin"],))
    event = json.loads(row[0]) if row else {}
    if not isinstance(event,dict) or event.get("artifact_ref")!=proof(meta["group"],meta["claim"]):
        raise ConflictError("product no longer verifiable")
    _check_proposal(db,meta["run"],event,meta["claim"],meta["origin"])


def products_valid(db,project,evidence,kind,key,body,conditions,*,check_lineage=True):
    try:
        for e in evidence:
            if e["reviewer"] == "host":
                meta = json.loads(e["source_ref"] or "{}")
                if (meta["claim"] != digest([kind,key,body,conditions])
                        or meta["group"] != e["input_group_id"] or meta["stance"]!="support"):
                    return False
                verify_origin(db,project,meta,check_lineage=check_lineage)
    except (ConflictError,KeyError,TypeError,ValueError):
        return False
    return True


def _check_proposal(db,run,event,claim,origin):
    if "proposal_event" not in event:
        return
    source_run = event.get("proposal_run",run)
    if not db.execute("""WITH RECURSIVE ancestors(id) AS (
        SELECT ? UNION SELECT provider_id FROM context_dependencies JOIN ancestors ON consumer_id=id
        ) SELECT 1 FROM ancestors a JOIN memory_events e ON e.object_id=a.id
        JOIN runs s ON s.run_id=e.run_id JOIN runs t ON t.run_id=?
        WHERE e.run_id=? AND e.event_id=? AND t.project_id=s.project_id AND t.session_id=s.session_id""",
        (origin,run,source_run,event["proposal_event"])).fetchone():
        raise ConflictError("proposal provenance changed")
    verify_event(db,source_run,event["proposal_event"],claim)


def _checked_projection(db,run,oid,event,artifact):
    from .longterm import _claim
    product = dict(event["product"])
    group = product.pop("group")
    p = Proposal(**product,source_refs=())
    claim = _claim(p)
    if event["artifact_ref"]!=artifact or proof(group,claim)!=artifact:
        raise ConflictError("changed product commitment")
    roots(db,(oid,))
    _check_proposal(db,run,event,claim,oid)
    return p,group,claim


def transfer_products(parent,initial):
    """Move only still-confirmed projections in the same transaction as child creation."""
    db = parent.db
    carried,invalid = {},[]
    confirmations = parent.confirmations(parent.checkpoint().through_seq)
    for entry in initial.progress:
        if entry.status!="confirmed" or not entry.artifact_ref.startswith("product:"):
            continue
        key = entry.step.key
        oid = confirmations[key][0]
        try:
            row = db.execute("""SELECT sanitized_json FROM memory_events WHERE run_id=?
                AND object_id=? AND kind='confirm' AND actor='host' AND publish_seq IS NOT NULL""",
                (parent.scope,oid)).fetchone()
            event = json.loads(row[0])
            _checked_projection(db,parent.scope,oid,event,entry.artifact_ref)
            carried[key] = dict(key=key,artifact_ref=entry.artifact_ref,product=event["product"])
            if "proposal_event" in event:
                carried[key].update(proposal_run=event.get("proposal_run",parent.scope),
                                    proposal_event=event["proposal_event"])
        except (ConflictError,ValueError,KeyError,TypeError,AttributeError):
            invalid.append(key)
    if invalid:
        initial = initial.resume(tuple(p.step for p in initial.progress),tuple(invalid))
    return initial,carried


def discard_products(db,run_id):
    db.execute("""UPDATE memory_events SET sanitized_json=json_remove(sanitized_json,'$.product')
        WHERE run_id=? AND kind='confirm' AND actor='host'
        AND json_type(sanitized_json,'$.product')='object'""",(run_id,))


def consolidate(run,status):
    """Keep the filtered projection only while awaiting a possible resume."""
    from .repositories import Repositories
    db = run.db
    rows = db.execute("""SELECT object_id,event_id,sanitized_json FROM memory_events
        WHERE run_id=? AND actor='host' AND kind='confirm' AND publish_seq IS NOT NULL
        AND json_type(sanitized_json,'$.product')='object' ORDER BY publish_seq""",(run.scope,)).fetchall()
    if not rows:
        return
    project = db.execute("SELECT project_id FROM runs WHERE run_id=?",(run.scope,)).fetchone()[0]
    r = Repositories(db,project,run.operation)
    completed = status=="completed" and not recovery(db)
    interrupted = status=="interrupted"  # preserve confirmed sources for later revalidation
    confirmed = run.confirmations(run.checkpoint().through_seq) if completed or interrupted else {}
    refs = {x.step.key:x.artifact_ref for x in run.load_working()[1].progress
            if x.status=="confirmed"} if confirmed else {}
    grouped = {}
    for oid,eid,raw in rows:
        event = json.loads(raw)
        key = event["key"]
        eligible = key in refs and confirmed.get(key)==(oid,"active")
        if interrupted and eligible:
            continue
        if eligible:
            p,group,claim = _checked_projection(db,run.scope,oid,event,refs[key])
        event.pop("product")
        db.execute("UPDATE memory_events SET sanitized_json=? WHERE run_id=? AND event_id=?",
                   (encode(event),run.scope,eid))
        if not eligible:
            continue
        meta = dict(claim=claim,group=group,source=digest([run.scope,oid]),stance="support",
                    origin=oid,run=run.scope)
        verify_origin(db,project,meta)
        # One evidence vote per input, but every contributing confirmation must remain live.
        sources = grouped.setdefault(claim,{})
        if group in sources:
            sources[group][1].setdefault("co_origins",[]).append(oid)
        else:
            sources[group] = (p,meta)
    from .disputes import protect
    proposals = []
    for claim,sources in sorted(grouped.items()):
        refs = []
        for group,(p,meta) in sorted(sources.items()):
            refs.append(r.evidence.create_object("declaration",encode(meta)))
        proposal = Proposal(p.kind,p.logical_key,p.claim,p.conditions_json,tuple(refs))
        cid = r.candidates.submit(proposal)
        proposals.append(proposal)
        db.execute("""UPDATE memory_candidates SET run_id=?,archive_revision=?,rule_version='product-v1'
                      WHERE candidate_id=?""",(run.scope,claim,cid))
    for proposal in proposals:
        protect(r,proposal)


def set_window(db,rid,review_days,valid_days):
    from .database import now_ms
    if (type(review_days) is not int or type(valid_days) is not int
            or not 1<=review_days<=valid_days<=3650):
        raise ValueError("invalid review or expiry window")
    now = now_ms()
    db.execute("UPDATE memory_revisions SET review_due_ms=?,valid_until_ms=? WHERE revision_id=?",
               (now+review_days*86400000,now+valid_days*86400000,rid))
