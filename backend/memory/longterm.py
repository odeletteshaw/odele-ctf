"""Host-only project memory. Verification is an explicit reviewer attestation."""
from dataclasses import asdict, dataclass, replace
import hashlib
import json

from . import disputes
from .audit import verify_legacy_row
from .lineage import roots
from .formation import allowed, products_valid, set_window, verify_origin
from .database import now_ms
from .contracts import ConflictError, Proposal, Request, State, Write
from .repositories.base import encode
from .transaction import Store


def _digest(value) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _conditions(text):
    value = json.loads(text)
    if not isinstance(value, dict) or not all(
        k.strip() and type(v) in (str, bool, int) for k, v in value.items()
    ):
        raise ValueError("expected flat equality conditions")
    return value


def _claim(p: Proposal) -> str:
    if p.kind not in ("fact", "lesson") or not p.logical_key.strip() or not p.claim.strip():
        raise ValueError("missing or invalid claim")
    conditions = _conditions(p.conditions_json)
    # A lesson's technical description may name sensitive fields (密码字段、凭据校验);
    # relax the bare-word filter there but keep blocking secret *values* (key=value, tokens).
    allowed(p.logical_key, p.claim, *conditions, *conditions.values(), relaxed=(p.kind == "lesson"))
    return _digest([p.kind, p.logical_key, p.claim, conditions])


def _head(r, item, expected=None):
    row = r.items.db.execute("""SELECT i.*,o.state,v.body,v.conditions_json FROM memory_items i
        JOIN memory_revisions v ON v.revision_id=i.head_revision_id
        JOIN memory_objects o ON o.object_id=v.revision_id
        WHERE i.scope_id=? AND i.item_id=?""", (r.items.scope, item)).fetchone()
    if not row:
        raise KeyError("unknown item")
    if expected is not None and row["lock_version"] != expected:
        raise ConflictError("stale item")
    return row


def _source(r, oid, claim, stance):
    row = r.evidence.require_object(oid)
    if row["state"] != "active" or row["object_kind"] != "declaration":
        raise ConflictError("inactive or invalid evidence")
    meta = json.loads(row["source_ref"] or "{}")
    if meta.get("claim") != claim or meta.get("stance") != stance or not meta.get("group"):
        raise ConflictError("attestation does not cover this claim")
    if "origin" in meta:
        verify_origin(r.items.db,r.items.scope,meta)
    return meta["group"]


def _valid_support(r, head):
    db = r.items.db
    try:
        providers = [row[0] for row in db.execute("SELECT provider_id FROM context_dependencies WHERE consumer_id=?",
                                                   (head["head_revision_id"],))]
        roots(db,providers)
    except ConflictError:
        return False
    sources = db.execute("""SELECT s.*,o.source_ref FROM memory_sources s
        JOIN memory_objects o ON s.source_object_id=o.object_id WHERE s.revision_id=?
        AND s.verification='verified' AND o.state='active' AND o.scope_id=?""",
        (head["head_revision_id"],r.items.scope)).fetchall()
    return (bool(sources) and all(e["stance"]=="support" for e in sources)
            and products_valid(db,r.items.scope,sources,head["kind"],head["logical_key"],
                               head["body"],_conditions(head["conditions_json"])))


def _overlaps(a, b):
    return all(encode(a[k]) == encode(b[k]) for k in a.keys() & b.keys())


def _resolve(db, rid, ref):
    db.execute("""UPDATE memory_conflicts SET state='resolved',resolution_ref=?
        WHERE state='open' AND (left_id=? OR right_id=?)""", (ref, rid, rid))


