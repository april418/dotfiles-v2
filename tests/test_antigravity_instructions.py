"""agy に配るグローバル指示を、ansible を流さずに vars の式とテンプレートから組み立てて確かめる。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROLES = Path(__file__).resolve().parent.parent / "ansible/roles"
TEMPLATES = ROLES / "antigravity/templates"
VARS = (ROLES / "antigravity/vars/main.yml").read_text(encoding="utf-8")
AGENTS = (ROLES / "claude/files/AGENTS.md").read_text(encoding="utf-8")
CHARACTERS = sorted(path.stem for path in (ROLES / "claude/files/characters").glob("*.md"))
# https://antigravity.google/docs/rules の「Size limits and token budgets」
RULES_BUDGET_TOKENS = 20000
# agy が会話の記録に残す Rules のトークン数は、バイト数の 3 分の 1 だった（1.5.27 で実測）。
BYTES_PER_TOKEN = 3
# プロジェクトの AGENTS.md などのために空けておく分。
PROJECT_RULES_BYTES = 8000


def find(pattern):
    return re.search(pattern, VARS, re.MULTILINE).group(1)


EXCLUDED = re.findall(r"^  - (.+)$", find(r"^antigravity_excluded_sections:\n((?:  - .+\n)+)"), re.MULTILINE)
CHARACTER_SECTION = find(r"^antigravity_character_section: (.+)$")
# 配置の一覧の {テンプレート: ~/.gemini からの配置先}。
FILES = dict(
    re.findall(r'^  - src: (.+)\n    dest: "\{\{ antigravity_instructions_dir \}\}/(.+)"$', VARS, re.MULTILINE)
)

COMBINATIONS = [(character, template) for character in CHARACTERS for template in FILES]


def headings(text):
    return re.findall(r"^## (.+)$", text, re.MULTILINE)


def regex(name):
    """vars の正規表現を、中の Jinja の式が挙げる見出しを埋めて返す。"""

    def names(match):
        listed = EXCLUDED if "antigravity_excluded_sections" in match.group(0) else []
        single = [CHARACTER_SECTION] if "antigravity_character_section" in match.group(0) else []
        return "|".join(map(re.escape, [*listed, *single]))

    return re.sub(r"\{\{.+?\}\}", names, find(rf"^{name}: '(.+)'$"))


def evaluate(name, character):
    """vars の式を、使っている lookup とフィルタだけを Python で置き換えて評価する。"""
    source, *filters = find(rf'^{name}: "\{{\{{ (.+) \}}\}}"$').split(" | ")
    if source.startswith("lookup("):
        terms = re.fullmatch(r"lookup\('ansible\.builtin\.file', role_path \+ (.+)\)", source).group(1).split(" + ")
        path = "".join(character if term == "claude_character_selected" else term.strip("'") for term in terms)
        text = Path(f"{ROLES / 'antigravity'}{path}").read_text(encoding="utf-8").rstrip()
    else:
        text = evaluate(source, character)
    for call in filters:
        function, arguments = re.fullmatch(r"(\w+)(?:\((.+)\))?", call).groups()
        if function == "trim":
            text = text.strip()
        elif function == "regex_search":
            text = re.search(regex(arguments), text).group(0)
        elif function == "regex_replace":
            pattern, replacement = arguments.split(", ")
            text = re.sub(regex(pattern), replacement.strip("'"), text)
        else:
            raise NotImplementedError(call)
    return text


def render(template, character):
    text = (TEMPLATES / template).read_text(encoding="utf-8")
    text = re.sub(r"\{% for .+?endfor %\}", "".join(f"「{s}」" for s in EXCLUDED), text)
    text = text.replace("{{ antigravity_character_section }}", CHARACTER_SECTION)
    return re.sub(r"\{\{ (\w+) \}\}", lambda match: evaluate(match.group(1), character), text)


def cells(text):
    """表の行を、桁揃えを除いたセルの並びにする。"""
    return [
        [re.sub(r"^-{3,}$", "---", c.strip()) for c in line.split("|")] if line.startswith("|") else line
        for line in text.strip().splitlines()
    ]


class AntigravityInstructionsTest(unittest.TestCase):
    def test_every_template_is_installed(self):
        self.assertEqual(set(FILES), {path.name for path in TEMPLATES.glob("*.md.j2")})

    def test_templates_are_rendered(self):
        for character, template in COMBINATIONS:
            with self.subTest(character=character, template=template):
                self.assertNotRegex(render(template, character), r"\{\{|\{%")

    def test_only_excluded_sections_are_dropped(self):
        self.assertLessEqual({*EXCLUDED, CHARACTER_SECTION}, set(headings(AGENTS)))
        kept = [h for h in headings(AGENTS) if h not in (*EXCLUDED, CHARACTER_SECTION)]
        self.assertEqual(headings(render("GEMINI.md.j2", CHARACTERS[0])), kept)

    def test_decision_log_references_have_an_environment_fallback(self):
        self.assertIn("判断ログ", EXCLUDED)
        memory_rule = (ROLES / "claude/files/rules/memory-placement.md").read_text(encoding="utf-8")
        self.assertIn("判断ログ", memory_rule)
        self.assertIn("決まった前提", memory_rule)
        for character in CHARACTERS:
            with self.subTest(character=character):
                generated = render("GEMINI.md.j2", character)
                self.assertNotIn("判断ログ", headings(generated))
                self.assertIn("判断ログの自動復元は行わない。", generated)
                self.assertIn("現在の会話内の作業メモ", generated)
                self.assertIn("別のセッションに自動で引き継がれるとは仮定しない。", generated)

    def test_character_keeps_the_text(self):
        section = re.search(rf"(?ms)^## {CHARACTER_SECTION}\n.*?(?=^## )", AGENTS).group(0)
        self.assertEqual(cells(evaluate("antigravity_character_common", CHARACTERS[0])), cells(section))
        for character in CHARACTERS:
            with self.subTest(character=character):
                original = (ROLES / f"claude/files/characters/{character}.md").read_text(encoding="utf-8")
                self.assertEqual(cells(evaluate("antigravity_character", character)), cells(original))

    def test_rules_are_where_antigravity_reads_them(self):
        # agy は config/rules/ の直下の .md だけを読み、先頭の frontmatter に正しい trigger が無いものは知らせずに捨てる。
        self.assertEqual(FILES["GEMINI.md.j2"], "GEMINI.md")
        for template, dest in FILES.items():
            if template != "GEMINI.md.j2":
                with self.subTest(template=template):
                    self.assertRegex(dest, r"\Aconfig/rules/[^/]+\.md\Z")
                    text = render(template, CHARACTERS[0])
                    self.assertRegex(text, r"\A---\ntrigger: always_on\ndescription: .+\n---\n")

    def test_fits_in_the_file_limit(self):
        limit = int(find(r"^antigravity_instructions_max_bytes: (\d+)$"))
        for character, template in COMBINATIONS:
            with self.subTest(character=character, template=template):
                self.assertLessEqual(len(render(template, character).encode()), limit)

    def test_leaves_room_for_project_rules(self):
        for character in CHARACTERS:
            with self.subTest(character=character):
                size = sum(len(render(template, character).encode()) for template in FILES)
                self.assertLessEqual(size + PROJECT_RULES_BYTES, RULES_BUDGET_TOKENS * BYTES_PER_TOKEN)


if __name__ == "__main__":
    unittest.main()
