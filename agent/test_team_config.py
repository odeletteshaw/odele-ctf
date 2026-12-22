"""Offline contract tests for team configuration."""
import unittest

from agent.team_config import default_team, normalize_team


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
