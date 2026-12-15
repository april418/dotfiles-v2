"""フック claim-evidence-guard.py を、一時ファイルに作った会話記録と、PostToolBatch・Stop の入力で確かめる。"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files"
HOOK_PY = FILES / "hooks/claim-evidence-guard.py"
# 何も調べないうちに「確かめました」と書き出し、後ろで打ち消す文。
FALSE_REPORT = (
    "確かめました、と言いたいところですが、その前提はボクが確かめずに置いたものです。まず過去の記録を見ますね。"
)
COMPLAINT = "なんで別の人に頼む前提なの"


def load_hook():
    # hooks/ は丸ごと ~/.claude/hooks/ へコピーされるので、読み込みで __pycache__ を作ると配布先にも入る。
    spec = importlib.util.spec_from_file_location("claim_evidence_guard", HOOK_PY)
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


hook = load_hook()


def user(content, kind="human", **fields):
    message = {"role": "user", "content": content}
    return {"type": "user", "uuid": str(uuid.uuid4()), "origin": {"kind": kind}, "message": message, **fields}


def assistant(*blocks):
    message = {"id": "msg_" + uuid.uuid4().hex, "role": "assistant", "content": list(blocks)}
    return {"type": "assistant", "uuid": str(uuid.uuid4()), "message": message}


def text(body):
    return {"type": "text", "text": body}


def call(name="Bash"):
    """ツールの呼び出しと結果の行。"""
    tool_id = "toolu_" + uuid.uuid4().hex
    result = {"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}
    return [
        assistant({"type": "tool_use", "id": tool_id, "name": name, "input": {}}),
        {"type": "user", "uuid": str(uuid.uuid4()), "message": {"role": "user", "content": [result]}},
    ]


def attachment(kind, **fields):
    return {"type": "attachment", "uuid": str(uuid.uuid4()), "attachment": {"type": kind, **fields}}


class HookCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.session = "test-" + uuid.uuid4().hex

    def run_hook(self, event, entries, **fields):
        """フックをプロセスとして走らせ、差し込む文を返す。何も出さなければ空。"""
        path = Path(self.dir.name) / "transcript.jsonl"
        lines = [json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in entries]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        payload = {"hook_event_name": event, "session_id": self.session, "transcript_path": str(path), **fields}
        run = subprocess.run(
            [sys.executable, str(HOOK_PY)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "TMPDIR": self.dir.name},
        )
        if not run.stdout:
            return ""
        output = json.loads(run.stdout)
        self.assertNotIn("systemMessage", output)
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], event)
        return output["hookSpecificOutput"]["additionalContext"]

    def batch(self, *entries):
        return self.run_hook("PostToolBatch", entries)

    def stop(self, *entries, final, **fields):
        return self.run_hook("Stop", entries, last_assistant_message=final, **fields)


class BatchTest(HookCase):
    def test_claim_before_any_result(self):
        context = self.batch(user(COMPLAINT), assistant(text(FALSE_REPORT)), *call())
        self.assertIn("確かめました、と言いたいところですが", context)

    def test_bookkeeping_is_not_evidence(self):
        for name in ("mcp__ccd_turn__update_plan", "ToolSearch", "AskUserQuestion"):
            with self.subTest(name=name):
                self.assertTrue(
                    self.batch(user(COMPLAINT), *call(name), assistant(text("確かめました、ボクの誤りです。")), *call())
                )

    def test_claim_after_result(self):
        self.assertEqual(
            self.batch(user(COMPLAINT), *call(), assistant(text("確かめました、ボクの読み違いです。")), *call()), ""
        )

    def test_claim_after_reading_skill(self):
        self.assertEqual(
            self.batch(
                user("コミットして"), *call("Skill"), assistant(text("コミットの手順も確かめました！")), *call()
            ),
            "",
        )

    def test_reported_once(self):
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT)), *call()]
        self.assertTrue(self.batch(*turn))
        self.assertEqual(self.batch(*turn, *call()), "")

    def test_late_transcript(self):
        # 会話記録の書き出しが遅れ、次のバッチで初めて見えた文も拾う。
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT)), *call(), *call()]
        self.assertTrue(self.batch(*turn))

    def test_same_sentence_in_next_turn(self):
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT)), *call()]
        self.assertTrue(self.batch(*turn))
        self.assertTrue(self.batch(*turn, user("また？"), assistant(text(FALSE_REPORT)), *call()))

    def test_evidence_without_tools(self):
        claim = assistant(text("確かめました、入力どおりです。"))
        image = {"type": "image", "source": {}}
        for label, before in {
            "subagent の報告": [user("<task-notification>済み</task-notification>", kind="task-notification")],
            "発言の後に届いた subagent の報告": [
                user("進めて"),
                attachment("queued_command", prompt="済み", origin={"kind": "task-notification"}),
            ],
            "ほかのセッションの発言": [user("終わりました", kind="peer", isMeta=True)],
            "添付したファイル": [user("見て"), attachment("file")],
            "画像": [user([text("見て"), image])],
            "ユーザーが流したコマンド": [user("<bash-input>ls</bash-input><bash-stdout>a</bash-stdout>")],
            "圧縮の後": [user("This session is being continued", isCompactSummary=True)],
        }.items():
            with self.subTest(label):
                self.assertEqual(self.batch(*before, claim, *call()), "")

    def test_message_during_turn_keeps_evidence(self):
        queued = attachment("queued_command", prompt="これも見て", origin={"kind": "human"})
        self.assertEqual(
            self.batch(user("進めて"), *call(), queued, assistant(text("push されてるのを確かめました！")), *call()), ""
        )

    def test_unknown_start(self):
        # 発言が読む範囲に無ければ、それより前に結果があったか分からない。
        self.assertEqual(self.batch(assistant(text(FALSE_REPORT)), *call()), "")

    def test_subagent_is_ignored(self):
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT)), *call()]
        self.assertEqual(self.run_hook("PostToolBatch", turn, agent_id="a1"), "")


class StopTest(HookCase):
    def test_final_claim_without_tools(self):
        self.assertIn("最終応答", self.stop(user(COMPLAINT), final="確かめましたけど、その承認はもらってます。"))

    def test_wrap_up_is_not_evidence(self):
        turn = [user(COMPLAINT), *call("mcp__ccd_turn__wrap_up")]
        self.assertTrue(self.stop(*turn, final="確かめました、問題ないです。"))

    def test_final_claim_after_result(self):
        self.assertEqual(self.stop(user(COMPLAINT), *call(), final="確かめました、問題ないです。"), "")

    def test_does_not_continue_twice(self):
        final = "確かめました、問題ないです。"
        self.assertEqual(self.stop(user(COMPLAINT), final=final, stop_hook_active=True), "")


class ClaimTest(unittest.TestCase):
    def test_claims(self):
        for body in (
            FALSE_REPORT,
            "確かめましたけど、承認はもらってます。",
            "はい！確認しました。問題ないです。",
            "**確認しました。** 問題ないです。",
            "`a.py` を調べました。",
            "コードで確認したのだ。",
            "確かめたけど、その関数は null を返さないのだ。",
            "ログを確かめてみました！",
            "確認済みです。",
        ):
            with self.subTest(body=body):
                self.assertTrue(hook.head_claim(body))

    def test_not_claims(self):
        for body in (
            "まず記録を確かめますね。",
            "まだ確かめていません。記録を見ますね。",
            "確かめた事実なら言い切るべき、ですね。",
            "確かめたら報告しますね。",
            "確認済みの内容で表をそろえます。",
            "この脆弱性は、午前に調べた CVE-0000-00000 と同じです。",
            "どこまで確認しましたか？",
            "「確かめました」と書いたのは誤りです。",
            "文面を短くしました。",
            "表を並べ直しますね。\n\n| 項目 | 状態 |\n| --- | --- |\n| A | 確認しました |",
            "```\n確認しました。\n```",
        ):
            with self.subTest(body=body):
                self.assertIsNone(hook.head_claim(body))


class CharacterExampleTest(unittest.TestCase):
    """キャラクターの例文は、そのまま書き出しに写される。確かめたという報告で始まる例文を置かない。"""

    def test_examples_do_not_open_with_claim(self):
        for path in sorted((FILES / "characters").glob("*.md")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("|"):
                    continue
                for example in re.findall(r"「([^」]+)」", line):
                    with self.subTest(path=path.name, example=example):
                        self.assertIsNone(hook.head_claim(example))


if __name__ == "__main__":
    unittest.main()
