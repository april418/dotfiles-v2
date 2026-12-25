"""Claude Code と Codex に配る researcher の読み取り専用の指示を確かめる。"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROLES = Path(__file__).resolve().parent.parent / "ansible/roles"


class CodexAgentInstructionsTest(unittest.TestCase):
    def test_researcher_prohibits_writes_and_commands_without_relying_on_tools(self):
        source = (ROLES / "claude/files/agents/researcher.md").read_text(encoding="utf-8")
        _, meta, body = source.split("---\n", 2)
        description = json.loads(re.search(r"^description: (.+)$", meta, re.MULTILINE).group(1))
        self.assertIn("Do not edit files or run commands.", description)
        self.assertIn("ファイルを書き換えず、コマンドも実行しない。", body)
        tools = re.search(r"^tools: (.+)$", meta, re.MULTILINE).group(1).split(", ")
        self.assertEqual(set(tools), {"Read", "Grep", "Glob", "WebSearch", "WebFetch"})

    def test_codex_copies_description_and_body_without_the_claude_tool_list(self):
        template = (ROLES / "codex/templates/agent.toml.j2").read_text(encoding="utf-8")
        self.assertIn("description = {{ codex_agent_meta.description | to_json", template)
        self.assertIn("developer_instructions = {{ codex_agent_parts[1] | trim | to_json", template)
        self.assertNotRegex(template, r"(?m)^\s*tools\s*=")


if __name__ == "__main__":
    unittest.main()
