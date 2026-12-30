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

    def test_default_team_centers(self):
        team = {m["id"]: m for m in default_team()}
        # 16 岗中的既有角色：lead 顶 A01/A02 两顶帽子，方向专家占 A07–A11，
        # 知识收割员 A15，报告收集员 A16。
        expect = {
            "lead": ("指挥调度", "A01"),
            "expert-web": ("专业技术", "A07"),
            "expert-pwn": ("专业技术", "A08"),
            "expert-reverse": ("专业技术", "A09"),
            "expert-crypto": ("专业技术", "A10"),
            "expert-misc": ("专业技术", "A11"),
            "knowledge-harvester": ("质量与知识", "A15"),
            "reporter": ("质量与知识", "A16"),
            # Task 1 新增的 5 个岗位。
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
        # 解题引擎内部角色与扩展方向专家不在 16 岗内，center/a_code 保持空。
        untagged = ("recon", "recon-web", "explorer", "ctf2",
                    "expert-forensics", "expert-ai", "expert-cloud",
                    "expert-blockchain", "expert-ics", "expert-iot")
        for member_id in untagged:
            member = team[member_id]
            self.assertEqual(member["center"], "", member_id)
            self.assertEqual(member["a_code"], "", member_id)
