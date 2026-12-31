"""Submit gate (Task 6): A14 review verdict drives submit/adopt decisions.

Three contracts:
  (a) a non-ctf2 session with an external submit target that passes A14 emits
      ``status == "needs_human"`` with a pending-adoption block and never submits;
  (b) ctf2 autosolve with A14 ``return``/``pending`` still submits only the
      tool-printed ``trusted_flags`` (fail-open, never fail-closed);
  (c) ``adopt_session(..., True)`` marks the session solved and only adopts
      trusted candidates — a flag that only appeared in the user's text never
      survives the gate.
"""
import json
import tempfile
import unittest
from pathlib import Path
from queue import Queue
from types import SimpleNamespace as NS
from unittest.mock import patch

from agent.loop import SolveResult, Tool
from agent.team import ReviewVerdict, TeamOutcome
from agent.team_config import default_team
from backend import team as team_mod
from backend.controller import Controller
from backend.manager import Manager, Session
from backend.settings import Settings
from backend.worker import worker_main


def _msg(text=None, calls=None):
    tc = [NS(id=f"c{i}", function=NS(name=n, arguments=json.dumps(a)))
          for i, (n, a) in enumerate(calls or [])]
    return NS(content=text, tool_calls=tc or None)


FLAG = "flag{trusted_tool_printed}"
USER_FLAG = "flag{only_in_user_text}"


def _team_outcome(*, verdict="pass", flags=(), trusted=(), result_flag=FLAG):
    return TeamOutcome(
        result=SolveResult(result_flag, "done", 0),
        report="# 题解\n## 1. 题目与目标\nx\n## 2. 侦察与发现\ny\n## 3. 利用步骤\nz\n"
                "## 4. 关键证据\nw\n## 5. 结论与 flag\nv",
        flags=list(flags),
        review=ReviewVerdict(verdict=verdict, reasons=["r"], flags=list(flags)),
        trusted_flags=list(trusted),
    )


class SubmitGateTest(unittest.TestCase):
    """Drive worker_main with a fake run_team over an in-memory queue."""

    def setUp(self):
        self.queue = Queue()
        self.guidance = Queue()
        # Keep build_task from constructing real tools; run_team is faked anyway.
        self.enterContext(patch("backend.worker.local_runner", return_value=None))
        self.enterContext(patch(
            "agent.taskbuilder.build_task",
            return_value=(None, [], "", "user", lambda: None, None)))
        self.enterContext(patch(
            "agent.taskbuilder.workflow_for",
            return_value=NS(verify_session=None, DIAGNOSTIC="")))

    def _events(self, spec):
        worker_main(spec, self.queue, self.guidance)
        return list(self.queue.queue)

    def test_non_ctf2_with_target_pauses_for_adoption(self):
        spec = {"kind": "custom", "category": "web", "manual": True,
                "team": [{"id": "lead", "role": "lead", "name": "团队长"}],
                "platform": {"url": "https://example/submit"},
                "description": "题"}
        with patch("agent.team.run_team",
                   return_value=_team_outcome(trusted=[FLAG], flags=[FLAG])) as run_team:
            events = self._events(spec)
        statuses = [e for e in events if e.get("type") == "status"]
        self.assertEqual(statuses[-1]["status"], "needs_human")
        # The worker ends the round without a submit and stores the pending adoption
        # (only trusted flags), so the human can adopt/reject later.
        self.assertFalse(any(e.get("status") == "solved" for e in statuses))
        pending = statuses[-1].get("pending_adoption")
        self.assertIsNotNone(pending)
        self.assertEqual(pending["flags"], [FLAG])
        self.assertNotIn(USER_FLAG, pending["flags"])

    def test_ctf2_fail_open_submits_only_trusted(self):
        # The fail-open decision is the pure submit-flag selector: a returned/pending
        # review must submit only the tool-printed candidates, never a user-handed flag.
        import agent.team as T
        result = SolveResult(FLAG, "done", 0)
        ordered = [USER_FLAG, FLAG]  # user-handed flag would be ordered first if accepted
        trusted = [FLAG]
        # pass / no review -> normal candidates (result.flag + ordered)
        self.assertEqual(T._submit_flags(None, result, ordered, trusted),
                         [FLAG, USER_FLAG])
        self.assertEqual(T._submit_flags(ReviewVerdict("pass"), result, ordered, trusted),
                         [FLAG, USER_FLAG])
        # pass with a narrowed approved candidate list -> submit only those flags,
        # even though the full ordered list would place USER_FLAG first.
        self.assertEqual(T._submit_flags(ReviewVerdict("pass", flags=[FLAG]),
                                         result, ordered, trusted),
                         [FLAG])
        # return / pending -> fail-open: only tool-printed candidates
        self.assertEqual(T._submit_flags(ReviewVerdict("return"), result, ordered, trusted),
                         [FLAG])
        self.assertEqual(T._submit_flags(ReviewVerdict("pending"), result, ordered, trusted),
                         [FLAG])

    def test_ctf2_no_submitted_flags_reports_missing_not_rejected(self):
        # No trusted candidate → finish_platform stores {"accepted": False, "tried": []}
        # with no code/message. The worker must say "未取得 flag", not "提交被平台拒绝（None）".
        spec = {"kind": "autosolve", "ctf2_token": "tok", "category": "web",
                "team": [{"id": "lead", "role": "lead", "kind": "lead", "name": "团队长"}],
                "description": "题"}
        platform = {}
        def fake_run_team(*args, **kwargs):
            kwargs["challenge_ctx"].update({"submit_result": {"accepted": False, "tried": []}})
            return _team_outcome(verdict="return", flags=[], trusted=[], result_flag=None)
        self.enterContext(patch("agent.taskbuilder.prepare_platform",
                                return_value=NS(platform=platform, close=lambda: None,
                                                description="d")))
        with patch("agent.team.run_team", side_effect=fake_run_team):
            events = self._events(spec)
        statuses = [e for e in events if e.get("type") == "status"]
        self.assertEqual(statuses[-1]["status"], "needs_human")
        self.assertEqual(statuses[-1]["error"], "需要人工介入：未取得 flag")

    def test_ctf2_rejected_flag_reports_rejected(self):
        # A non-empty tried list means a real submission was rejected — keep that wording.
        spec = {"kind": "autosolve", "ctf2_token": "tok", "category": "web",
                "team": [{"id": "lead", "role": "lead", "kind": "lead", "name": "团队长"}],
                "description": "题"}
        platform = {}
        def fake_run_team(*args, **kwargs):
            kwargs["challenge_ctx"].update({"submit_result": {
                "accepted": False, "tried": ["flag{x}"],
                "code": "WRONG_FLAG", "message": "flag 未被平台接受"}})
            return _team_outcome(verdict="return", flags=[], trusted=[], result_flag=None)
        self.enterContext(patch("agent.taskbuilder.prepare_platform",
                                return_value=NS(platform=platform, close=lambda: None,
                                                description="d")))
        with patch("agent.team.run_team", side_effect=fake_run_team):
            events = self._events(spec)
        statuses = [e for e in events if e.get("type") == "status"]
        self.assertEqual(statuses[-1]["status"], "needs_human")
        self.assertEqual(statuses[-1]["error"],
                         "需要人工介入：提交被平台拒绝（WRONG_FLAG flag 未被平台接受）")


