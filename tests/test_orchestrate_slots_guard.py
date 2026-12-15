"""フック orchestrate-slots-guard.py を、一時ファイルに作った会話記録と、Stop・PostToolBatch・UserPromptSubmit の入力で確かめる。

GitHub には繋がず、PATH の先頭に置いた偽の gh が、PR の状態を書いた JSON を読んで GraphQL の応答を返す。
"""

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

FAKE_GH = """#!{python}
import json, os, re, sys
here = os.path.dirname(os.path.abspath(__file__))
query = sys.argv[-1]
with open(os.path.join(here, "calls"), "a") as f:
    f.write(query + "\\n")
with open(os.path.join(here, "states.json")) as f:
    states = json.load(f)
if states is None:
    sys.exit("error connecting to api.github.com")
found = re.findall(r'(\\w+): repository\\(owner: "([^"]+)", name: "([^"]+)"\\) {{ pullRequest\\(number: (\\d+)\\)', query)
data = {{}}
for alias, owner, repo, number in found:
    state = states.get(f"{{owner}}/{{repo}}#{{number}}")
    data[alias] = state and {{"pullRequest": {{"state": state.replace("DRAFT", "OPEN"), "isDraft": state == "DRAFT"}}}}
print(json.dumps({{"data": data}}))
sys.exit(None in data.values())
"""
# gh pr create が URL の後に出す案内。URL が行の途中にある。
HINT = "hint: to wait for this pull request, run:\n    gh event listen --resource {url} --event closed"


def url(pr):
    return f"https://github.com/{pr.replace('#', '/pull/')}"


def user(content):
    message = {"role": "user", "content": content}
    return {"type": "user", "isSidechain": False, "origin": {"kind": "human"}, "message": message}


def bash(command):
    block = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "isSidechain": False, "message": {"role": "assistant", "content": [block]}}


def queued(text, kind="human"):
    """作業の途中に届いた発言の行。"""
    attachment = {"type": "queued_command", "prompt": text, "commandMode": "prompt", "origin": {"kind": kind}}
    return {"type": "attachment", "isSidechain": False, "attachment": attachment}


def result(text, tool_use_id="toolu_1"):
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}
    return {"type": "user", "isSidechain": False, "message": {"role": "user", "content": [block]}}


def created(*prs, command="gh pr create --fill"):
    """1 回の Bash で PR を作った呼び出しと結果の行。"""
    return bash(command), result("\n".join(f"{url(pr)}\n{HINT.format(url=url(pr))}" for pr in prs))


def agents(*ids, status="running"):
    return [{"id": i, "type": "subagent", "status": status, "description": "", "agent_type": "claude"} for i in ids]


class SlotsGuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.transcript = Path(self.dir.name) / "transcript.jsonl"
        self.transcript.touch()
        self.bin = Path(self.dir.name) / "bin"
        self.bin.mkdir()
        gh = self.bin / "gh"
        gh.write_text(FAKE_GH.format(python=sys.executable), encoding="utf-8")
        gh.chmod(0o755)
        self.github({})

    def github(self, states):
        """GitHub が返す PR の状態。None なら gh が失敗する。"""
        (self.bin / "states.json").write_text(json.dumps(states), encoding="utf-8")

    def gh_calls(self):
        calls = self.bin / "calls"
        return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []

    def add(self, *entries):
        with self.transcript.open("a", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")

    def stop(self, tasks=(), **extra):
        return self.run_hook("Stop", **{"stop_hook_active": False, "background_tasks": list(tasks), **extra})

    def batch(self, **extra):
        return self.run_hook("PostToolBatch", **extra)

    def prompt(self, text):
        return self.run_hook("UserPromptSubmit", prompt=text)

    def run_hook(self, event, **extra):
        payload = {
            "session_id": "s1",
            "transcript_path": str(self.transcript),
            "cwd": "/work/app",
            "hook_event_name": event,
            **extra,
        }
        result = subprocess.run(
            [sys.executable, str(HOOK_PY)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
            env={
                **os.environ,
                "TMPDIR": self.dir.name,
                "HOME": self.dir.name,
                "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            },
        )
        return json.loads(result.stdout) if result.stdout else {}

    def context(self, output):
        return output.get("hookSpecificOutput", {}).get("additionalContext", "")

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

    def test_open_pull_request_comes_before_the_next_task(self):
        """PR を作ったまま残し、新しい着手を勧めて終わるターン。"""
        self.add(user(CALL), *created("acme/a#1", "acme/b#2", "acme/c#3"))
        self.add(bash("for p in a:1 c:3; do gh pr merge ${p#*:} --repo acme/${p%:*} --merge; done"), result("ok"))
        self.github({"acme/a#1": "MERGED", "acme/b#2": "OPEN", "acme/c#3": "MERGED"})
        context = self.context(self.stop(last_assistant_message="次の候補は acme/d の 9 です。着手していいですか？"))
        self.assertIn(url("acme/b#2"), context)
        self.assertNotIn(url("acme/a#1"), context)
        self.assertNotIn(url("acme/c#3"), context)
        self.assertIn("期限を書かずに待つよう勧めていた PR だけは", context)
        self.assertLess(context.index(url("acme/b#2")), context.index("空きを埋める"))

    def test_buried_pull_request_is_raised_in_the_same_state(self):
        """枠の点検が済んだ状態でも、PR より先に新しい着手を勧める応答は続けさせる。"""
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assert_checked(self.stop(), 0)
        for reply in ("9 に着手していいですか？", "9 に着手していいですか？ほかに acme/b#2 が残っています。"):
            for tasks in ((), agents("a", "b", "c")):
                with self.subTest(reply=reply, tasks=len(tasks)):
                    self.stop(tasks, stop_hook_active=True)
                    context = self.context(self.stop(tasks, last_assistant_message=reply))
                    self.assertIn(url("acme/b#2"), context)
                    self.assertNotIn("空きを埋める", context)

    def test_reply_that_names_the_pull_request_first_passes(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assert_checked(self.stop(), 0)
        replies = (
            "acme/b#2 をマージしていいですか？その後は 9 に着手します。",
            f"残りは {url('acme/b#2')} です。次の候補は 9 です。",
            "残りの#2 をマージしていいですか？その後 9 に着手していいですか？",
            "PR#2 と PR 3 のマージ待ちです。9 に着手していいですか？",
            "デプロイが終わりました。",
            "実行役が 12 に着手しました。b#2 はマージの承認待ちです。",
            "着手の目印を外しました。",
            "次の候補はありません。",
            # 差し込む文が求める、変わっていない返事待ちの書き方。
            "マージ待ち: b#2（未回答）。\n次の候補: 9。着手していいですか？",
        )
        for reply in replies:
            with self.subTest(reply=reply):
                self.assertEqual(self.stop(last_assistant_message=reply), {})

    def test_similar_number_is_not_the_pull_request(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        for reply in ("acme/b#21 の次は 9 に着手していいですか？", "acme/a#2 の次は 9 に着手していいですか？"):
            with self.subTest(reply=reply):
                self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message=reply)))

    def test_continued_turn_does_not_list_pull_requests(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.stop(stop_hook_active=True, last_assistant_message="9 に着手していいですか？"), {})

    def test_pull_request_created_in_a_continued_turn_is_raised_once(self):
        self.add(user(CALL))
        self.github({"acme/b#2": "OPEN", "acme/b#3": "OPEN"})
        self.assert_checked(self.stop(), 0)
        self.add(*created("acme/b#2"))
        self.assertEqual(self.stop(stop_hook_active=True, last_assistant_message="出しました。"), {})
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message="はい、そうです。")))
        self.assertEqual(self.stop(last_assistant_message="はい、そうです。"), {})
        # 最終応答が自分から挙げた PR は、差し込まない。
        self.add(*created("acme/b#3"))
        self.assertEqual(self.stop(last_assistant_message="b#3 を作りました。マージしていいですか？"), {})
        self.assertEqual(self.stop(last_assistant_message="はい、そうです。"), {})

    def test_naming_every_listed_pull_request_passes(self):
        self.add(user(CALL), *created(*(f"acme/b#{n}" for n in range(1, 13))))
        self.github({f"acme/b#{n}": "OPEN" for n in range(1, 13)})
        context = self.context(self.stop())
        self.assertIn("12 本", context)
        self.assertIn("ほか 2 本", context)
        listed = "、".join(f"b#{n}" for n in range(3, 13))
        self.assertEqual(self.stop(last_assistant_message=f"マージ待ち: {listed}。9 に着手していいですか？"), {})

    def test_final_reply_keeps_answers_without_copying_old_questions(self):
        self.add(user(CALL))
        self.assertIn("説明を写し直さずに", self.context(self.stop()))

    def test_merged_pull_request_is_not_asked_again(self):
        self.add(user(CALL), *created("acme/a#1", "acme/b#2"))
        self.github({"acme/a#1": "MERGED", "acme/b#2": "CLOSED"})
        context = self.context(self.stop())
        self.assertIn("空きを埋める", context)
        self.assertNotIn("/pull/", context)
        # 閉じた PR は開き直せるので、聞き直す。
        self.github({"acme/b#2": "OPEN"})
        context = self.context(self.stop(last_assistant_message="9 に着手していいですか？"))
        self.assertIn(url("acme/b#2"), context)
        self.assertNotIn('"a"', self.gh_calls()[-1])

    def test_github_is_not_asked_when_nothing_new_can_be_listed(self):
        """閉じた PR と、一覧に入りきらない PR が残っていても、ふつうのターンの終わりでは聞かない。"""
        self.add(user(CALL), *created(*(f"acme/b#{n}" for n in range(1, 13))))
        self.github({"acme/b#1": "CLOSED", **{f"acme/b#{n}": "OPEN" for n in range(2, 13)}})
        self.assert_checked(self.stop(), 0)
        calls = len(self.gh_calls())
        for _ in range(2):
            self.assertEqual(self.stop(last_assistant_message="デプロイが終わりました。"), {})
        self.assertEqual(len(self.gh_calls()), calls)

    def test_github_failure_lists_pull_requests_as_unverified(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github(None)
        output = self.stop()
        self.assertIn(url("acme/b#2"), self.context(output))
        self.assertIn("確かめられなかった", self.context(output))
        self.assert_checked(output, 0)
        (self.bin / "gh").write_text("#!/nonexistent\n", encoding="utf-8")
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message="9 に着手していいですか？")))

    def test_unreadable_repository_does_not_hide_the_others(self):
        self.add(user(CALL), *created("acme/a#1", "acme/b#2", "acme/gone#3"))
        self.github({"acme/a#1": "MERGED", "acme/b#2": "OPEN"})
        context = self.context(self.stop())
        self.assertNotIn(url("acme/a#1"), context)
        self.assertIn(url("acme/b#2"), context)
        self.assertIn(f"{url('acme/gone#3')}（状態を確かめられなかった）", context)

    def test_draft_is_still_open(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "DRAFT"})
        self.assertIn(f"{url('acme/b#2')}（下書き）", self.context(self.stop()))

    def test_only_own_pull_requests_are_listed(self):
        pasted = "\n".join(json.dumps(entry) for entry in created("acme/pasted#1"))
        self.add(user(CALL), user(f"この記録を見て:\n{pasted}"), result(pasted, "toolu_9"))
        self.add(*({**entry, "isSidechain": True} for entry in created("acme/side#2")))
        self.add(bash("gh pr view 3 --repo acme/viewed"), result(url("acme/viewed#3")))
        context = self.context(self.stop())
        self.assertIn("空きを埋める", context)
        self.assertNotIn("/pull/", context)
        self.assertEqual(self.gh_calls(), [])

    def test_pull_request_output_is_read_after_the_call(self):
        call, output = created("acme/b#2", command="gh -R acme/b pr create --fill")
        self.add(user(CALL), call)
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.batch(), {})
        self.add(output)
        self.assertIn(url("acme/b#2"), self.context(self.stop()))

    def test_truncated_output_is_read_from_the_full_record(self):
        call, output = created("acme/b#2")
        output["toolUseResult"] = {"stdout": output["message"]["content"][0]["content"]}
        output["message"]["content"][0]["content"] = "<persisted-output>\nOutput too large"
        self.add(user(CALL), call, output)
        self.github({"acme/b#2": "OPEN"})
        self.assertIn(url("acme/b#2"), self.context(self.stop()))

    def test_question_about_leftovers_points_to_own_records(self):
        ledger = Path(self.dir.name) / ".claude/session-state/-work-app.md"
        ledger.parent.mkdir(parents=True)
        ledger.touch()
        self.add(user("PR を作って"), *created("acme/a#1", "acme/b#2"))
        self.github({"acme/a#1": "MERGED", "acme/b#2": "OPEN"})
        for text in (
            "途中のもの放置してない？",
            "中途半端なままでPR残してない？",
            "残っているものは？",
            "A の件どうなった？",
        ):
            with self.subTest(text=text):
                context = self.context(self.prompt(text))
                self.assertIn(url("acme/b#2"), context)
                self.assertNotIn(url("acme/a#1"), context)
                self.assertIn(str(ledger), context)

    def test_question_during_the_work_is_answered_at_the_next_batch(self):
        self.add(user(CALL), *created("acme/b#2"), queued("中途半端なままでPR残してない？"))
        self.github({"acme/b#2": "OPEN"})
        output = self.batch()
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PostToolBatch")
        self.assertIn(url("acme/b#2"), self.context(output))
        self.assertEqual(self.batch(), {})

    def test_question_during_the_last_batch_is_answered_at_the_end(self):
        self.add(user("PR を作って"), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.batch(), {})
        self.add(queued("途中のもの放置してない？"))
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message="終わりました。")))
        self.assertEqual(self.stop(last_assistant_message="終わりました。"), {})
        self.add(queued("途中のもの放置してない？"))
        self.assertEqual(self.stop(last_assistant_message="acme/b#2 のマージが残っています。"), {})

    def test_question_in_a_continued_turn_is_kept_for_the_next_stop(self):
        self.add(user("PR を作って"), *created("acme/b#2"), queued("途中のもの放置してない？"))
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.stop(stop_hook_active=True), {})
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message="終わりました。")))

    def test_question_from_an_earlier_turn_is_dropped(self):
        self.add(user("PR を作って"), *created("acme/b#2"), queued("途中のもの放置してない？"), user("ありがとう"))
        self.assertEqual(self.batch(), {})

    def test_words_about_leftovers_do_not_hide_the_order(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assert_checked(self.stop(), 0)
        self.add(queued("途中で失敗したら教えて"))
        reply = "9 に着手していいですか？ほかに b#2 が残っています。"
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message=reply)))

    def test_ledger_is_found_after_the_directory_changed(self):
        project = Path(self.dir.name) / "-work-first"
        project.mkdir()
        self.transcript = project / "transcript.jsonl"
        ledger = Path(self.dir.name) / ".claude/session-state/-work-first.md"
        ledger.parent.mkdir(parents=True)
        ledger.touch()
        self.add(user(CALL))
        self.assertIn(str(ledger), self.context(self.prompt("残件ある？")))

    def test_state_of_the_former_script_is_read_again(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        (state,) = Path(self.dir.name).glob("claude-orchestrate-slots-guard-*/s1.json")
        saved = json.loads(state.read_text(encoding="utf-8"))
        former = {key: saved[key] for key in ("offset", "calls", "progress", "checked")}
        state.write_text(json.dumps(former), encoding="utf-8")
        self.assertIn(url("acme/b#2"), self.context(self.prompt("途中のもの放置してない？")))

    def test_pull_requests_survive_a_rewritten_transcript(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        self.transcript.write_text("", encoding="utf-8")
        self.add(user(CALL))
        self.assertIn(url("acme/b#2"), self.context(self.prompt("途中のもの放置してない？")))

    def test_other_prompts_are_left_alone(self):
        self.add(user(CALL), *created("acme/b#2"))
        prompts = (
            "87 を PR まで",
            "Another Claude session sent a message: 途中で止まりました",
            "<task-notification>\n<summary>作業の途中で止まった</summary>\n</task-notification>",
            'これを読んで <pasted_content id="1">途中で放置</pasted_content id="1">',
        )
        for text in prompts:
            with self.subTest(text=text):
                self.assertEqual(self.prompt(text), {})
        self.add(queued("途中で放置した作業がある", kind="peer"))
        self.assertEqual(self.batch(), {})

    def test_question_in_a_session_without_work_is_left_alone(self):
        self.assertEqual(self.prompt("途中のもの放置してない？"), {})

    def test_subagent_batch_is_left_alone(self):
        self.add(user(CALL), *created("acme/b#2"), queued("途中のもの放置してない？"))
        self.assertEqual(self.batch(agent_id="a1"), {})

    def test_broken_input_does_not_stop_the_turn(self):
        self.add(user(CALL), *created("acme/b#2"))
        self.assertIn("systemMessage", self.stop(transcript_path=self.dir.name))
        self.assertEqual(self.batch(transcript_path=self.dir.name), {})
        self.assertIn(
            "systemMessage", self.run_hook("UserPromptSubmit", prompt="途中？", transcript_path=self.dir.name)
        )


if __name__ == "__main__":
    unittest.main()
