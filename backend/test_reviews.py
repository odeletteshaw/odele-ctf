"""Offline regression checks for the per-session review tab."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.controller import Controller, _retry_recap
from backend.manager import Manager, Session


class ReviewTest(unittest.TestCase):
    @patch("backend.controller.load_team", return_value=[])
    @patch.object(Session, "start")
    def test_retry_continue_restore(self, start, team):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.db"
            manager = Manager(path)
            self.addCleanup(manager.close)
            controller = Controller(manager)
            s = Session({}, "example", "misc")
            manager.sessions.append(s)
            s.state["status"] = "running"
            controller.guidance_session(s.id, "first")
            controller.reply_session(s.id, "second")
            for i in range(210):
                s._apply({"type": "message", "text": str(i)})
                s._apply({"type": "role", "summary": str(i)})
            s.state.update(status="needs_human", done=True, error="incomplete")
            controller.retry_session(s.id)
            s.state.update(status="failed", done=True, error="timeout")
            controller.set_writeup(s.id, "edited")
            controller.guidance_session(s.id, "third")
            s.state.update(status="failed", done=True)
            controller.retry_session(s.id)
            manager.close()
            restored = Manager(path)
            self.addCleanup(restored.close)
            session = restored.sessions[0]
            reviews = session.state["reviews"]
            self.assertEqual([r["inputs"] for r in reviews],
                             [["first", "second"], ["edited"], ["third"]])
            self.assertEqual([r["error"] for r in reviews], ["incomplete", "timeout", None])
            self.assertEqual(len(reviews[0]["summaries"]), 210)
            self.assertNotIn("reviews", session.spec)
            self.assertNotIn("reviews", Session({}, "other", "misc").state)

    def test_old_session(self):
        spec = {"context": "[用户补充] one"}
        state = {"messages": [{"from": "你", "text": "two"}], "roles": [{"summary": "old"}]}
        s = Session.from_row((1, "misc", "old", None, "failed", None,
                              json.dumps(spec), json.dumps(state), 0, 0))
        s.reset(spec)
        review = s.state["reviews"][0]
        self.assertEqual(review["inputs"], ["one", "two"])
        self.assertEqual(review["summaries"], state["roles"])

    def test_retry_recap_carries_experience_and_failure(self):
        s = Session({}, "example", "misc")
        s.state.update(status="needs_human", done=True, error="提交被平台拒绝 (wrong)")
        s.state["review_inputs"] = ["用 LSB 读最低位", "试过 base64 双层解码不对"]
        s.state["writeup"] = "# 题解\n## 3. 利用步骤（失败则写尝试与卡点）\n试过盲注但被 WAF 拦"
        s.state["review_summaries"] = [{"name": "侦察员", "summary": "发现 /flag 返回 403"}]
        s.state["messages"] = [{"from": "你", "text": "官方提示：重点是二次序列化"}]
        recap = _retry_recap(s)
        self.assertIn("失败原因：提交被平台拒绝", recap)
        self.assertIn("WAF", recap)          # 上次题解/复盘（解题经验）
        self.assertIn("二次序列化", recap)     # 用户给过的题解（messages）
        self.assertIn("LSB", recap)           # 用户给过的题解（review_inputs）

    @patch("backend.controller.load_team", return_value=[])
    @patch.object(Session, "start")
    def test_retry_and_continue_set_prior_attempts(self, start, team):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.db"
            manager = Manager(path)
            self.addCleanup(manager.close)
            controller = Controller(manager)
            s = Session({}, "example", "misc")
            manager.sessions.append(s)
            s.state.update(status="failed", done=True, error="timeout")
            s.state["review_inputs"] = ["我给的提示"]
            s.state["writeup"] = "复盘正文"
            controller.retry_session(s.id)
            self.assertIn("timeout", s.spec.get("prior_attempts", ""))
            self.assertIn("我给的提示", s.spec.get("prior_attempts", ""))
            s.state.update(status="failed", done=True, error="again")
            controller.guidance_session(s.id, "第二条提示")
            self.assertIn("again", s.spec.get("prior_attempts", ""))
            self.assertIn("我给的提示", s.spec.get("prior_attempts", ""))  # 上一轮的用户题解仍在
            self.assertIn("第二条提示", s.spec.get("context", ""))          # 本轮补充进 context