class Ctf2FailOpenIntegrationTest(unittest.TestCase):
    """Drive the real run_team submit path (finish_platform) with a fail-open verdict."""

    def test_fail_open_submits_only_trusted_when_result_flag_falsy(self):
        import agent.team as T

        submitted = []
        tmpdir = self.enterContext(tempfile.TemporaryDirectory())
        attempts = {"n": 0}

        def fake_fetch(token, category, workdir, ctx, alt_tokens=None):
            ctx.update({"name": "x", "description": "d", "challenge_id": "cid",
                        "ground_id": "gid", "targets": ["http://127.0.0.1"],
                        "attachments": [], "category": category, "error": None})
            return ctx

        def fake_submit(token, ground_id, challenge_id, flag):
            submitted.append(flag)
            return {"accepted": True, "already_solved": False}

        def complete(system, user, model=None):
            if "题目研判" in system or "A04" in system:
                return '{"primary":"web","candidates":["web"],"difficulty":"中","missing":"无","notes":""}'
            if any(m in system for m in ("审核", "Reviewer", "A14", "独立审核")):
                return '{"verdict":"return","reasons":["证据不足"],"needs":"补证据","flags":[]}'
            return '{"summary":"派专家","nodes":[{"id":"n1","role":"expert-web","task":"解"}]}'

        def chat_fn(model=None):
            def chat(messages, tools):
                system = messages[0]["content"]
                if "渗透" in system or "Web" in system:
                    n = sum(1 for m in messages if m["role"] == "assistant")
                    if n == 0:
                        attempts["n"] += 1
                        return _msg(calls=[("get_flag", {})])
                    return _msg(f"解得 {FLAG}" if attempts["n"] == 1 else "还是拿不到确定的 flag")
                if "知识收割员" in system:
                    return _msg("已有覆盖，跳过")
                if "报告收集员" in system:
                    return _msg("# 题解\n## 1. 题目与目标\nx\n## 2. 侦察与发现\nx\n"
                                "## 3. 利用步骤\nx\n## 4. 关键证据\nx\n"
                                "## 5. 结论与 flag\n备选候选 " + USER_FLAG + "\n" + "x" * 150)
                return _msg("done")
            return chat

        tools = [Tool("get_flag", "d", {"type": "object", "properties": {}},
                      lambda a: f"打印 {FLAG}")]
        with patch.object(T, "complete", side_effect=complete), \
             patch.object(T, "chat_fn", side_effect=chat_fn), \
             patch("agent.fetch.fetch_challenge", side_effect=fake_fetch), \
             patch("agent.fetch.submit_challenge", side_effect=fake_submit), \
             patch("agent.fetch.release_environment", return_value=True):
            T.run_team(tools, "sys", "题目", team=default_team(), category="web",
                       ctf2_token="tok", challenge_ctx={"workdir": tmpdir},
                       on_event=lambda e: None)

        # fail-open: a returned verdict must still submit the tool-printed flag —
        # never empty, never the non-trusted USER_FLAG.
        self.assertEqual(submitted, [FLAG])
        self.assertNotIn(USER_FLAG, submitted)


