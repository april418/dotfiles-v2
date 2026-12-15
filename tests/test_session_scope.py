"""担当の一覧を出す session_scope.py を、一時ファイルに作った会話記録と、偽の gh で確かめる。"""

from __future__ import annotations

import subprocess
import sys
import time
import unittest
from pathlib import Path

from orchestrate_hooks import (
    CALL,
    HOOKS,
    SESSION,
    HookTest,
    bash,
    claimed,
    created,
    opened,
    result,
    url,
    user,
    working,
)

sys.path.insert(0, str(HOOKS))
import session_scope


class SessionScopeTest(HookTest):
    def setUp(self):
        super().setUp()
        self.transcript = Path(self.dir.name) / f".claude/projects/-work-app/{SESSION}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.touch()

    def list(self, *args, session=SESSION):
        return subprocess.run(
            [sys.executable, str(HOOKS / "session_scope.py"), *args],
            capture_output=True,
            text=True,
            check=False,
            env={**self.env(), "CLAUDE_CODE_SESSION_ID": session},
        )

    def test_work_before_the_summary_is_listed(self):
        self.add(user(CALL), *created("acme/app#1", "acme/app#2"), *claimed("acme/app#7"), *opened("acme/app#12"))
        summary = {**user("要約: gh pr create で acme/app#99 を作った"), "isCompactSummary": True}
        del summary["origin"]
        self.add(summary, user("acme/other#22 も直して"), user("acme/other#23 は触るな"))
        self.github(
            {
                "acme/app#1": "MERGED",
                "acme/app#2": "DRAFT",
                "acme/app#7": working("PR のマージの承認待ち"),
                "acme/app#12": {"state": "OPEN"},
                "acme/other#22": "OPEN",
            }
        )
        done = self.list()
        self.assertEqual(done.returncode, 0, done.stderr)
        for line in (
            "このセッションで作った PR: 2 件、うち終わっていないもの 1 件",
            "- acme/app#2（下書き） PR の題",
            "- acme/app#7（開いている、状況: PR のマージの承認待ち） Issue の題",
            "- acme/app#12（開いている） Issue の題",
            "- acme/other#22（開いている） PR の題",
            "ユーザーが止めたもの: acme/other#23",
        ):
            self.assertIn(line, done.stdout.splitlines())
        self.assertNotIn("acme/app#1（", done.stdout)
        self.assertNotIn("#99", done.stdout)
        self.assertIn("- acme/app#1（マージ済み）", self.list("--all").stdout)

    def test_only_the_main_conversation_is_read(self):
        self.add(*({**entry, "isSidechain": True} for entry in created("acme/app#3")))
        self.add(user('<pasted_content id="1">acme/app#4 を直して</pasted_content id="1">'))
        self.add({**user("Another Claude session sent a message: acme/app#5 を直して"), "origin": {"kind": "peer"}})
        self.add(bash("gh pr view 6 --repo acme/app --json url"), result(url("acme/app#6")))
        # 記録を調べるスクリプトの中の gh は、打ったことにならない。
        self.add(
            bash("python3 - <<'EOF'\nprint('gh pr create', '--add-label agent:doing')\nEOF"), result(url("acme/app#8"))
        )
        self.assertNotRegex(self.list().stdout, r"acme/app#\d")

    def test_failed_command_makes_nothing(self):
        call, _ = created("acme/app#3")
        self.add(call, result("pull request create failed: GraphQL: No commits between main and x"))
        call, _ = claimed("acme/app#7")
        self.add(call, result("could not add label: 'agent:doing' not found"))
        self.assertNotRegex(self.list().stdout, r"acme/app#\d")

    def test_issue_written_next_to_a_new_one_is_not_created(self):
        command = "gh issue create --repo acme/app --title t --body b; gh issue edit 5 --repo acme/app --add-label x"
        urls = "\n".join(f"https://github.com/acme/app/issues/{n}" for n in (12, 5))
        self.add(bash(command), result(urls))
        self.assertIn("acme/app#12", self.list().stdout)
        self.assertNotIn("acme/app#5", self.list().stdout)

    def test_request_of_a_started_session_is_read(self):
        """ほかのセッションが立てたセッションの最初の依頼には、origin が無い。"""
        brief = {**user("<system-reminder>acme/app#1</system-reminder>\nacme/app#15 を直す"), "promptSource": "sdk"}
        del brief["origin"]
        self.add(brief, {**brief, "message": {"role": "user", "content": "acme/app#16 を直す"}})
        out = self.list().stdout
        self.assertIn("acme/app#15", out)
        self.assertNotRegex(out, "acme/app#16?（")

    def test_github_failure_keeps_the_list(self):
        self.add(*created("acme/app#1"), *claimed("acme/app#7"))
        self.github(None)
        out = self.list().stdout
        self.assertIn("- acme/app#1（状態を確かめられなかった）", out)
        self.assertIn("- acme/app#7（状態を確かめられなかった、目印あり）", out)

    def test_missing_session_is_reported(self):
        self.assertIn("会話記録が", self.list(session="none").stderr)
        self.assertNotEqual(self.list(session="").returncode, 0)


