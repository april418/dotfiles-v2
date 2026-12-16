"""agy に配るグローバル指示を、ansible を流さずに vars とテンプレートから組み立てて確かめる。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROLES = Path(__file__).resolve().parent.parent / "ansible/roles"
AGENTS = (ROLES / "claude/files/AGENTS.md").read_text(encoding="utf-8").rstrip("\n")
TEMPLATE = (ROLES / "antigravity/templates/GEMINI.md.j2").read_text(encoding="utf-8")
VARS = (ROLES / "antigravity/vars/main.yml").read_text(encoding="utf-8")


def find(pattern):
    return re.search(pattern, VARS, re.MULTILINE).group(1)


EXCLUDED = re.findall(r"^  - (.+)$", find(r"^antigravity_excluded_sections:\n((?:  - .+\n)+)"), re.MULTILINE)


def render():
    """vars の正規表現とテンプレートを、Jinja の式を置き換えて当てる。"""
    pattern = re.sub(
        r"\{\{.+?\}\}",
        lambda _: "|".join(map(re.escape, EXCLUDED)),
        find(r"^antigravity_excluded_sections_pattern: '(.+)'$"),
    )
    text = re.sub(r"\{% for .+?endfor %\}", "".join(f"「{s}」" for s in EXCLUDED), TEMPLATE)
    return text.replace("{{ antigravity_shared_instructions }}", re.sub(pattern, "", AGENTS))


class AntigravityInstructionsTest(unittest.TestCase):
    def test_template_is_rendered(self):
        self.assertNotRegex(render(), r"\{\{|\{%")

    def test_only_excluded_sections_are_dropped(self):
        headings = re.findall(r"^## (.+)$", AGENTS, re.MULTILINE)
        self.assertLessEqual(set(EXCLUDED), set(headings))
        kept = [h for h in headings if h not in EXCLUDED]
        self.assertEqual(re.findall(r"^## (.+)$", render(), re.MULTILINE), kept)

    def test_fits_in_the_file_limit(self):
        limit = int(find(r"^antigravity_instructions_max_bytes: (\d+)$"))
        self.assertLessEqual(len(render().encode()), limit, "antigravity_excluded_sections に節を足す")


if __name__ == "__main__":
    unittest.main()