@dataclass(frozen=True)
class LongTerm:
    store: Store
    project: str

    def attest(self, req: Write, proposal: Proposal, input_group: str, source_ref: str,
               stance: str = "support") -> str:
        """Trusted reviewer has checked this exact scoped statement against a source."""
        if stance not in ("support", "refute") or not input_group.strip() or not source_ref.strip():
            raise ValueError("missing evidence metadata")
        allowed(input_group,source_ref)
        meta = dict(claim=_claim(proposal), group=_digest(input_group), source=_digest(source_ref),
                    stance=stance)
        return self.store.write(self.project, req, "attest", meta,
                                lambda r: self._record(r, meta), create_scope="project").result_ref

    def _record(self, r, meta):
        db = r.items.db
        for row in db.execute("""SELECT object_id,source_ref,state FROM memory_objects
                WHERE scope_id=? AND object_kind='declaration' AND source_ref IS NOT NULL""",
                (self.project,)):
            if not row["source_ref"].startswith("{"):
                continue
            prior = json.loads(row["source_ref"])
            if prior.get("source") == meta["source"]:
                if prior["group"] != meta["group"] or row["state"] != "active":
                    raise ConflictError("source unavailable or reassigned")
                if prior == meta:
                    return row["object_id"]
        return r.evidence.create_object("declaration", encode(meta))

    def propose_verified(self, req: Write, proposal: Proposal, group: str, source: str,
                         legacy_id: int | None = None) -> str:
        """Owner attestation and optional legacy reservation commit with the draft."""
        if not group.strip() or not source.strip() or proposal.source_refs or proposal.counter_refs:
            raise ValueError("expected unbound draft and evidence metadata")
        allowed(group,source)
        meta = dict(claim=_claim(proposal), group=_digest(group), source=_digest(source), stance="support")
        def propose(r):
            ref = self._record(r, meta)
            bound = replace(proposal, source_refs=(ref,))
            cid, created = r.candidates.submit_once(bound)
            if r.candidates.get(cid).status != "pending":
                raise ConflictError("already reviewed")
            if created:
                disputes.protect(r,bound)
            else:
                reserved = r.items.db.execute("""SELECT legacy_id FROM legacy_map
                    WHERE target_ref=? AND status='quarantined'""", (cid,)).fetchone()
                if (reserved[0] if reserved else None) != legacy_id:
                    raise ConflictError("cannot change a pending mapping")
            if legacy_id is not None:
                self._reserve(r.items.db, cid, bound, legacy_id)
            return cid
        return self.store.write(self.project, req, "owner_draft", dict(meta=meta, legacy_id=legacy_id),
                                propose, create_scope="project").result_ref

    @staticmethod
    def _reserve(db, cid, proposal, legacy_id):
        if proposal.kind != "lesson":
            raise ValueError("expected lesson")
        verify_legacy_row(db, "lessons", legacy_id)
        rows = db.execute("""SELECT source_id,status,target_ref FROM legacy_map
            WHERE source_table='lessons' AND legacy_id=?""", (legacy_id,)).fetchall()
        if (len(rows) != 1 or rows[0]["status"] != "quarantined"
                or rows[0]["source_id"] != db.execute("SELECT source_id FROM schema_migrations").fetchone()[0]
                or rows[0]["target_ref"] not in (None, cid)
                or not db.execute("SELECT 1 FROM lessons WHERE id=?", (legacy_id,)).fetchone()):
            raise ConflictError("invalid legacy mapping")
        db.execute("""UPDATE legacy_map SET target_ref=?
            WHERE source_table='lessons' AND legacy_id=?""", (cid, legacy_id))

    def submit(self, req: Write, proposal: Proposal) -> str:
        _claim(proposal)
        def propose(r):
            for oid in proposal.source_refs + proposal.counter_refs:
                if r.evidence.require_object(oid)["state"] != "active":
                    raise ConflictError("inactive source")
            cid,created = r.candidates.submit_once(proposal)
            if created:
                disputes.protect(r,proposal)
            return cid
        return self.store.write(self.project, req, "submit", asdict(proposal), propose,
                                create_scope="project").result_ref

    def pending(self, req: Request):
        with self.store.read(self.project, req) as r:
            hidden = set(row[0] for row in r.items.db.execute("""SELECT i.logical_key FROM memory_items i
                JOIN memory_objects o ON o.object_id=i.head_revision_id WHERE i.scope_id=?
                AND o.state='deleting'""", (self.project,)))
            rows = r.items.db.execute("""SELECT candidate_id FROM memory_candidates
                WHERE scope_id=? AND status='pending' ORDER BY candidate_id""", (self.project,))
            drafts = (r.candidates.get(row[0]) for row in rows)
            return tuple(c for c in drafts if c.proposal.logical_key not in hidden)

    def dispute(self,req: Request,cid: str):
        with self.store.read(self.project,req) as r:
            c = r.candidates.get(cid)
            if c.status!="pending":
                raise ConflictError("closed review")
            return disputes.inspect_group(r,disputes.groups(r)[disputes.variant(c.proposal)])

    def get(self, req: Request, item: str):
        with self.store.read(self.project, req) as r:
            result = r.items.get(item)
            if result.head:
                now = now_ms()
                if r.items.db.execute("""SELECT 1 FROM memory_revisions WHERE revision_id=?
                    AND (valid_from_ms>? OR valid_until_ms<=? OR review_due_ms<=?)""",
                    (result.head.revision_id,now,now,now)).fetchone():
                    return replace(result,head=None)
                if result.head.kind in ("fact","lesson") and not _valid_support(r,_head(r,item)):
                    return replace(result,head=None)
            return result

    def supplement(self,req: Write,cid: str,expected: int,group: str,source: str,*,stance="support") -> str:
        """Bind an additional owner declaration to a pending, unchanged claim."""
        if stance not in ("support","refute") or not group.strip() or not source.strip():
            raise ValueError("missing evidence metadata")
        allowed(group,source)
        payload = dict(candidate=cid,expected=expected,group=_digest(group),source=_digest(source))
        if stance=="refute":
            payload["stance"] = stance
        def add(r):
            c = r.candidates.get(cid)
            if c.status!="pending" or c.lock_version!=expected:
                raise ConflictError("stale candidate")
            p = c.proposal
            meta = dict(claim=_claim(p),group=payload["group"],source=payload["source"],stance=stance)
            ref = self._record(r,meta)
            if ref in p.source_refs+p.counter_refs:
                return ref
            refs = dict(source_refs=list(p.source_refs),counter_refs=list(p.counter_refs))
            field = "source_refs" if stance=="support" else "counter_refs"
            refs[field] = sorted((*refs[field],ref))
            r.items.db.execute("""UPDATE memory_candidates SET source_refs_json=?,lock_version=lock_version+1
                WHERE scope_id=? AND candidate_id=?""",(encode(refs),self.project,cid))
            disputes.protect(r,r.candidates.get(cid).proposal)
            return ref
        return self.store.write(self.project,req,"supplement",payload,add).result_ref

    def renew(self,req: Write,item: str,expected: int,review_days: int,valid_days: int) -> str:
        def renew_head(r):
            head = _head(r,item,expected)
            if head["state"]!="active" or head["kind"]=="preference":
                raise ConflictError("not renewable")
            rid = head["head_revision_id"]
            claim = _claim(Proposal(head["kind"],head["logical_key"],head["body"],head["conditions_json"],()))
            if not _valid_support(r,head):
                raise ConflictError("unsupported claim")
            db = r.items.db
            for source, in db.execute("""SELECT s.source_object_id FROM memory_sources s
                    JOIN memory_objects o ON s.source_object_id=o.object_id WHERE s.revision_id=?
                    AND s.stance='support' AND s.verification='verified' AND o.state='active'""",(rid,)):
                _source(r,source,claim,"support")
            set_window(db,rid,review_days,valid_days)
            db.execute("""UPDATE memory_sources SET verified_ms=? WHERE revision_id=?
                AND verification='verified' AND source_object_id IN
                (SELECT object_id FROM memory_objects WHERE state='active')""",(now_ms(),rid))
            db.execute("UPDATE memory_items SET lock_version=lock_version+1 WHERE item_id=?",(item,))
            db.execute("UPDATE memory_scopes SET context_epoch=context_epoch+1 WHERE scope_id=?",(self.project,))
            return rid
        return self.store.write(self.project,req,"renew",dict(item=item,expected=expected,
            review_days=review_days,valid_days=valid_days),renew_head).result_ref

    def review(self, req: Write, cid: str, expected: int, decision: str, *,
               target: str | None = None, version: int | None = None,
               dependencies: tuple[tuple[str, str], ...] = (),
               review_days: int = 30, valid_days: int = 90, joint: str | None = None) -> str:
        """approve creates or merges exact evidence; correct explicitly replaces a head."""
        if decision not in ("approve", "correct", "reject"):
            raise ValueError("unknown review decision")
        def publish(r):
            db = r.items.db
            c = r.candidates.get(cid)
            disputes.adjudicate(r,c,expected,decision,joint)
            if decision == "reject":
                return cid
            for (key,) in db.execute("""SELECT legacy_id FROM legacy_map WHERE target_ref=?
                    AND source_table='lessons' AND status='quarantined'""", (cid,)):
                self._reserve(db, cid, c.proposal, key)
            p = c.proposal
            claim = _claim(p)
            if not p.source_refs or p.counter_refs:
                raise ConflictError("missing support or unresolved counterevidence")
            groups = {oid: _source(r, oid, claim, "support") for oid in p.source_refs}
            conditions = _conditions(p.conditions_json)
            peers = db.execute("""SELECT i.item_id,i.head_revision_id,v.body,v.conditions_json,o.state
                FROM memory_items i JOIN memory_revisions v ON i.head_revision_id=v.revision_id
                JOIN memory_objects o ON o.object_id=v.revision_id
                WHERE i.scope_id=? AND i.kind=? AND i.logical_key=?""",
                (self.project, p.kind, p.logical_key)).fetchall()
            match = next((x for x in peers if x["conditions_json"] == encode(conditions)), None)
            if match is None:
                if target is not None or version is not None or decision != "approve":
                    raise ConflictError("no matching target")
                item = r.items.create(p.kind, p.logical_key, _digest(conditions), p.claim, conditions)
                rid = _head(r, item)["head_revision_id"]
            else:
                item = match["item_id"]
                if target != item or version is None:
                    raise ConflictError("explicit target and lock version required")
                current = _head(r, item, version)
                old = current["head_revision_id"]
                if decision == "correct":
                    if current["body"] == p.claim:
                        raise ConflictError("unchanged correction")
                    rid = r.items.replace_reviewed(item, version, p.claim, conditions)
                    _resolve(db, old, rid)
                else:
                    if current["state"] != "active" or current["body"] != p.claim or dependencies:
                        raise ConflictError("not an exact evidence merge")
                    rid = old
                    db.execute("UPDATE memory_items SET lock_version=lock_version+1 WHERE item_id=?", (item,))
            if match is None or decision=="correct":
                set_window(db,rid,review_days,valid_days)
            for oid, group in groups.items():
                meta = json.loads(r.evidence.require_object(oid)["source_ref"])
                if "origin" in meta:
                    db.executemany("INSERT OR IGNORE INTO context_dependencies VALUES(?,?,'requires')",
                                   [(consumer,origin) for consumer in (oid,rid)
                                    for origin in (meta["origin"],*meta.get("co_origins",()))])
                r.evidence.attach(rid,oid,group,"support","host" if "origin" in meta else "owner")
            for provider, kind in dependencies:
                r.dependencies.link(rid, provider, kind)
            r.candidates.decide(cid, expected, "approved", "owner", ("joint_" if joint else "")+decision)
            db.execute("""UPDATE consolidation_decisions SET target_id=?,expected_version=?
                WHERE operation_id=? AND candidate_id=?""", (rid, version, req.operation_id,cid))
            db.execute("""UPDATE legacy_map SET target_ref=?,status='mapped'
                WHERE status='quarantined' AND source_table='lessons' AND target_ref=?""", (item,cid))
            # A logical key represents one value per condition set. Partial overlap
            # with a different value is a potential conflict, never a silent winner.
            for peer in peers:
                if (peer["item_id"] == item or peer["state"] not in ("active", "suspended")
                        or peer["body"] == p.claim):
                    continue
                other = json.loads(peer["conditions_json"])
                if not _overlaps(conditions, other):
                    continue
                left, right = sorted((rid, peer["head_revision_id"]))
                db.execute("""INSERT INTO memory_conflicts VALUES(?,?,?,'open',NULL)
                    ON CONFLICT(left_id,right_id) DO NOTHING""", (left, right, encode(other | conditions)))
                for affected in (item, peer["item_id"]):
                    head = _head(r, affected)
                    if head["state"] == "active":
                        r.items.block(affected, head["lock_version"], State.SUSPENDED, "overlap")
            return item
        payload = dict(candidate=cid, expected=expected, decision=decision, target=target,
                       version=version, dependencies=dependencies,review_days=review_days,valid_days=valid_days)
        if joint is not None:
            payload["joint"] = joint
        return self.store.write(self.project, req, "review", payload, publish).result_ref

    def save_preference(self, req: Write, key: str, value: str, expected: int) -> str:
        allowed(key,value)
        if not key.strip() or not value.strip():
            raise ValueError("blank preference")
        def save(r):
            row = r.items.db.execute("""SELECT item_id FROM memory_items WHERE scope_id=?
                AND kind='preference' AND logical_key=? AND variant_key=''""", (self.project, key)).fetchone()
            if row:
                r.items.revise(row[0], expected, value, {})
                return row[0]
            if expected:
                raise ConflictError("missing preference")
            return r.items.create("preference", key, "", value, {})
        return self.store.write(self.project, req, "preference", dict(key=key,value=value,expected=expected),
                                save, create_scope="project").result_ref

    def bind_run_copy(self, req: Write, run_id: str, event_object: str, revision: str) -> None:
        """Trusted host registers an actual copy in a published run observation."""
        def bind(r):
            db = r.items.db
            roots(db,(revision,))
            source = r.items.require_object(revision)
            if source["object_kind"] != "revision" or source["state"] != "active":
                raise ConflictError("invalid provider")
            if not db.execute("""SELECT 1 FROM memory_events e JOIN runs s ON s.run_id=e.run_id
                JOIN memory_objects o ON o.object_id=e.object_id
                WHERE e.object_id=? AND e.run_id=? AND s.project_id=? AND o.state='active'
                AND e.kind='confirm' AND e.publish_seq IS NOT NULL""", (event_object, run_id, self.project)).fetchone():
                raise KeyError("unknown published observation")
            db.execute("""INSERT INTO context_dependencies VALUES(?,?,'derived_from')
                ON CONFLICT DO NOTHING""", (event_object, revision))
        self.store.write(self.project, req, "bind_copy",
                         dict(run=run_id, event=event_object, revision=revision), bind)

    def refute(self, req: Write, item: str, expected: int, source: str) -> str:
        def record(r):
            head = _head(r, item, expected)
            claim = _claim(Proposal(head["kind"], head["logical_key"], head["body"],
                                    head["conditions_json"], ()))
            group = _source(r, source, claim, "refute")
            r.evidence.attach(head["head_revision_id"], source, group, "refute", "owner")
            if head["state"]=="suspended":
                return head["head_revision_id"]
            return r.items.block(item, expected, State.SUSPENDED, "verified_refutation")
        return self.store.write(self.project, req, "refute", dict(item=item, expected=expected,
                                 source=source), record).result_ref

    def withdraw_source(self, req: Write, source: str) -> str:
        def withdraw(r):
            obj = r.evidence.require_object(source)
            if obj["object_kind"] != "declaration" or obj["state"] != "active":
                raise ConflictError("not an active declaration")
            r.items._transition(source, "active", "revoked", "source_withdrawn")
            r.items.db.execute("""DELETE FROM context_dependencies WHERE kind='requires'
                AND provider_id IN (SELECT provider_id FROM context_dependencies WHERE consumer_id=?)
                AND consumer_id IN (SELECT revision_id FROM memory_sources WHERE source_object_id=?)""",
                (source,source))
            r.items.db.execute("DELETE FROM context_dependencies WHERE consumer_id=?",(source,))
            db = r.items.db
            rows = db.execute("""SELECT i.item_id,i.lock_version FROM memory_sources s
                JOIN memory_items i ON i.head_revision_id=s.revision_id
                JOIN memory_objects o ON o.object_id=s.revision_id
                WHERE s.source_object_id=? AND o.state='active'""", (source,)).fetchall()
            for row in rows:
                if _head(r, row[0])["state"] == "active":
                    r.items.block(row[0], row[1], State.SUSPENDED, "source_withdrawn")
            r.items._invalidate_dependents(source)
            return source
        return self.store.write(self.project, req, "withdraw", {"source":source}, withdraw).result_ref

    def revoke(self, req: Write, item: str, expected: int) -> str:
        def block(r):
            rid = r.items.block(item, expected, State.REVOKED, "owner_revoked")
            _resolve(r.items.db, rid, req.operation_id)
            return rid
        return self.store.write(self.project, req, "revoke", dict(item=item, expected=expected), block).result_ref

    def recheck(self, req: Write, item: str, expected: int) -> str:
        """Explicit owner re-review after a conflict or a source withdrawal."""
        def approve(r):
            head = _head(r, item, expected)
            rid = head["head_revision_id"]
            db = r.items.db
            key = (head["kind"],head["logical_key"],head["conditions_json"])
            members = disputes.groups(r).get(key)
            if members and disputes.inspect_group(r,members):
                raise ConflictError("unresolved candidate dispute")
            if head["state"] != "suspended":
                raise ConflictError("not suspended")
            if db.execute("""SELECT 1 FROM memory_conflicts WHERE state='open'
                AND (left_id=? OR right_id=?)""", (rid, rid)).fetchone():
                raise ConflictError("open conflict")
            if db.execute("""SELECT 1 FROM context_dependencies d JOIN memory_objects o
                ON o.object_id=d.provider_id WHERE d.consumer_id=? AND o.state<>'active'""",
                (rid,)).fetchone():
                raise ConflictError("invalid prerequisite")
            if not _valid_support(r,head):
                raise ConflictError("unresolved evidence")
            r.items._transition(rid, "suspended", "active", "owner_rechecked")
            db.execute("UPDATE memory_items SET lock_version=lock_version+1 WHERE item_id=?", (item,))
            return rid
        return self.store.write(self.project, req, "recheck", dict(item=item, expected=expected), approve).result_ref

    def impact(self, req: Request, item: str) -> tuple[str, ...]:
        with self.store.read(self.project, req) as r:
            _head(r, item)
            affected = set()
            for row in r.items.db.execute("SELECT revision_id FROM memory_revisions WHERE item_id=?", (item,)):
                affected.update(r.dependencies.affected(row[0]))
            return tuple(sorted(affected))

    def delete(self, req: Write, item: str, expected: int) -> str:
        def block(r):
            job = r.items.block(item, expected, State.DELETING, "owner_delete")
            for row in r.items.db.execute("SELECT revision_id FROM memory_revisions WHERE item_id=?", (item,)):
                r.items._invalidate_dependents(row[0])
            return job
        return self.store.write(self.project, req, "delete", dict(item=item, expected=expected), block).result_ref

    def pending_deletions(self, req: Request) -> tuple[str, ...]:
        with self.store.read(self.project, req) as r:
            rows = r.items.db.execute("""SELECT j.job_key FROM memory_jobs j
                JOIN memory_items i ON i.item_id=j.source_ref
                WHERE i.scope_id=? AND j.kind='delete' AND j.status='pending' ORDER BY j.job_key""",
                (self.project,))
            return tuple(row[0] for row in rows)

    def job_status(self, req: Request, job: str) -> str:
        with self.store.read(self.project, req) as r:
            return self._job(r, job)["status"]

    def _job(self, r, job):
        row = r.items.db.execute("""SELECT j.* FROM memory_jobs j JOIN memory_items i ON i.item_id=j.source_ref
            WHERE i.scope_id=? AND j.job_key=? AND j.kind='delete'""", (self.project, job)).fetchone()
        if row is None:
            raise KeyError("unknown deletion job")
        return row

    def cleanup(self, req: Write, job: str) -> str:
        """Drain one persisted job atomically. Keep IDs for audits and foreign keys."""
        from .purge import purge
        def clean(r):
            row = self._job(r, job)
            if row["status"] == "done":
                return job
            item = row["source_ref"]
            head = _head(r, item)
            if head["state"] != "deleting" or head["head_revision_id"] != row["source_revision"]:
                raise ConflictError("stale cleanup job")
            purge(r, item)
            r.items.db.execute("UPDATE memory_jobs SET status='done',attempts=attempts+1 WHERE job_key=?", (job,))
            return job
        return self.store.write(self.project, req, "cleanup", dict(job=job), clean).result_ref
