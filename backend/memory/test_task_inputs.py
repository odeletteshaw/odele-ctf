"""Check synthetic final prompts at the real spawned Worker transport boundary."""
from dataclasses import replace
import json
import unittest

from . import test_session_tasks as fixture
from .contracts import ConflictError
from .inputs import capture_user, transform
from .lifecycle import write
from .session_tasks import Job


class Recorder(fixture.Reports):
    def send(self,text):
        # Only synthetic test prompts, under the fixture temporary directory.
        with (self.ledger.parent/"sent").open("a") as out:
            print(json.dumps(text),file=out)
        return super().send(text)


class TaskInputTest(unittest.TestCase):
    setUp = fixture.SessionTasksTest.setUp
    plan = fixture.SessionTasksTest.plan
    ledger = fixture.SessionTasksTest.ledger
    submit = fixture.SessionTasksTest.submit
    restart = fixture.SessionTasksTest.restart

    def prompts(self):
        path = self.root/"sent"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def reader(self,parts,team=False):
        base = self.plan(team)
        job = Job("reader",parts,base.jobs[0].access)
        return replace(base,jobs=(*base.jobs[1:],job),provider=lambda run:Recorder(self.root/run,""))

    def source(self):
        session = self.submit(self.plan())
        session.task_answers["first"] = "edited display"
        part = self.manager.task_output(session,"first")
        self.assertEqual(part.text,"weekly")
        return session,part

    def exercise(self,team):
        original,part = self.source()
        question = capture_user("demo","reader","q1","Summarize")
        inline = transform(lambda text:"Previous summary: "+text,part)
        wrapped = transform(lambda text:json.dumps({"summary":text}),inline)
        paraphrase = transform(lambda _:"每七天交付一次",wrapped)
        live = self.submit(self.reader((question,wrapped),team))
        self.assertIn("Previous summary: weekly",self.prompts()[-1])
        self.assertIn("bluepaper",self.prompts()[-1])
        if team:
            self.assertNotIn("weekly",self.prompts()[-2])
            self.assertNotIn("bluepaper",self.prompts()[-2])
        descendant = self.manager.task_output(live,"reader")
        self.owner.revoke(write(),self.pref,1)
        with self.assertRaises(ConflictError):
            self.manager.task_output(original,"first")
        self.restart()
        before = self.prompts()
        for parts in ((part,), (question,inline), (wrapped,), (paraphrase,), (descendant,),
                      ("Previous summary: weekly",), ("每七天交付一次",), "weekly"):
            with self.subTest(parts=repr(parts)),self.assertRaises(ConflictError):
                self.submit(self.reader(parts,team))
        self.assertEqual(self.prompts(),before)
        for value in ("weekly","Previous summary: weekly","每七天交付一次"):
            explicit = capture_user("demo","reader","entry-"+value,value)
            session = self.submit(self.reader((explicit,),team))
            self.assertEqual(self.prompts()[-1],value)
            self.assertFalse(self.manager._db.execute("""SELECT 1 FROM memory_reads
                WHERE run_id=? AND stage='sent'""",(session.state["session_run"],)).fetchall())
            self.assertNotIn(value,json.dumps(session.state,ensure_ascii=False))

    def test_single(self):
        self.exercise(False)

    def test_team(self):
        self.exercise(True)

    def test_all_parents_required(self):
        _,first = self.source()
        other = self.owner.save_preference(write(),"style","greentea",0)
        job = self.plan().jobs[0]
        source = replace(job,access=replace(job.access,preferences=("style",)))
        second = self.manager.task_output(self.submit(replace(self.plan(),jobs=(source,))),"first")
        merged = transform(lambda a,b:"combined "+a+" and "+b,first,second)
        self.assertEqual(len(merged.origin.confirmations),2)
        base = self.reader((merged,))
        reader = base.jobs[0]
        both = replace(reader.access,preferences=("format","style"))
        def run(access):
            return self.submit(replace(base,jobs=(replace(reader,access=access),)))
        with self.assertRaises(ConflictError):
            run(replace(both,history=first.origin.confirmations))
        with self.assertRaises(ConflictError):
            run(reader.access)
        self.assertFalse(self.prompts())
        run(both)
        self.assertIn("combined weekly and weekly",self.prompts()[-1])
        self.owner.revoke(write(),other,1)
        with self.assertRaises(ConflictError):
            run(both)
        self.assertEqual(len(self.prompts()),1)

    def test_between_assembly_and_dispatch(self):
        _,part = self.source()
        def revoke(key,n):
            if key=="reader":
                self.owner.revoke(write(),self.pref,1)
        plan = self.reader((transform(lambda _:"每七天一次",part),),True)
        with self.assertRaises(ConflictError):
            self.submit(replace(plan,before_send=revoke))
        self.assertEqual(self.prompts(),["second summary"])
        s = self.manager.active
        self.assertEqual(self.manager.session_progress(s)["status"],"interrupted")
        self.assertEqual(s.task_answers,{})

    def test_source_bound_to_request(self):
        from backend.controller import Controller
        _,part = self.source()
        direct = capture_user("demo","reader","event","weekly")
        ctl = Controller(self.manager)
        ctl.run_memory_task(self.reader((direct,)),request_id="one")
        with self.assertRaises(ConflictError):
            ctl.run_memory_task(self.reader((part,)),request_id="one")
        self.assertEqual(len(self.prompts()),1)
        with self.assertRaises(PermissionError):
            self.submit(self.reader((capture_user("demo","first","event","weekly"),)))
        with self.assertRaises(ConflictError):
            self.submit(self.reader((direct,"old recap")))
        with self.assertRaises(ConflictError):
            transform(lambda s:s,direct)
        job = replace(self.plan().jobs[0],report=part)
        with self.assertRaises(ConflictError):
            self.submit(replace(self.plan(),jobs=(job,)))
