"""command_guard.py を使うフックのテストの土台。一時的なリポジトリを作り、PreToolUse の入力でフックを流す。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks"


class GuardTest(unittest.TestCase):
    hook = ""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "XDG_"))},
            "HOME": str(self.home),
            "TMPDIR": str(self.home / "tmp"),
            "PATH": f"{self.home / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        (self.home / "tmp").mkdir()
        (self.home / "bin").mkdir()
        self.transcript = self.home / ".claude/projects/-repo/s1.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text("", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Someone")
        self.git("config", "user.email", "someone@example.com")
        self.commit("README.md", "hello\n")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def stage(self, name, content):
        self.write(name, content)
        self.git("add", name)

    def commit(self, name, content, message="change"):
        self.stage(name, content)
        self.git("commit", "-q", "-m", message)

    def run_hook(self, command, session="s1", tool="Bash", **more):
        payload = {
            "session_id": session,
            "transcript_path": str(self.transcript),
            "cwd": str(self.repo),
            "tool_name": tool,
            "tool_input": {"command": command},
            **more,
        }
        return subprocess.run(
            [sys.executable, str(HOOKS / self.hook)],
            input=json.dumps(payload),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_passed(self, *commands):
        for command in commands:
            with self.subTest(command):
                done = self.run_hook(command)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def assert_stopped(self, *commands, says="止めた"):
        for command in commands:
            with self.subTest(command):
                done = self.run_hook(command)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn(says, done.stderr)
