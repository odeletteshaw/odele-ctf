"""Offline contract tests for team configuration."""
import unittest

from agent.team_config import VALID_KINDS, default_team, normalize_team


class TeamConfigTest(unittest.TestCase):
    def test_rosters_are_independent(self):
        first = default_team()
        second = default_team()
        first[0]["skills"].clear()
        self.assertTrue(second[0]["skills"])
        self.assertEqual(second, default_team())

    def test_legacy_selectors_and_duplicate_ids(self):
        team = normalize_team([
            {"id": "a", "role": "worker", "skills": ["roles/old", "lead", "lead-method"]},
            {"id": "a", "role": "worker", "skills": []},
        ])
        self.assertEqual([m["id"] for m in team], ["a", "a-2"])
        self.assertEqual(team[0]["skills"], ["lead-method"])
        self.assertEqual(team[1]["skills"], [])
        self.assertEqual(normalize_team(team), team)

    def test_new_kinds_and_centers(self):
        for kind in ("triager", "researcher", "osint", "programmer", "reviewer"):
            self.assertIn(kind, VALID_KINDS)
        ids = {m["id"] for m in default_team()}
        for member_id in ("triager", "reviewer", "programmer", "researcher", "osint"):
            self.assertIn(member_id, ids)
        team = normalize_team([
            {"id": "t", "role": "worker", "kind": "triager",
             "center": "信息研究", "a_code": "A04", "skills": []},
        ])
        self.assertEqual(team[0]["center"], "信息研究")
        self.assertEqual(team[0]["a_code"], "A04")
        plain = normalize_team([{"id": "p", "role": "worker", "kind": "worker", "skills": []}])
        self.assertEqual(plain[0]["center"], "")
        self.assertEqual(plain[0]["a_code"], "")

    def test_default_role_shape(self):
        team = {m["id"]: m for m in default_team()}
        expect = {
            "triager": ("信息研究", "A04"),
            "researcher": ("信息研究", "A05"),
            "osint": ("信息研究", "A06"),
            "programmer": ("技术保障", "A12"),
            "reviewer": ("质量与知识", "A14"),
        }
        for member_id, (center, a_code) in expect.items():
            member = team[member_id]
            self.assertEqual(member["center"], center, member_id)
            self.assertEqual(member["a_code"], a_code, member_id)
            self.assertTrue(member["skills"], f"{member_id} skills must be non-empty")