class ReadRequestTest(unittest.TestCase):
    def test_numbers(self):
        for text, expected in (
            ("87 を PR まで", ["#87"]),
            ("PR 87と#88、app#89", ["app#89", "#88", "#87"]),
            ("２１をマージ", ["#21"]),
            ("2 本ともマージ、3 件閉じて、2度とするな", []),
            ("12/29 の 10:30 に v1.2.3 を出して", []),
            ("acme/app/pull/3 ではなく 2026-01-02 の分", []),
        ):
            with self.subTest(text=text):
                self.assertCountEqual(session_scope.spoken_refs(text), expected)

    def test_prohibition(self):
        for text in ("21 はマージすんな", "21 は触らないで", "21 は関係ない", "21 はやめて", "21 を勝手に探すな"):
            with self.subTest(text=text):
                self.assertEqual(session_scope.read_request(text, ""), ([], [], ["#21"]))
        for text in ("21 は残ってないので直して", "21 をマージするなら先に 22 を直して"):
            with self.subTest(text=text):
                self.assertEqual(session_scope.read_request(text, "")[2], [])

    def test_only_the_stated_target_is_requested(self):
        """発言の対象を、待つ先や比べる相手として出てくる番号まで広げない。"""
        for text, granted, refused in (
            ("acme/app#7 を PR まで", ["acme/app#7"], []),
            ("acme/app#7 は acme/other#21 を待ってるから、先に acme/app#8 を直して", ["acme/app#7", "acme/app#8"], []),
            ("acme/other#21 の後に acme/app#7 をマージして", ["acme/app#7"], []),
            ("acme/app#7（acme/other#21 に依存）を進めて", ["acme/app#7"], []),
            ("acme/other#21 って何の PR？", [], []),
            ("acme/app#7 をマージしてくれる？", ["acme/app#7"], []),
            ("acme/app#30 はレビュー不要なのでマージして", ["acme/app#30"], []),
            ("acme/app#30 をマージしてブランチは消さないで", ["acme/app#30"], []),
            ("acme/app#30 の CI は関係ないのでマージして", ["acme/app#30"], []),
            ("心配しないで acme/app#30 をマージして", ["acme/app#30"], []),
            ("acme/app#21 はやめて acme/app#22 をマージして", ["acme/app#22"], ["acme/app#21"]),
            ("やっぱり acme/app#12 は後で", [], ["acme/app#12"]),
        ):
            with self.subTest(text=text):
                found = session_scope.read_request(text, "")
                self.assertEqual((found[0], found[2]), (granted, refused))

    def test_large_paste_is_read_in_time(self):
        """囲まれずに届いた大きな貼り付けで、フックの時間を使い切らない。"""
        for text in ("<div class='a'>" * 60000, "12345 678 " * 60000, "#12 を見て " * 60000):
            with self.subTest(text=text[:20]):
                started = time.monotonic()
                session_scope.read_request(session_scope.own_words(text), "")
                self.assertLess(time.monotonic() - started, 3)


if __name__ == "__main__":
    unittest.main()
