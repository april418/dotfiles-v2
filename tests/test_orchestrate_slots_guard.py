"""フック orchestrate-slots-guard.py を、一時ファイルに作った会話記録と、Stop・PostToolBatch・UserPromptSubmit の入力で確かめる。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from orchestrate_hooks import (
    CALL,
    HookTest,
    agents,
    answered,
    bash,
    claimed,
    created,
    opened,
    queued,
    result,
    tool,
    url,
    user,
    working,
)

# 着手の目印を付けて進めている、担当の Issue。
TASKS = ("acme/app#7", "acme/app#8", "acme/app#9")
WORK = (user(CALL), *(entry for task in TASKS for entry in claimed(task)))


class SlotsGuardTest(HookTest):
    hook = "orchestrate-slots-guard.py"

    def github(self, states):
        super().github(None if states is None else {**{task: working() for task in TASKS}, **states})

    def stop(self, tasks=(), **extra):
        return self.run_hook("Stop", **{"stop_hook_active": False, "background_tasks": list(tasks), **extra})

    def batch(self, **extra):
        return self.run_hook("PostToolBatch", **extra)

    def prompt(self, text):
        return self.run_hook("UserPromptSubmit", prompt=text)

    def run_hook(self, event, **extra):
        done = self.run_process(event, **extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout else {}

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
        self.add(*WORK)
        self.assert_checked(self.stop(agents("a")), 1)

    def test_enough_running_tracks_pass(self):
        self.add(*WORK)
        self.assertEqual(self.stop(agents("a", "b", "c")), {})

    def test_only_running_subagents_are_counted(self):
        self.add(*WORK)
        tasks = [*agents("a"), *agents("b", "c", status="completed"), {"id": "d", "type": "shell", "status": "running"}]
        self.assert_checked(self.stop(tasks), 1)

    def test_same_state_is_checked_once(self):
        self.add(*WORK)
        self.assert_checked(self.stop(agents("a")), 1)
        self.add(user("これは何？"))
        self.assertEqual(self.stop(agents("a")), {})

    def test_finished_track_is_checked_again(self):
        self.add(*WORK)
        self.assert_checked(self.stop(agents("a", "b")), 2)
        self.assert_checked(self.stop(agents("b")), 1)

    def test_merge_and_close_free_dependents(self):
        self.add(*WORK)
        self.assert_checked(self.stop(), 0)
        for command in ("gh pr merge 98 --merge", "gh -R o/r pr merge 98", "gh issue close 78"):
            self.add(bash(command))
            self.assert_checked(self.stop(), 0)
        self.add(bash("gh pr view 98"))
        self.assertEqual(self.stop(), {})

    def test_second_call_is_checked_again(self):
        self.add(*WORK)
        self.assert_checked(self.stop(), 0)
        self.add(*WORK)
        self.assert_checked(self.stop(), 0)

    def test_continued_turn_is_not_continued_again(self):
        self.add(*WORK)
        self.assert_checked(self.stop(), 0)
        self.assertEqual(self.stop(agents("a"), stop_hook_active=True), {})
        self.assertEqual(self.stop(agents("a")), {})

    def test_track_started_by_the_check_is_checked_when_it_ends(self):
        for before, started in ((), "a"), ((), "abc"), ("a", "ab"):
            with self.subTest(before=before, started=started):
                self.add(*WORK)
                self.assert_checked(self.stop(agents(*before)), len(before))
                self.assertEqual(self.stop(agents(*started), stop_hook_active=True), {})
                self.assert_checked(self.stop(agents(*before)), len(before))

    def test_go_ahead_is_checked_again(self):
        self.add(*WORK)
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
        self.add(*WORK)
        self.assert_checked(self.stop(), 0)
        self.add({**user("Another Claude session sent a message: 続けて進めてよい"), "origin": {"kind": "peer"}})
        self.add(user([{"type": "tool_result", "tool_use_id": "toolu_1", "content": "続けて"}]))
        self.assertEqual(self.stop(), {})

    def test_subagent_is_left_alone(self):
        self.add(*WORK)
        self.assertEqual(self.stop(agent_id="a1"), {})

    def test_partial_line_is_read_on_the_next_stop(self):
        self.add(*WORK[1:])
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps(user(CALL), separators=(",", ":")))
        self.assertEqual(self.stop(), {})
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write("\n")
        self.assert_checked(self.stop(), 0)

    def test_unreadable_task_list_is_reported_once(self):
        self.add(*WORK)
        self.assertIn("systemMessage", self.stop(background_tasks=None))
        self.assertEqual(self.stop(background_tasks=None), {})

    def test_open_pull_request_comes_before_the_next_task(self):
        """PR を作ったまま残し、新しい着手を勧めて終わるターン。"""
        self.add(*WORK, *created("acme/a#1", "acme/b#2", "acme/c#3"))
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
        self.add(*WORK, *created("acme/b#2"))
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
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assert_checked(self.stop(), 0)
        replies = (
            "acme/b#2 をマージしていいですか？その後は 9 に着手します。",
            f"残りは {url('acme/b#2')} です。次の候補は 9 です。",
            "残りの#2 をマージしていいですか？その後 9 に着手していいですか？",
            "PR#2 と PR 3 のマージ待ちです。9 に着手していいですか？",
            "デプロイが終わりました。",
            "実行役が 12 に着手しました。b#2 はマージの承認待ちです。マージしていいですか？",
            "着手の目印を外しました。",
            "次の候補はありません。",
            # 差し込む文が求める、変わっていない返事待ちの書き方。
            "マージ待ち: b#2（未回答）。\n次の候補: 9。着手していいですか？",
        )
        for reply in replies:
            with self.subTest(reply=reply):
                self.assertEqual(self.stop(last_assistant_message=reply), {})

    def test_similar_number_is_not_the_pull_request(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        for reply in ("acme/b#24 の次は 9 に着手していいですか？", "acme/a#2 の次は 9 に着手していいですか？"):
            with self.subTest(reply=reply):
                self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message=reply)))

    def test_continued_turn_does_not_list_pull_requests(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.stop(stop_hook_active=True, last_assistant_message="9 に着手していいですか？"), {})

    def test_pull_request_created_in_a_continued_turn_is_raised_once(self):
        self.add(*WORK)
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
        self.add(*WORK, *created(*(f"acme/b#{n}" for n in range(1, 13))))
        self.github({f"acme/b#{n}": "OPEN" for n in range(1, 13)})
        context = self.context(self.stop())
        self.assertIn("12 本", context)
        self.assertIn("ほか 2 本", context)
        listed = "、".join(f"b#{n}" for n in range(3, 13))
        self.assertEqual(self.stop(last_assistant_message=f"マージ待ち: {listed}。9 に着手していいですか？"), {})

    def test_final_reply_does_not_copy_old_questions(self):
        self.add(*WORK)
        self.assertIn("前の応答で聞いた問いと返事待ちの一覧は、", self.context(self.stop()))

    def test_merged_pull_request_is_not_asked_again(self):
        self.add(*WORK, *created("acme/a#1", "acme/b#2"))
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
        self.add(*WORK, *created(*(f"acme/b#{n}" for n in range(1, 13))))
        self.github({"acme/b#1": "CLOSED", **{f"acme/b#{n}": "OPEN" for n in range(2, 13)}})
        self.assert_checked(self.stop(), 0)
        calls = len(self.gh_calls())
        for _ in range(2):
            self.assertEqual(self.stop(last_assistant_message="デプロイが終わりました。"), {})
        self.assertEqual(len(self.gh_calls()), calls)

    def test_github_failure_lists_pull_requests_as_unverified(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github(None)
        output = self.stop()
        self.assertIn(url("acme/b#2"), self.context(output))
        self.assertIn("確かめられなかった", self.context(output))
        # 担当の残りが分からないときは、埋めるよう促さない。
        self.assertNotIn("空きを埋める", self.context(output))
        (self.bin / "gh").write_text("#!/nonexistent\n", encoding="utf-8")
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message="9 に着手していいですか？")))

    def test_unreadable_repository_does_not_hide_the_others(self):
        self.add(*WORK, *created("acme/a#1", "acme/b#2", "acme/gone#3"))
        self.github({"acme/a#1": "MERGED", "acme/b#2": "OPEN"})
        context = self.context(self.stop())
        self.assertNotIn(url("acme/a#1"), context)
        self.assertIn(url("acme/b#2"), context)
        self.assertIn(f"{url('acme/gone#3')}（状態を確かめられなかった）", context)

    def test_draft_is_still_open(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "DRAFT"})
        self.assertIn(f"{url('acme/b#2')}（下書き）", self.context(self.stop()))

    def test_only_own_pull_requests_are_listed(self):
        pasted = "\n".join(json.dumps(entry) for entry in created("acme/pasted#1"))
        self.add(*WORK, user(f"この記録を見て:\n{pasted}"), result(pasted, "toolu_9"))
        self.add(*({**entry, "isSidechain": True} for entry in created("acme/side#2")))
        self.add(bash("gh pr view 3 --repo acme/viewed"), result(url("acme/viewed#3")))
        context = self.context(self.stop())
        self.assertIn("空きを埋める", context)
        self.assertNotIn("/pull/", context)
        self.assertNotRegex("".join(self.gh_calls()), "pasted|side|viewed")

    def test_pull_request_output_is_read_after_the_call(self):
        call, output = created("acme/b#2", command="gh -R acme/b pr create --fill")
        self.add(*WORK, call)
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.batch(), {})
        self.add(output)
        self.assertIn(url("acme/b#2"), self.context(self.stop()))

    def test_truncated_output_is_read_from_the_full_record(self):
        call, output = created("acme/b#2")
        output["toolUseResult"] = {"stdout": output["message"]["content"][0]["content"]}
        output["message"]["content"][0]["content"] = "<persisted-output>\nOutput too large"
        self.add(*WORK, call, output)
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
            "途中のままの PR って残ってない？",
            "残っているものは？",
            "A の件どうなった？",
        ):
            with self.subTest(text=text):
                context = self.context(self.prompt(text))
                self.assertIn(url("acme/b#2"), context)
                self.assertNotIn(url("acme/a#1"), context)
                self.assertIn(str(ledger), context)

    def test_question_during_the_work_is_answered_at_the_next_batch(self):
        self.add(*WORK, *created("acme/b#2"), queued("途中のままの PR って残ってない？"))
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
        self.add(*WORK, *created("acme/b#2"))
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
        self.add(*WORK)
        self.assertIn(str(ledger), self.context(self.prompt("残件ある？")))

    def test_state_of_the_former_script_is_read_again(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        for state in Path(self.dir.name).glob("claude-session-scope-*/s1.s[cl]o*.json"):
            saved = json.loads(state.read_text(encoding="utf-8"))
            saved.popitem()
            state.write_text(json.dumps(saved), encoding="utf-8")
        self.assertIn(url("acme/b#2"), self.context(self.prompt("途中のもの放置してない？")))

    def test_pull_requests_survive_a_rewritten_transcript(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        self.transcript.write_text("", encoding="utf-8")
        self.add(*WORK)
        self.assertIn(url("acme/b#2"), self.context(self.prompt("途中のもの放置してない？")))

    def test_other_prompts_are_left_alone(self):
        self.add(*WORK, *created("acme/b#2"))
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
        self.add(*WORK, *created("acme/b#2"), queued("途中のもの放置してない？"))
        self.assertEqual(self.batch(agent_id="a1"), {})

    def test_broken_input_does_not_stop_the_turn(self):
        self.add(*WORK, *created("acme/b#2"))
        self.assertIn("systemMessage", self.stop(transcript_path=self.dir.name))
        self.assertEqual(self.batch(transcript_path=self.dir.name), {})
        self.assertIn(
            "systemMessage", self.run_hook("UserPromptSubmit", prompt="途中？", transcript_path=self.dir.name)
        )

    def test_idle_slots_without_own_work_are_left_alone(self):
        """枠が空いているだけでは、頼まれていない作業を探させない。"""
        self.add(user(CALL))
        self.assertEqual(self.stop(), {})
        self.add(user("続けて"))
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.gh_calls(), [])

    def test_work_waiting_for_the_user_is_left_alone(self):
        """担当の残りが、どれも返事・依存・確認を待つだけのターン。"""
        self.add(*WORK)
        for notes in (
            ("PR のマージの承認待ち", "確認待ち", "依存待ち"),
            ("済んだ", "判断待ち", "計画に分けて手放した"),
        ):
            with self.subTest(notes=notes):
                self.github({task: working(note) for task, note in zip(TASKS, notes)})
                self.add(user("続けて"))
                self.assertEqual(self.stop(), {})

    def test_only_own_work_is_named(self):
        self.add(*WORK)
        self.github({TASKS[0]: {"state": "CLOSED"}, TASKS[1]: working("確認待ち")})
        context = self.context(self.stop())
        self.assertIn(f"1 件ある: {TASKS[2]}（進行中）", context)
        self.assertNotIn(TASKS[0], context)
        self.assertNotIn(TASKS[1], context)
        self.assertIn("ここに無い作業（バックログ、依存の先、ほかのセッションや人の PR と Issue）は、探さず", context)

    def test_running_tracks_cover_the_rest(self):
        self.add(*WORK)
        self.github({TASKS[0]: working("確認待ち")})
        self.assertEqual(self.stop(agents("a", "b")), {})
        self.assert_checked(self.stop(agents("a")), 1)

    def test_released_issue_is_not_own_work(self):
        self.add(*WORK)
        for task in TASKS:
            self.add(*claimed(task, add="--remove-label"))
        self.assertEqual(self.stop(), {})

    def test_status_of_another_session_is_not_read(self):
        self.add(*WORK)
        self.github({task: working("確認待ち", session="other") for task in TASKS})
        self.assert_checked(self.stop(), 0)

    def test_ordered_issue_is_own_work(self):
        """着手の目印を付ける前でも、ユーザーが頼んだ Issue は残りに数える。"""
        self.add(user(CALL), *answered("どの Issue に着手しますか？", "acme/app#12 に着手", "acme/app#13 に着手"))
        self.github({"acme/app#12": working(session="none"), "acme/app#13": working(session="none")})
        context = self.context(self.stop())
        self.assertIn("acme/app#12（頼まれて、まだ着手していない）", context)
        self.assertNotIn("acme/app#13", context)

    def test_foreign_pull_request_is_withdrawn(self):
        """自分の Issue の依存の先にあるだけの、別の作業の PR のマージを勧めて終わるターン。"""
        self.add(*WORK)
        self.stop()
        self.add(*created("acme/app#30"))
        replies = (
            "残りは、依存の先の PR です。acme/other#24 をマージしていいですか？",
            (
                "acme/app#30 を作りました。\n\n**マージの承認待ち**\n\n| PR | 中身 |\n| --- | --- |\n"
                "| acme/app#30 | 説明を直す |\n| [other#24](https://github.com/acme/other/pull/24) | 依存の更新 |"
            ),
            "acme/app#30 を作りました。acme/other#24 の着手を進めるのがいいかと思います。",
            "acme/other#24 のマージの承認をお願いします。",
            "acme/other#24 をマージしてよければ教えてください。",
            "今できるものが 1 つありました。acme/other#24 のマージです。承認をお願いします。",
            "acme/other#24 が残っています。着手してよければ返事をください。",
            "acme/other#24 を進めましょうか？",
            "acme/other#24 をマージしてもらえれば進められます。",
            "次は acme/other#24 を直すのがおすすめです。",
            "acme/app#7 を進めるため、acme/other#24 をマージしていいですか？",
        )
        for reply in replies:
            with self.subTest(reply=reply):
                context = self.context(self.stop(last_assistant_message=reply))
                self.assertIn("other#24", context)
                self.assertIn("取り下げた", context)
                self.assertNotIn("app#30 を勧めている", context)

    def test_reply_about_own_or_named_work_passes(self):
        self.add(*WORK, *created("acme/app#30"), user("acme/other#22 も見ておいて"))
        self.stop()
        for reply in (
            "acme/app#30 をマージしていいですか？",
            "acme/other#22 をマージしていいですか？",
            # 待っていることの報告と、対象を添えただけの問いは、勧めではない。
            "acme/app#7 は、依存の先の acme/other#24 が入るのを待っています。",
            "acme/other#24 が入ったら、acme/app#30 をマージしていいですか？",
        ):
            with self.subTest(reply=reply):
                self.add(user("acme/app#30 と acme/other#22 はどう？"))
                self.assertNotIn("取り下げた", self.context(self.stop(last_assistant_message=reply)))

    def test_refused_pull_request_is_outside(self):
        self.add(*WORK, user("acme/other#24 を見て"), user("２４は別の人の作業だからマージしないで"))
        self.stop()
        reply = "acme/other#24 をマージしていいですか？"
        self.assertIn("取り下げた", self.context(self.stop(last_assistant_message=reply)))

    def test_backlog_may_be_proposed_when_the_user_asked_for_it(self):
        reply = "バックログを読みました。acme/app#40 に着手していいですか？"
        for asked, outside in ((user("87 はどう？"), True), (user("バックログを全部回して"), False)):
            with self.subTest(outside=outside):
                self.add(*WORK, asked)
                self.stop(stop_hook_active=True)
                self.assertEqual("取り下げた" in self.context(self.stop(last_assistant_message=reply)), outside)

    def test_sub_issue_of_own_work_is_own(self):
        self.add(*WORK)
        self.stop()
        self.github({"acme/app#50": working(parent=TASKS[0])})
        reply = "次は acme/app#50 に着手していいですか？"
        self.assertNotIn("取り下げた", self.context(self.stop(last_assistant_message=reply)))

    def test_unanswered_proposal_is_not_repeated(self):
        """自分で立てた Issue の着手を、返事が来るまで毎回の応答に書くセッション。"""
        self.add(*WORK, *opened("acme/app#12"))
        self.stop()
        reply = (
            "終わりました。\n\n**ほかの返事待ち**\n- acme/app#12 の着手。進めるなら「12 を PR まで」と書いてください。"
        )
        for _ in range(2):
            self.add(user("ありがとう"))
            self.assertEqual(self.stop(last_assistant_message=reply), {})
        context = self.context(self.stop(last_assistant_message=reply))
        self.assertIn("返事の無い勧めをまた並べている: acme/app#12", context)
        # 差し込んで続けたターンの後も、ユーザーが触れるまでは並べさせない。
        self.assertEqual(self.stop(stop_hook_active=True, last_assistant_message="終わりました。"), {})
        self.assertIn("acme/app#12", self.context(self.stop(last_assistant_message=reply)))
        for text in ("12 はどんな作業？", "残りは何がある？"):
            with self.subTest(text=text):
                self.add(user(text))
                self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_declined_proposal_is_not_repeated(self):
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        reply = "acme/b#2 をマージしていいですか？"
        self.add(
            tool("mcp__ccd_turn__wrap_up", {"ask": reply, "actions": [{"label": "2 をマージ"}, {"label": "まだ待つ"}]})
        )
        self.assertEqual(self.stop(last_assistant_message=reply), {})
        self.add(user("まだ待つ"))
        self.assertIn("並べている: acme/b#2", self.context(self.stop(last_assistant_message=reply)))

    def test_silenced_pull_request_is_not_listed_before_a_new_start(self):
        """何度も挙げて返事の無い PR を、新しい着手のたびに並べさせない。"""
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        for _ in range(3):
            self.stop(last_assistant_message="acme/b#2 をマージしていいですか？")
        reply = "acme/app#7 の残りに着手していいですか？acme/b#2 をマージしていいですか？"
        context = self.context(self.stop(last_assistant_message=reply))
        self.assertNotIn(url("acme/b#2"), context)

    def test_waiting_for_the_go_ahead_is_not_pushed(self):
        """着手の確認を聞いて答えを待つターンに、それを今出すよう促さない。"""
        call = CALL.replace("作業を続けて", "acme/app#12 と acme/app#13 を進めて")
        self.github({f"acme/app#{n}": {"state": "OPEN"} for n in (12, 13)})
        self.add(user(call))
        reply = "acme/app#12 と acme/app#13 に着手していいですか？"
        self.assertEqual(self.stop(last_assistant_message=reply), {})
        self.add(user("今日はここまで。止めて"))
        self.assertEqual(self.stop(last_assistant_message="止めました。"), {})
        self.add(user("acme/app#12 は後で"))
        self.assertNotIn("acme/app#12", self.context(self.stop(last_assistant_message="分かりました。")))

    def test_proposal_may_be_repeated_once_after_the_user_resumes(self):
        self.add(*WORK, *opened("acme/app#12"))
        self.stop()
        reply = "acme/app#12 に着手していいですか？"
        self.add(user("説明を直して"))
        for _ in range(2):
            self.stop(last_assistant_message=reply)
        self.assertIn("並べている", self.context(self.stop(last_assistant_message=reply)))
        for text in ("続けて", "聞いて"):
            with self.subTest(text=text):
                self.add(user(text))
                self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))
                # subagent の報告で始まるターンが続いても、促された 1 回を使い回さない。
                self.stop(last_assistant_message=reply)
                self.assertIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_waiting_without_a_question_is_asked(self):
        """返事待ちだと書くだけで、答える問いを出さずに終えるターン。"""
        self.add(*WORK)
        self.github({task: working("確認待ち") for task in TASKS})
        for reply in (
            "今出せる作業は無いです。#7 は PR のマージの承認待ちで、#8 は始める順の答えを待っています。",
            "残りの 3 件は、どれも返事をもらうまで動かせません。",
            "#7 は判断待ちです。詳しくは https://example.com/?a=1 にあります。",
            "#7 と #8 は、まだ答えをもらっていないです。",
            "残りは #7（未回答）と #8（未回答）です。",
            "#7 はマスターの確認待ちです！？",
        ):
            with self.subTest(reply=reply):
                self.add(user("説明を直して"))
                context = self.context(self.stop(last_assistant_message=reply))
                self.assertIn("「出せる作業が無いとき」", context)
                self.assertNotIn("空きを埋める", context)
                # 同じ発言の間は、もう差し込まない。
                self.stop(stop_hook_active=True, last_assistant_message=reply)
                self.assertNotIn("出せる作業が無いとき", self.context(self.stop(last_assistant_message=reply)))

    def test_waiting_is_asked_while_running_and_again_at_the_end(self):
        """走っている subagent がいるあいだに 1 回、走り終えてから 1 回、問いを書かせる。"""
        self.add(*WORK)
        self.github({task: working("確認待ち") for task in TASKS})
        reply = "#7 は実行役が作業中で、#8 は始める順の答え待ちです。"
        asked = [
            "出せる作業が無いとき" in self.context(self.stop(tasks, last_assistant_message=reply))
            for tasks in (agents("a", "b"), agents("a"), (), ())
        ]
        self.assertEqual(asked, [True, False, True, False])

    def test_waiting_is_left_alone_when_nothing_is_to_be_asked(self):
        self.add(*WORK)
        self.github({task: working("確認待ち") for task in TASKS})
        waiting = "#7 はマージの承認待ちです。"
        cases = (
            ("問いがある", waiting + "マージしますか？（マージする／まだしない）"),
            ("句点の問いがある", waiting + "マージしていいですか。"),
            ("答え方を書いてある", waiting + "「マージする」か「まだしない」で答えてください。"),
            ("ユーザーの返事ではない", "#7 は確認役の結果待ちで、レビュー役の確認待ちと CI 待ちもあります。"),
        )
        for name, reply in cases:
            with self.subTest(name):
                self.add(user("acme/app#7 の説明を直して"))
                self.assertEqual(self.stop(last_assistant_message=reply), {})
        self.add(user("今日はここまで。止めて"))
        self.assertEqual(self.stop(last_assistant_message=waiting), {})
        self.add(user("聞いて"))
        self.assertIn("出せる作業が無いとき", self.context(self.stop(last_assistant_message=waiting)))

    def test_waiting_in_a_session_without_orchestrate_is_left_alone(self):
        self.add(user("PR を作って"), *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.stop(last_assistant_message="b#2 はマージの承認待ちです。"), {})

    def test_idle_check_keeps_the_question_of_the_turn(self):
        """枠の点検は、待つと書かせて終えるのではなく、書いた問いを残させ、無ければ次の問いを書かせる。"""
        self.add(*WORK)
        context = self.context(self.stop(last_assistant_message="終わりました。"))
        self.assertEqual(context.count("出せる作業が無いとき"), 1)
        self.assertNotIn("答えを待つ。", context)
        self.add(user("続けて"))
        context = self.context(self.stop(last_assistant_message="終わりました。#7 の説明を直しますか？"))
        self.assertIn("空きを埋める", context)
        self.assertNotIn("出せる作業が無いとき", context)
        self.assertIn("このターンで書いた問いも", context)

    def test_question_passed_over_is_still_asked(self):
        """別の話をしていて流れた問いを、回数で聞けなくしない。"""
        self.add(*WORK, *created("acme/b#2"), user("acme/app#12 を直して"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        for reply in (
            "acme/b#2 をマージしていいですか？",
            "acme/app#7 に着手していいですか？",
            "acme/app#12 を閉じていいですか？",
        ):
            for text in ("説明を直して", "ログの形も変えて", "ありがとう", "テストも足して"):
                with self.subTest(reply=reply, text=text):
                    self.add(user(text))
                    self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_waiting_is_not_asked_while_the_user_is_asking(self):
        """ユーザーの質問に答えたターンでは、返事待ちの問いを足させない。"""
        self.add(*WORK)
        self.github({task: working("確認待ち") for task in TASKS})
        reply = "その設定は既定で有効です。#7 はマージの承認待ちです。"
        for text in (
            "この設定って何？",
            "なんでそうしたの",
            "545ってなんだっけ",
            "そういう判定は微妙かな",
            "使い方を教えて",
            "詳しく説明して",
        ):
            with self.subTest(text=text):
                self.add(user(text))
                self.assertEqual(self.stop(agents("a"), last_assistant_message=reply), {})
                # 後から subagent の報告で始まるターンは、もう話の途中ではない。
                self.assertIn("出せる作業が無いとき", self.context(self.stop(last_assistant_message=reply)))
        for text in (
            "説明を直してくれる？",
            "残りは何がある？",
            "他にできることは？",
            "マージできるものはある？",
            "次にやるべきことは？",
            "判断待ちとかある？",
            "今どのくらい？",
            "進めてもらっていいですか？",
            "この表に合わせて https://example.com/edit?gid=1",
            "作者は分ける（別の人かも？）。並べ直す",
            "きいて",
        ):
            with self.subTest(text=text):
                self.add(user(text))
                self.assertIn("出せる作業が無いとき", self.context(self.stop(last_assistant_message=reply)))

    def test_question_during_the_work_does_not_hold_the_next_question(self):
        """作業の途中に届いた質問には合間に答えるので、ターンの終わりには問いを出させる。"""
        self.add(*WORK, user("説明を直して"), queued("この設定って何？"))
        self.github({task: working("確認待ち") for task in TASKS})
        self.assertIn(
            "出せる作業が無いとき", self.context(self.stop(last_assistant_message="直しました。#7 は承認待ちです。"))
        )

    def test_nothing_waiting_is_not_asked(self):
        self.add(*WORK)
        self.github({task: working("確認待ち") for task in TASKS})
        for reply in ("返事待ちは無いです。", "承認待ちのものはもうありません。", "未回答は 0 件です。"):
            with self.subTest(reply=reply):
                self.add(user("説明を直して"))
                self.assertEqual(self.stop(last_assistant_message=reply), {})

    def test_backlog_question_passed_over_is_still_asked(self):
        """バックログを回すよう頼まれたセッションでは、着手の問いも頼まれた作業の問いである。"""
        self.github({"acme/app#20": working(session="none")})
        self.add(user(CALL.replace("作業を続けて", "")))
        reply = "acme/app#20 に着手していいですか？"
        for text in ("この設定って何？", "ログの形も変えて", "ありがとう", "テストも足して"):
            with self.subTest(text=text):
                self.add(user(text))
                self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))
        running = agents("a", "b", "c")
        for _ in range(3):
            self.stop(running, last_assistant_message=reply)
        self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_planned_sub_issue_is_requested_work(self):
        """計画で立てた sub-issue の問いは止めず、作業中に見えた課題の Issue の勧めは 2 回で止める。"""
        self.github({"acme/app#50": working(), "acme/app#51": working(parent="acme/app#50"), "acme/app#60": working()})
        self.add(*WORK, *opened("acme/app#50"), *opened("acme/app#51"), *opened("acme/app#60"))
        self.stop()
        for text in ("説明を直して", "ありがとう"):
            self.add(user(text))
            for number in (51, 60):
                self.stop(last_assistant_message=f"acme/app#{number} に着手していいですか？")
        self.add(user("テストも足して"))
        for number, stopped in ((51, False), (60, True)):
            with self.subTest(number=number):
                context = self.context(self.stop(last_assistant_message=f"acme/app#{number} に着手していいですか？"))
                self.assertEqual("並べている" in context, stopped)

    def test_reply_about_another_topic_is_not_a_refusal(self):
        """直前の問いに触れない短い頼みと、対象の決まらない「後で」を、断られたことにしない。"""
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        reply = "acme/b#2 をマージしていいですか？"
        ask = tool("mcp__ccd_turn__wrap_up", {"ask": reply, "actions": [{"label": "2 をマージ"}]})
        for text in ("ちょっと待って", "後で", "ログの行は残す", "やっぱり文言はやめて"):
            with self.subTest(text=text):
                self.add(ask, user(text))
                self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))
        self.add(ask, user("マージはしない"))
        self.assertIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_new_pull_request_is_listed_after_the_question_is_answered(self):
        self.add(*WORK)
        self.stop()
        self.add(*created("acme/b#2"), user("この設定って何？"))
        self.github({"acme/b#2": "OPEN"})
        self.assertEqual(self.stop(last_assistant_message="既定で有効です。"), {})
        self.add(user("ありがとう"))
        self.assertIn(url("acme/b#2"), self.context(self.stop(last_assistant_message="どういたしまして。")))

    def test_idle_check_does_not_add_a_question_while_the_user_is_asking(self):
        self.add(*WORK, user("この設定って何？"))
        context = self.context(self.stop(last_assistant_message="既定で有効です。"))
        self.assertIn("空きを埋める", context)
        self.assertNotIn("出せる作業が無いとき", context)

    def test_rewritten_reply_is_counted_once(self):
        """差し込んだ文に応じて同じ問いを書き直しても、2 回聞いたことにはしない。"""
        self.add(*WORK, *opened("acme/app#12"))
        self.stop()
        reply = "acme/app#12 に着手していいですか？"
        for _ in range(2):
            self.add(user("説明を直して"))
            self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))
            self.stop(stop_hook_active=True, last_assistant_message=reply)
        self.add(user("説明を直して"))
        context = self.context(self.stop(last_assistant_message=reply))
        self.assertIn("並べている: acme/app#12", context)
        self.assertIn("まだ聞いていない問いに替える", context)

    def test_noted_wait_does_not_block_the_question(self):
        """待っていると書いただけの回数で、まだ聞いていない問いまで止めない。"""
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        running = agents("a", "b", "c")
        noted = "acme/b#2 はマージの承認待ちです。"
        for _ in range(3):
            self.stop(running, last_assistant_message=noted)
        self.assertIn("並べている: acme/b#2", self.context(self.stop(running, last_assistant_message=noted)))
        # 走り終えて待つだけになったら、外させずに、問いにさせる。
        self.add(user("説明を直して"))
        context = self.context(self.stop(last_assistant_message=noted))
        self.assertIn("出せる作業が無いとき", context)
        self.assertNotIn("並べている", context)
        self.assertEqual(self.stop(last_assistant_message="acme/b#2 をマージしていいですか？"), {})

    def test_question_written_while_the_user_is_away_stays_in_the_last_reply(self):
        """離席中に報告ごとに書いた問いは止めるが、走り終えた最後の応答からは外させない。"""
        self.add(*WORK, *created("acme/b#2"))
        self.github({"acme/b#2": "OPEN"})
        self.stop()
        reply = "acme/b#2 をマージしていいですか？"
        running = agents("a", "b", "c")
        found = ["並べている" in self.context(self.stop(running, last_assistant_message=reply)) for _ in range(3)]
        self.assertEqual(found, [False, False, True])
        self.assertNotIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_telling_not_to_ask_does_not_reset_the_count(self):
        self.add(*WORK, *opened("acme/app#12"))
        self.stop()
        reply = "acme/app#12 に着手していいですか？"
        for text in ("説明を直して", "ありがとう"):
            self.add(user(text))
            self.stop(last_assistant_message=reply)
        for text in ("もう聞いてくれなくていい", "もう聞いてほしくない", "聞いてよく分かった"):
            with self.subTest(text=text):
                self.add(user(text))
                self.assertIn("並べている", self.context(self.stop(last_assistant_message=reply)))

    def test_broken_records_are_skipped(self):
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write('{"type":"user","origin":{"kind":"human"},"message":\n')
            f.write('["tool_use", "gh pr create", "human"]\n')
            f.write(
                '{"type":"assistant","message":{"content":[null,{"type":"tool_use","name":"Bash","input":null}]},"x":"gh "}\n'
            )
        self.add(*WORK)
        self.assert_checked(self.stop(), 0)


if __name__ == "__main__":
    unittest.main()
