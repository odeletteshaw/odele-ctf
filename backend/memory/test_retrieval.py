import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .context import Budget
from .contracts import ConflictError, Proposal, Query, Start, Write
from .database import now_ms
from .longterm import LongTerm
from .retrieval import Access, Retrieval
from .runtime import RunService
from .transaction import Store
from .working import Step


def req():
    return Write(uuid4().hex, now_ms()+5000, uuid4().hex)


class RecallTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "memory.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.store = Store(self.path)
        self.memory = LongTerm(self.store, "p")
        self.run = RunService(self.store, "p").start(req(), Start("p",1,"v"), (Step("a","1"),), goal_ref="g")
        for attempt in ("a","b"):
            self.sql("INSERT INTO node_attempts VALUES(?,?,'wave',?,'report','[]','running')",
                     attempt, self.run, attempt)
        self.query = Query("summarize", "check", ("template-ref",), ("revision", "修订号"))
        self.access = Access("p", "a", self.query, Budget(4096,500,1000,100), facts=("field",),
                             lessons=("one","two","three","four","five"), conditions=(("template",2),))

    def sql(self, statement, *params):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(statement, params)
            db.commit()

    def candidate(self, key, body, conditions, kind, manager):
        p = Proposal(kind, key, body, conditions, ())
        src = manager.attest(req(), p, uuid4().hex, uuid4().hex)
        return manager.submit(req(), replace(p, source_refs=(src,)))

    def publish(self, key, body, conditions="{}", *, kind="lesson", deps=(), manager=None):
        m = manager or self.memory
        cid = self.candidate(key, body, conditions, kind, m)
        item = m.review(req(), cid, 0, "approve", dependencies=deps)
        return item, m.get(req(), item).head.revision_id

    def view(self, **updates):
        return Retrieval(self.store, req(), replace(self.access, **updates))

    def render(self, view):
        result = view.recall(req(), view.access.query)
        return view.assemble(req(), result, view.access.budget.available)

    def test_v4_citations_and_revocation(self):
        from .context import parse_card
        item,rid = self.publish("one","核对修订号和 revision",'{"template":2}')
        view = self.view(strategy="p1-text-v4")
        ctx = self.render(view)
        card = parse_card(ctx.rendered.splitlines()[1])
        self.assertEqual(card["if"],{"template":2})
        self.assertEqual(ctx.citations[0].ref,card["ref"])
        self.assertEqual(ctx.citations[0].revision_id,rid)
        self.assertTrue(ctx.citations[0].source_refs)
        self.assertEqual(view.validate_context(req(),ctx),"send")
        self.assertNotEqual(view.validate_context(req(),replace(ctx,rendered=ctx.rendered+"x")),"send")
        self.memory.revoke(req(),item,1)
        self.assertNotEqual(view.validate_context(req(),ctx),"send")

    def test_keyword_ground_truth(self):
        _, first = self.publish("one", "核对修订号及 REVISION", '{"template":2}')
        _, second = self.publish("two", "记录修订号")
        self.publish("three", "revision_id revision2 prerevision")
        self.publish("four", "revision", '{"volume":"single"}')
        self.publish("five", "revision", '{"template":"2"}')
        self.publish("not-allowed", "revision")
        self.publish("one", "foreign revision", manager=LongTerm(self.store,"other"))
        view = self.view()
        recalled = view.recall(req(), self.query)
        self.assertEqual([x.revision_id for x in recalled.entries], [first,second])
        c = self.render(view)
        self.assertEqual(c.revision_ids, (first,second))
        self.assertNotIn("foreign", c.rendered)
        self.assertEqual(view.validate_context(req(), c), "send")
        q = replace(self.query, keywords=("unrelated",))
        self.assertEqual(self.view(query=q).recall(req(), q).status, "empty")

    def test_per_turn_keywords_on_same_view(self):
        # R3-2: purpose/stage/condition_refs are fixed identity; keywords may vary per
        # request to re-rank the authorized set, on the same bound view.
        _, one = self.publish("one", "核对修订号")
        _, two = self.publish("two", "quarterly ledger covers totals")
        view = self.view()
        q = replace(self.query, keywords=("ledger",))
        rec = view.recall(req(), q)
        self.assertEqual(rec.keywords, ("ledger",))
        self.assertEqual([x.revision_id for x in rec.entries], [two])
        ctx = view.assemble(req(), rec, view.access.budget.available)
        self.assertIn("ledger", ctx.rendered)
        self.assertNotIn(one, ctx.revision_ids)
        self.assertEqual(ctx.keywords, ("ledger",))
        self.assertEqual(view.validate_context(req(), ctx), "send")
        # Identity changes are still rejected on the same view.
        with self.assertRaises(PermissionError):
            view.recall(req(), replace(self.query, purpose="other"))
        with self.assertRaises(PermissionError):
            view.recall(req(), replace(self.query, condition_refs=("fake",)))

    def test_exact_fact_preference_and_override(self):
        self.publish("field", "v2-field", '{"template":2}', kind="fact")
        self.publish("field", "v3-field", '{"template":3}', kind="fact")
        self.publish("field-extra", "other", kind="fact")
        self.store.write("global", req(), "setup", {}, lambda r: r.items.create(
            "preference","format","","global-format",{}), create_scope="global")
        args = dict(global_scope="global", preferences=("format",))
        self.assertIn("global-format", self.render(self.view(**args)).rendered)
        self.memory.save_preference(req(),"format","project-format",0)
        c = self.render(self.view(**args))
        self.assertIn("project-format", c.rendered)
        self.assertIn("v2-field", c.rendered)
        for term in ("v3-field","global-format","other"):
            self.assertNotIn(term, c.rendered)
        self.assertNotIn("project-format", self.render(self.view(**args,overrides=("format",))).rendered)

    def test_required_fails_closed(self):
        for budget in (Budget(15,10,10,1), self.access.budget):
            view = self.view(required=("field",), budget=budget)
            c = self.render(view)
            self.assertFalse(c.rendered)
            self.assertIn("field", c.missing_required)
            self.assertEqual(view.validate_context(req(), c), "pause")
        self.publish("field","large"*200,kind="fact")
        c = self.render(self.view(required=("field",),budget=Budget(50,0,0,0)))
        self.assertEqual(c.missing_required, ("field",))

    def test_attempt_isolation_and_tampering(self):
        self.publish("one","revision")
        a,b = self.view(),self.view(attempt="b", lessons=())
        recall = a.recall(req(), self.query)
        c = self.render(a)
        self.assertFalse(self.render(b).rendered)
        with self.assertRaises(PermissionError):
            b.assemble(req(),recall,500)
        with self.assertRaises(PermissionError):
            self.view(project="other")
        with self.assertRaises(PermissionError):
            a.recall(req(),replace(self.query, condition_refs=("fake",)))
        forged = replace(recall, entries=(replace(recall.entries[0],body="fake"),))
        self.assertNotIn("fake",a.assemble(req(),forged,600).rendered)
        self.assertEqual(b.validate_context(req(),c),"pause")
        for fake in (replace(c,rendered="fake"),replace(c,revision_ids=()),replace(c,token_cost=0)):
            self.assertEqual(a.validate_context(req(),fake),"rebuild")
        self.sql("UPDATE node_attempts SET status='cancelled' WHERE attempt_id='a'")
        self.assertEqual(a.validate_context(req(),c),"pause")

    def test_revoke_in_flight_and_restart(self):
        item,_ = self.publish("one","revision stale")
        view = self.view()
        recall = view.recall(req(), self.query)
        old = self.render(view)
        self.memory.revoke(req(),item,1)
        with self.assertRaises(ConflictError):
            view.assemble(req(),recall,500)
        self.assertEqual(view.validate_context(req(),old),"rebuild")
        self.store = Store(self.path)
        self.assertEqual(self.render(self.view()).rendered,"")
        job = self.memory.delete(req(),item,2)
        self.assertEqual(self.render(self.view()).rendered,"")
        self.memory.cleanup(req(),job)
        self.assertEqual(self.render(self.view()).rendered,"")

    def test_correction_and_snapshot(self):
        item,_ = self.publish("one","revision OLD")
        v = self.view()
        old = self.render(v)
        self.publish("two","revision OTHER")
        self.assertEqual(self.render(v),old)
        cid = self.candidate("one","revision NEW","{}","lesson",self.memory)
        self.memory.review(req(),cid,0,"correct",target=item,version=2,joint=self.memory.dispute(req(),cid)["snapshot"])
        self.assertEqual(v.validate_context(req(),old),"rebuild")
        c = self.render(self.view())
        self.assertIn("NEW",c.rendered)
        self.assertNotIn("OLD",c.rendered)

    def test_time_and_sources_rechecked_without_epoch_change(self):
        for key,field in (("one","valid_until_ms"),("two","review_due_ms")):
            _,rid = self.publish(key,"revision")
            v = self.view()
            old = self.render(v)
            self.assertIn(rid,old.revision_ids)
            self.sql(f"UPDATE memory_revisions SET valid_from_ms=0,{field}=1 WHERE revision_id=?",rid)
            self.assertEqual(v.validate_context(req(),old),"rebuild")
            self.assertFalse(self.render(v).rendered)
        _,rid = self.publish("three","revision")
        v = self.view()
        old = self.render(v)
        self.sql("UPDATE memory_sources SET verification='rejected' WHERE revision_id=?",rid)
        self.assertEqual(v.validate_context(req(),old),"rebuild")
        self.assertFalse(self.render(v).rendered)

    def test_dependencies_atomic_and_shared(self):
        _,fact = self.publish("prereq","source",kind="fact")
        _,one = self.publish("one","revision rule 1",deps=((fact,"requires"),))
        _,two = self.publish("two","revision rule 2",deps=((fact,"requires"),))
        self.assertFalse(self.render(self.view()).rendered)
        access = replace(self.access,prerequisites=("prereq",))
        v = Retrieval(self.store,req(),access,lambda s: (len(s)+1)//2)
        c = self.render(v)
        self.assertEqual(set(c.revision_ids),{one,two,fact})
        self.assertEqual(c.dependency_ids,(fact,))
        self.assertEqual(c.rendered.count(fact),1)
        self.assertEqual(c.token_cost,(len(c.rendered)+1)//2)
        self.assertFalse(v.assemble(req(),v.recall(req(),self.query),100).rendered)
        self.sql("UPDATE memory_revisions SET review_due_ms=0 WHERE revision_id=?",fact)
        self.assertEqual(v.validate_context(req(),c),"rebuild")
        self.assertFalse(self.render(v).rendered)

    def test_budget_skip_oversized_and_exact_boundary(self):
        self.publish("one","revision 修订号"+"x"*1000,'{"template":2}')
        _,small = self.publish("two","revision")
        v = self.view()
        recall = v.recall(req(),self.query)
        c = self.render(v)
        self.assertEqual(c.revision_ids,(small,))
        self.assertEqual(c.token_cost,len(c.rendered.encode()))
        self.assertEqual(v.assemble(req(),recall,c.token_cost).revision_ids,(small,))
        self.assertEqual(v.assemble(req(),recall,c.token_cost-1).rendered,"")
        with self.assertRaises(ValueError):
            v.assemble(req(),recall,9999)
        self.assertFalse(self.render(self.view(budget=Budget(4000,100,200,50,0))).rendered)

    def test_three_lessons_max_and_zero_context(self):
        for key in self.access.lessons:
            self.publish(key,"revision "+key)
        v = Retrieval(self.store,req(),self.access,lambda s: len(s)//3)
        self.assertEqual(len(self.render(v).revision_ids),3)
        self.assertFalse(self.render(self.view(budget=Budget(100,20,60,20))).rendered)
        self.assertEqual(v.recall(Write("x",0,"x"),self.query).status,"unavailable")

    def test_new_stage_and_checkpoint_expire_old_plan(self):
        self.publish("one", "revision", '{"stage":"check","purpose":"summarize"}')
        v = self.view()
        old = self.render(v)
        self.assertIn("revision",old.rendered)
        RunService(self.store,"p").advance(req(),self.run,1,"a","begin")
        self.assertEqual(v.validate_context(req(),old),"rebuild")
        q = replace(self.query,stage="translate")
        fresh = self.view(query=q)
        self.assertFalse(self.render(fresh).rendered)
        self.assertEqual(fresh.validate_context(req(),old),"pause")

    def test_evidence_withdrawal_and_conflict(self):
        item, _ = self.publish("one","revision approved")
        v = self.view()
        old = self.render(v)
        source = self.memory.get(req(),item).head.source_refs[0]
        self.memory.withdraw_source(req(),source)
        self.assertEqual(v.validate_context(req(),old),"rebuild")
        self.assertFalse(self.render(self.view()).rendered)
        self.publish("two","revision a")
        cid = self.candidate("two", "revision b", '{"template":2}', "lesson", self.memory)
        self.memory.review(req(),cid,0,"approve")
        self.assertFalse(self.render(self.view()).rendered)

    def test_unconfirmed_and_duplicate_claims(self):
        self.candidate("one","revision hidden","{}","lesson",self.memory)
        self.assertFalse(self.render(self.view()).rendered)
        cid = self.candidate("one","revision approved","{}","lesson",self.memory)
        with self.assertRaises(ConflictError):
            self.memory.review(req(),cid,0,"approve")
        self.memory.review(req(),cid,0,"approve",joint=self.memory.dispute(req(),cid)["snapshot"])
        self.publish("two","revision approved")
        self.assertEqual(self.render(self.view()).rendered.count("revision approved"),1)

    def test_non_keyword_purpose_and_explicit_rebinding(self):
        self.publish("one","按版本核对",'{"volume":"single"}')
        q = replace(self.query, purpose="one",keywords=())
        first = self.view(query=q)
        self.assertFalse(self.render(first).rendered)
        second = self.view(query=q,conditions=(("volume","single"),))
        self.assertIn("按版本核对",self.render(second).rendered)

    def test_revoke_during_tokenization(self):
        item,_ = self.publish("one","revision")
        def counter(text):
            if not seen:
                seen.append(True)
                self.memory.revoke(req(),item,1)
            return len(text)
        seen = []
        view = Retrieval(self.store,req(),self.access,counter)
        recall = view.recall(req(),self.query)
        with self.assertRaises(ConflictError):
            view.assemble(req(),recall,600)
        self.assertFalse(self.render(self.view()).rendered)

    def test_v2_abstains_for_weak_overlapping_and_ambiguous_terms(self):
        self.publish("one","quarterly ledger covers")
        self.publish("two","复核入库明细")
        for keywords in (("ledger",),("quarterly","ledger","totals"),("入库明细","明细"),
                         ("ledger","LEDGER","ledger"),(),("x",)):
            q = replace(self.query,keywords=keywords)
            v = self.view(strategy="p1-text-v2",query=q)
            self.assertEqual(v.recall(req(),q).status,"empty")
            self.assertEqual(self.render(v).token_cost,0)
        self.memory.save_preference(req(),"fmt","brief",0)
        view = self.view(strategy="p1-text-v2",preferences=("fmt",),
                         query=replace(self.query,keywords=("ledger",)))
        self.assertIn("brief",self.render(view).rendered)
        self.assertNotIn("ledger",self.render(view).rendered)

    def test_v2_explicit_purpose_and_scope_still_checked(self):
        item,rid = self.publish("one","no common text",'{"purpose":"summarize","template":2}')
        self.publish("two","revision 修订号",'{"template":3}')
        self.publish("three","revision 修订号",manager=LongTerm(self.store,"other"))
        v = self.view(strategy="p1-text-v2")
        ctx = self.render(v)
        self.assertEqual(ctx.revision_ids,(rid,))
        self.memory.revoke(req(),item,1)
        self.assertEqual(v.validate_context(req(),ctx),"rebuild")
        self.assertFalse(self.render(self.view(strategy="p1-text-v2")).rendered)
        with self.assertRaises(ValueError):
            self.view(strategy="unknown")

    def test_v2_prefers_two_complete_lessons_over_one_large(self):
        _,large = self.publish("one","revision 修订号 "+"x"*200,'{"template":2}')
        _,b = self.publish("two","revision 修订号 beta")
        _,c = self.publish("three","revision 修订号 gamma")
        self.assertEqual(self.render(self.view()).revision_ids,(large,))
        view = self.view(strategy="p1-text-v2")
        ctx = self.render(view)
        self.assertEqual(set(ctx.revision_ids),{b,c})
        self.assertLessEqual(ctx.token_cost,600)
        self.assertEqual(view.validate_context(req(),ctx),"send")
        tiny = view.assemble(req(),view.recall(req(),self.query),1)
        self.assertFalse(tiny.rendered)
        self.assertEqual(tiny.token_cost,0)

    def test_v2_dependency_closure_required_and_hard_cap(self):
        _,fact = self.publish("field","baseline",kind="fact")
        _,dep = self.publish("reference","origin",kind="fact")
        _,lesson = self.publish("one","revision 修订号",deps=((dep,"requires"),))
        v = self.view(strategy="p1-text-v2",required=("field",),prerequisites=("reference",))
        ctx = self.render(v)
        self.assertEqual(set(ctx.revision_ids),{fact,dep,lesson})
        smaller = v.assemble(req(),v.recall(req(),self.query),ctx.token_cost-1)
        self.assertEqual(smaller.revision_ids,(fact,))
        empty = v.assemble(req(),v.recall(req(),self.query),0)
        self.assertEqual(empty.missing_required,("field",))
        self.assertEqual(v.validate_context(req(),empty),"pause")

    def test_compact_exact_fit_and_citation_integrity(self):
        import json
        body = 'revision 修订号 "B"\n保留全文'
        item,rid = self.publish("one",body,'{"template":2}')
        v = self.view(strategy="p1-text-v3")
        ctx = self.render(v)
        prev = self.render(self.view(strategy="p1-text-v2"))
        self.assertLess(ctx.token_cost,prev.token_cost)
        self.assertNotIn(rid,ctx.rendered)
        ref, = ctx.citations
        self.assertEqual(ref.revision_id,rid)
        self.assertEqual(ref.source_refs,self.memory.get(req(),item).head.source_refs)
        self.assertEqual(json.loads(ctx.rendered.splitlines()[1]),
                         dict(lesson="one",claim=body,ref=ref.ref,**{"if":{"template":2}}))
        for edited in ((),(replace(ref,source_refs=()),),(replace(ref,revision_id="other"),)):
            self.assertEqual(v.validate_context(req(),replace(ctx,citations=edited)),"rebuild")
        recall = v.recall(req(),v.access.query)
        self.assertEqual(v.assemble(req(),recall,ctx.token_cost).citations,(ref,))
        self.assertFalse(v.assemble(req(),recall,ctx.token_cost-1).rendered)
        self.assertFalse(self.render(self.view(strategy="p1-text-v3",
            budget=replace(self.access.budget,allowance=1))).citations)

    def test_compact_budget_coverage_and_required_fact(self):
        _,fact = self.publish("field","conserved",kind="fact")
        _,r1 = self.publish("one","revision 修订号 left",deps=((fact,"requires"),))
        _,r2 = self.publish("two","revision 修订号 right",deps=((fact,"requires"),))
        for strategy,n in (("p1-text-v2",1),("p1-text-v3",2)):
            v = self.view(strategy=strategy,required=("field",),budget=replace(self.access.budget,allowance=300))
            ctx = self.render(v)
            self.assertEqual(ctx.dependency_ids,(fact,))
            self.assertEqual(len({r1,r2}.intersection(ctx.revision_ids)),n)
            self.assertEqual(ctx.rendered.count("conserved"),1)
            self.assertEqual(v.validate_context(req(),ctx),"send")

    def test_shared_dispatch_is_per_request_and_permitted_set(self):
        from .dispatch import shared_block
        item,_ = self.publish("one","revision 修订号")
        a,b = [self.view(strategy="p1-text-v3",attempt=x) for x in ("a","b")]
        ca,cb = self.render(a),self.render(b)
        nodes = ((a,ca),(b,cb))
        block = shared_block(req(),nodes,available_tokens=ca.token_cost)
        self.assertEqual(block.rendered,ca.rendered)
        self.assertEqual(len(block.bindings),2)
        self.assertEqual(self.render(b).token_cost,block.token_cost)
        with self.assertRaises(ConflictError):
            shared_block(req(),nodes,available_tokens=ca.token_cost-1)
        with self.assertRaises(PermissionError):
            shared_block(req(),((a,ca),(a,ca)),available_tokens=600)
        different = self.view(strategy="p1-text-v3",attempt="b",lessons=("one",))
        with self.assertRaises(PermissionError):
            shared_block(req(),((a,ca),(different,self.render(different))),available_tokens=600)
        self.sql("UPDATE node_attempts SET role='other' WHERE attempt_id='b'")
        with self.assertRaises(PermissionError):
            shared_block(req(),nodes,available_tokens=600)
        self.memory.revoke(req(),item,1)
        with self.assertRaises(ConflictError):
            shared_block(req(),nodes,available_tokens=600)