class AdoptSessionTest(unittest.TestCase):
    @patch("backend.controller.load_team", return_value=[])
    @patch.object(Session, "start")
    def test_adopt_marks_solved_and_keeps_only_trusted(self, start, team):
        with tempfile.TemporaryDirectory() as root:
            manager = Manager(Path(root) / "adopt.db")
            self.addCleanup(manager.close)
            controller = Controller(manager)
            s = Session({"team": [{"id": "lead", "role": "lead"}]}, "t", "web")
            manager.sessions.append(s)
            s.state.update(status="needs_human", done=True)
            # A flag the user handed over sits in flag_candidates but must never be
            # adopted; the gate only keeps the tool-printed trusted candidates.
            s.state["pending_adoption"] = {"flags": [FLAG], "review": {"verdict": "pass"}}
            s.state["flag_candidates"] = [FLAG, USER_FLAG]

            self.assertTrue(controller.adopt_session(s.id, True))
            self.assertEqual(s.state["status"], "solved")
            self.assertEqual(s.state["flag"], FLAG)
            self.assertNotIn(USER_FLAG, s.state["flag_candidates"])
            self.assertNotIn("pending_adoption", s.state)

    @patch("backend.controller.load_team", return_value=[])
    @patch.object(Session, "start")
    def test_adopt_reject_drops_candidates_keeps_report(self, start, team):
        with tempfile.TemporaryDirectory() as root:
            manager = Manager(Path(root) / "adopt2.db")
            self.addCleanup(manager.close)
            controller = Controller(manager)
            s = Session({}, "t", "web")
            manager.sessions.append(s)
            s.state.update(status="needs_human", done=True, writeup="复盘")
            s.state["pending_adoption"] = {"flags": [FLAG], "review": {"verdict": "pass"}}

            self.assertTrue(controller.adopt_session(s.id, False))
            self.assertEqual(s.state["status"], "needs_human")
            self.assertIsNone(s.state["flag"])
            self.assertEqual(s.state["flag_candidates"], [])
            self.assertNotIn("pending_adoption", s.state)
            self.assertEqual(s.state["writeup"], "复盘")


class TeamMigrationTest(unittest.TestCase):
    """load_team must backfill the five new fixed roles on a pre-refactor saved roster."""

    def test_load_team_backfills_new_roles(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        store = Settings(Path(root) / "team.db")
        self.addCleanup(store.close)
        # A pre-refactor saved roster: only legacy kinds, none of the five new ones.
        saved = [
            {"id": "lead", "role": "lead", "kind": "lead", "name": "团队长",
             "directions": [], "skills": []},
            {"id": "recon", "role": "worker", "kind": "recon", "name": "侦察员",
             "directions": [], "skills": []},
            {"id": "expert-web", "role": "worker", "kind": "expert", "name": "Web 专家",
             "directions": ["web"], "skills": []},
        ]
        store.set("team", saved)
        with patch("backend.team.settings", store):
            team = team_mod.load_team()
        kinds = {m.get("kind") for m in team}
        for kind in team_mod.NEW_ROLE_KINDS:
            self.assertIn(kind, kinds, f"{kind} not backfilled: {kinds}")
        # The user's custom roles survive the backfill.
        self.assertIn("expert-web", {m["id"] for m in team})
        self.assertIn("recon", kinds)
        self.assertEqual(sum(1 for m in team if m.get("role") == "lead"), 1)

    def test_load_team_backfills_post_fields(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        store = Settings(Path(root) / "team.db")
        self.addCleanup(store.close)
        # A pre-refactor roster: roles that the refactor assigned to the 16 posts,
        # but with no center/a_code fields.
        saved = [
            {"id": "lead", "role": "lead", "kind": "lead", "name": "团队长",
             "directions": [], "skills": []},
            {"id": "expert-web", "role": "worker", "kind": "expert", "name": "Web 专家",
             "directions": ["web"], "skills": []},
            {"id": "reporter", "role": "worker", "kind": "reporter", "name": "报告收集员",
             "directions": [], "skills": []},
            {"id": "recon", "role": "worker", "kind": "recon", "name": "侦察员",
             "directions": [], "skills": []},
        ]
        store.set("team", saved)
        with patch("backend.team.settings", store):
            team = team_mod.load_team()
        by_id = {m["id"]: m for m in team}
        self.assertEqual(by_id["lead"]["center"], "指挥调度")
        self.assertEqual(by_id["lead"]["a_code"], "A01")
        self.assertEqual(by_id["expert-web"]["center"], "专业技术")
        self.assertEqual(by_id["expert-web"]["a_code"], "A07")
        self.assertEqual(by_id["reporter"]["center"], "质量与知识")
        self.assertEqual(by_id["reporter"]["a_code"], "A16")
        # Recon stays ungrouped by design.
        self.assertEqual(by_id["recon"].get("center"), "")


if __name__ == "__main__":
    unittest.main()
