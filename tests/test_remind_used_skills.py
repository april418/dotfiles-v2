"""フック remind-used-skills.py を、一時ファイルに作った会話記録と SessionStart の入力で確かめる。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK_PY = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks/remind-used-skills.py"


def call(name, tool_id, *, error=False, sidechain=False, content="Launching skill"):
    use = {"type": "tool_use", "id": tool_id, "name": "Skill", "input": {"skill": name}}
    result = {"type": "tool_result", "tool_use_id": tool_id, "content": content}
    if error:
        result["is_error"] = True
    return [
        {"type": "assistant", "isSidechain": sidechain, "message": {"role": "assistant", "content": [use]}},
        {"type": "user", "isSidechain": sidechain, "message": {"role": "user", "content": [result]}},
    ]


class RemindUsedSkillsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.transcript = Path(self.dir.name) / "transcript.jsonl"
        self.transcript.touch()

    def add(self, entries):
        with self.transcript.open("a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")

    def start(self, **extra):
        payload = {
            "session_id": "s1",
            "transcript_path": str(self.transcript),
            "hook_event_name": "SessionStart",
            "source": "compact",
            **extra,
        }
        result = subprocess.run(
            [sys.executable, str(HOOK_PY)], input=json.dumps(payload), capture_output=True, text=True, check=True
        )
        return json.loads(result.stdout) if result.stdout else {}

    def names(self, **extra):
        context = self.start(**extra)["hookSpecificOutput"]["additionalContext"]
        return context.split("次のとおり: ", 1)[1].split("。", 1)[0].split("、")

    def test_lists_each_skill_once_from_the_latest_call(self):
        for i, name in enumerate(["git-workflow", "git-push", "yomiyasu:yomiyasu", "git-workflow"]):
            self.add(call(name, f"t{i}"))
        self.assertEqual(self.names(), ["git-workflow", "yomiyasu:yomiyasu", "git-push"])

    def test_keeps_skills_called_before_an_earlier_compaction(self):
        self.add(call("git-push", "t1"))
        self.add([{"type": "system", "subtype": "compact_boundary"}])
        self.add(call("git-pr", "t2"))
        self.assertEqual(self.names(), ["git-pr", "git-push"])

    def test_ignores_failed_subagent_and_typed_calls(self):
        self.add(call("orchestrate", "t1", error=True))
        self.add(call("git-commit", "t2", sidechain=True))
        typed = "<command-message>doctor</command-message>\n<command-name>/doctor</command-name>"
        self.add([{"type": "user", "message": {"role": "user", "content": typed}}])
        self.assertEqual(self.start(), {})
        self.add(call("git-pr", "t3"))
        self.assertEqual(self.names(), ["git-pr"])

    def test_ignores_skills_run_in_a_subagent(self):
        forked = 'Skill "audit" completed (forked execution).\n\nResult:\nok'
        self.add(call("audit", "t1", content=forked))
        self.add(call("audit-2", "t2", content=[{"type": "text", "text": forked}]))
        self.assertEqual(self.start(), {})
        self.add(call("git-pr", "t3", content="Launching skill: git-pr\n(forked execution"))
        self.assertEqual(self.names(), ["git-pr"])

    def test_caps_the_list_at_the_latest_twenty(self):
        for i in range(25):
            self.add(call(f"skill-{i}", f"t{i}"))
        self.assertEqual(self.names(), [f"skill-{i}" for i in range(24, 4, -1)])

    def test_only_the_main_session_after_compaction_is_reminded(self):
        self.add(call("git-pr", "t1"))
        for source in ("resume", "startup", "clear"):
            self.assertEqual(self.start(source=source), {})
        self.assertEqual(self.start(agent_id="a1"), {})

    def test_missing_transcript_and_broken_lines_do_not_fail(self):
        self.assertEqual(self.start(transcript_path=str(self.transcript) + ".none"), {})
        self.assertEqual(self.start(transcript_path=None), {})
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write('{"name":"Skill"\n')
        self.add(call("git-pr", "t1"))
        self.assertEqual(self.names(), ["git-pr"])

    def test_unreadable_transcript_is_reported(self):
        self.assertIn("remind-used-skills が失敗した", self.start(transcript_path=self.dir.name)["systemMessage"])


if __name__ == "__main__":
    unittest.main()
