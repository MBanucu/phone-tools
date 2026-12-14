"""The skill is part of the package, not just the checkout.

An agent that pip-installed phone-tools has no `.agents/` directory to read, so
`SKILL.md` travels inside the distribution. These tests keep the tracked copy,
the package copy and the `.agents` path from drifting apart.
"""

from __future__ import annotations

import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "phone_tools"
SKILL = PACKAGE / "SKILL.md"


class SkillTest(unittest.TestCase):
    def test_the_package_carries_the_skill(self) -> None:
        self.assertTrue(SKILL.is_file(), "phone_tools/SKILL.md is missing")
        text = SKILL.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"), "the skill needs frontmatter")
        frontmatter = text.split("---\n", 2)[1]
        self.assertIn("name: phone-tools", frontmatter)
        self.assertIn("description: ", frontmatter)

    def test_the_agents_path_is_the_package_file(self) -> None:
        linked = REPO / ".agents" / "skills" / "phone-tools" / "SKILL.md"
        self.assertTrue(linked.exists(), ".agents/skills/phone-tools/SKILL.md must resolve")
        self.assertEqual(linked.resolve(), SKILL.resolve())


if __name__ == "__main__":
    unittest.main()
