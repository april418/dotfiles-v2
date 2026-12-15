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
COMPLAINT = "それ、何を見て言ってるの"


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


def call(name="Bash", content="ok"):
    """ツールの呼び出しと結果の行。"""
    tool_id = "toolu_" + uuid.uuid4().hex
    result = {"type": "tool_result", "tool_use_id": tool_id, "content": content}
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
        for name in sorted(hook.NOT_EVIDENCE_TOOLS):
            with self.subTest(name=name):
                self.assertTrue(
                    self.batch(user(COMPLAINT), *call(name), assistant(text("確かめました、ボクの誤りです。")), *call())
                )

    def test_claim_after_result(self):
        self.assertEqual(
            self.batch(user(COMPLAINT), *call(), assistant(text("確かめました、ボクの読み違いです。")), *call()), ""
        )

    def test_started_subagent_is_not_evidence(self):
        started = call("Agent", [text("Async agent launched successfully. agentId: a1")])
        claim = assistant(text("確かめました、ボクの誤りです。"))
        self.assertTrue(self.batch(user(COMPLAINT), *started, claim, *call()))
        self.assertEqual(self.batch(user(COMPLAINT), *call("Agent", [text("調べた結果")]), claim, *call()), "")

    def test_names_every_claim(self):
        claims = [assistant(text("確かめました、A です。")), assistant(text("確認しました。B です。"))]
        context = self.batch(user(COMPLAINT), *claims, *call())
        self.assertIn("確かめました、A です。", context)
        self.assertIn("確認しました。", context)

    def test_other_rows_are_not_the_reply(self):
        synthetic = assistant(text(FALSE_REPORT))
        synthetic["message"]["model"] = "<synthetic>"
        sidechain = {**assistant(text(FALSE_REPORT)), "isSidechain": True}
        self.assertEqual(self.batch(user(COMPLAINT), synthetic, sidechain, *call()), "")

    def test_rows_that_do_not_start_turn(self):
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT))]
        for label, row in {
            "差し込まれた文": user("<system-reminder>x</system-reminder>", isMeta=True),
            "中断": user([text("[Request interrupted by user for tool use]")]),
        }.items():
            with self.subTest(label):
                self.session = "test-" + uuid.uuid4().hex
                self.assertTrue(self.batch(*turn, row, *call()))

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
            "途中の発言の画像": [
                user("進めて"),
                attachment("queued_command", prompt=[text("見て"), image], origin={"kind": "human"}),
            ],
            "サーバー側のツール": [user("見て"), assistant({"type": "web_search_tool_result", "content": []})],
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

    def test_claim_hidden_from_last_batch(self):
        # バッチの時点で一文がまだ書き出されておらず、次のバッチが無いターン。
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT)), *call()]
        self.assertEqual(self.batch(turn[0]), "")
        self.assertTrue(self.stop(*turn, final="設定の既定は true でした。"))
        self.assertEqual(self.stop(*turn, final="設定の既定は true でした。"), "")

    def test_claim_already_corrected_in_turn(self):
        turn = [user(COMPLAINT), assistant(text(FALSE_REPORT)), *call()]
        self.assertTrue(self.batch(*turn))
        self.assertEqual(self.stop(*turn, final="あの時点では確かめていませんでした。"), "")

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
            "確かめました……が、違いました。",
            "確かめましたよー！",
            "確認しましたので、次に進みます。",
            "確認しました: 3 件とも同じです。",
            "確認しました（3 件）。",
            "確認が取れました。",
            "確認完了です！",
            "確認いたしました。",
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
            "回答、確認しました！A 案で進めますね。",
            "マスターが確認したところ、動いたんですね。",
            "さっき確かめました、と書いたのは誤りでした。",
            "表を並べ直しますね。\n\n| 項目 | 状態 |\n| --- | --- |\n| A | 確認しました |",
            "```\n確認しました。\n```",
        ):
            with self.subTest(body=body):
                self.assertIsNone(hook.head_claim(body))


class RegistrationTest(unittest.TestCase):
    def test_registered(self):
        hooks = json.loads((FILES / "settings.json").read_text(encoding="utf-8"))["hooks"]
        for event in ("PostToolBatch", "Stop"):
            with self.subTest(event=event):
                commands = [h["command"] for group in hooks[event] for h in group["hooks"]]
                self.assertIn(f"python3 $HOME/.claude/hooks/{HOOK_PY.name}", commands)


class FailureTest(HookCase):
    def test_failure_is_reported_once(self):
        payload = {"hook_event_name": "Stop", "session_id": self.session, "transcript_path": self.dir.name + "/t"}
        # origin が想定と違う形なら、判定の途中で落ちる。
        broken = {"type": "user", "origin": "human", "message": {"role": "user", "content": "x"}}
        Path(payload["transcript_path"]).write_text(json.dumps(broken), encoding="utf-8")
        outputs = [
            subprocess.run(
                [sys.executable, str(HOOK_PY)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                check=True,
                env={**os.environ, "TMPDIR": self.dir.name},
            ).stdout
            for _ in range(2)
        ]
        self.assertIn("claim-evidence-guard が失敗した", json.loads(outputs[0])["systemMessage"])
        self.assertEqual(outputs[1], "")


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
