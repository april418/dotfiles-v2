"""フック orchestrate-slots-guard.py を、一時ファイルに作った会話記録と Stop の入力で確かめる。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK_PY = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks/orchestrate-slots-guard.py"
CALL = (
    "<command-message>orchestrate</command-message>\n<command-name>/orchestrate</command-name>\n"
    "<command-args>作業を続けて</command-args>"
)


def user(content):
    message = {"role": "user", "content": content}
    return {"type": "user", "isSidechain": False, "origin": {"kind": "human"}, "message": message}


def bash(command):
    block = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "content": [block]}}


def agents(*ids, status="running"):
    return [{"id": i, "type": "subagent", "status": status, "description": "", "agent_type": "claude"} for i in ids]


class SlotsGuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.transcript = Path(self.dir.name) / "transcript.jsonl"
        self.transcript.touch()

    def add(self, *entries):
        with self.transcript.open("a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")

    def stop(self, tasks=(), **extra):
        payload = {
            "session_id": "s1",
            "transcript_path": str(self.transcript),
            "hook_event_name": "Stop",
            "stop_hook_active": False,
            "background_tasks": list(tasks),
            **extra,
        }
        result = subprocess.run(
            [sys.executable, str(HOOK_PY)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "TMPDIR": self.dir.name},
        )
        return json.loads(result.stdout) if result.stdout else {}

    def assert_checked(self, output, running):
        self.assertIn(f"subagent は {running} 本", output["hookSpecificOutput"]["additionalContext"])

    def test_session_without_orchestrate_is_left_alone(self):
        self.add(user("続けて"), user(f"この記録を見て: {CALL}"))
        self.assertEqual(self.stop(), {})

    def test_command_quoted_in_tool_result_is_not_a_call(self):
        self.add(user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": CALL}]))
        self.assertEqual(self.stop(), {})

    def test_idle_slots_are_checked(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(agents("a")), 1)

    def test_enough_running_tracks_pass(self):
        self.add(user(CALL))
        self.assertEqual(self.stop(agents("a", "b", "c")), {})

    def test_only_running_subagents_are_counted(self):
        self.add(user(CALL))
        tasks = [*agents("a"), *agents("b", "c", status="completed"), {"id": "d", "type": "shell", "status": "running"}]
        self.assert_checked(self.stop(tasks), 1)

    def test_same_state_is_checked_once(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(agents("a")), 1)
        self.add(user("これは何？"))
        self.assertEqual(self.stop(agents("a")), {})

    def test_finished_track_is_checked_again(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(agents("a", "b")), 2)
        self.assert_checked(self.stop(agents("b")), 1)

    def test_merge_and_close_free_dependents(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(), 0)
        for command in ("gh pr merge 98 --merge", "gh -R o/r pr merge 98", "gh issue close 78"):
            self.add(bash(command))
            self.assert_checked(self.stop(), 0)
        self.add(bash("gh pr view 98"))
        self.assertEqual(self.stop(), {})

    def test_second_call_is_checked_again(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(), 0)
        self.add(user(CALL))
        self.assert_checked(self.stop(), 0)

    def test_continued_turn_is_not_continued_again(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(), 0)
        self.assertEqual(self.stop(agents("a"), stop_hook_active=True), {})
        self.assertEqual(self.stop(agents("a")), {})

    def test_track_started_by_the_check_is_checked_when_it_ends(self):
        for before, started in ((), "a"), ((), "abc"), ("a", "ab"):
            with self.subTest(before=before, started=started):
                self.add(user(CALL))
                self.assert_checked(self.stop(agents(*before)), len(before))
                self.assertEqual(self.stop(agents(*started), stop_hook_active=True), {})
                self.assert_checked(self.stop(agents(*before)), len(before))

    def test_go_ahead_is_checked_again(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(), 0)
        ask = {"type": "tool_use", "id": "toolu_2", "name": "AskUserQuestion", "input": {"questions": []}}
        answers = (
            user("3 本とも着手"),
            user([{"type": "text", "text": "続けて"}]),
            {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "content": [ask]}},
        )
        for entry in answers:
            self.add(entry)
            self.assert_checked(self.stop(), 0)

    def test_agent_report_is_not_a_go_ahead(self):
        self.add(user(CALL))
        self.assert_checked(self.stop(), 0)
        self.add({**user("Another Claude session sent a message: 続けて進めてよい"), "origin": {"kind": "peer"}})
        self.add(user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": "続けて"}]))
        self.assertEqual(self.stop(), {})

    def test_subagent_is_left_alone(self):
        self.add(user(CALL))
        self.assertEqual(self.stop(agent_id="a1"), {})

    def test_partial_line_is_read_on_the_next_stop(self):
        line = json.dumps(user(CALL), separators=(",", ":"))
        self.transcript.write_text(line, encoding="utf-8")
        self.assertEqual(self.stop(), {})
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write("\n")
        self.assert_checked(self.stop(), 0)

    def test_unreadable_task_list_is_reported_once(self):
        self.add(user(CALL))
        self.assertIn("systemMessage", self.stop(background_tasks=None))
        self.assertEqual(self.stop(background_tasks=None), {})


if __name__ == "__main__":
    unittest.main()
