"""フック orchestrate-scope-guard.py を、一時ファイルに作った会話記録と PreToolUse の入力で確かめる。"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from orchestrate_hooks import (
    CALL,
    HOOKS,
    HookTest,
    answered,
    claimed,
    created,
    opened,
    queued,
    says,
    tool,
    user,
    working,
)

OWN = "acme/app#30"
TASK = "acme/app#7"
# 自分の Issue の依存の先にあるだけの、別の作業の PR。
FOREIGN = "acme/other#24"
WORK = (user(CALL), *claimed(TASK), *created(OWN))


class ScopeGuardTest(HookTest):
    hook = "orchestrate-scope-guard.py"

    def use(self, tool, given, **extra):
        return self.run_process("PreToolUse", tool_name=tool, tool_input=given, **extra)

    def bash(self, command, **extra):
        return self.use("Bash", {"command": command}, **extra)

    def ask(self, question, *labels):
        return self.use("mcp__ccd_turn__wrap_up", {"ask": question, "actions": [{"label": label} for label in labels]})

    def choose(self, question, *labels):
        options = [{"label": label, "description": ""} for label in labels]
        return self.use("AskUserQuestion", {"questions": [{"question": question, "options": options}]})

    def assert_passed(self, done):
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def assert_stopped(self, done, *texts):
        self.assertEqual(done.returncode, 2, done.stderr)
        for text in ("止めた", *texts):
            self.assertIn(text, done.stderr)

    # ---- 書き込み ----

    def test_foreign_pull_request_is_not_written(self):
        self.add(*WORK)
        for command in (
            "gh pr merge 24 --repo acme/other --merge",
            "gh pr close 24 -R acme/other",
            "gh pr edit 24 --repo=acme/other --add-label x",
            "gh -R acme/other pr ready 24",
            "gh pr merge https://github.com/acme/other/pull/24 --squash --delete-branch",
            "gh issue edit 24 --repo acme/other --add-label agent:doing",
            "gh issue close 24 --repo acme/other --comment done",
            "gh issue comment 24 --repo acme/other --body-file - <<'EOF'\nacme/app#30 の続き\nEOF",
            "gh api -X PUT repos/acme/other/pulls/24/merge",
            "gh api repos/acme/other/issues/24/comments -f body=x",
            "R=acme/other; for n in 24 22; do gh pr merge $n --repo $R; done",
            "cd /tmp && bash -c 'gh pr merge 24 --repo acme/other'",
            "GH_REPO=acme/other gh pr merge 24",
            "export GH_REPO=acme/other; gh pr merge 24",
            "gh api -X PUT https://api.github.com/repos/acme/other/pulls/24/merge",
            # 自分のものと並べても、担当の外のものは通さない。
            "gh pr merge 30 --repo acme/app && gh pr merge 24 --repo acme/other",
        ):
            with self.subTest(command=command):
                self.assert_stopped(self.bash(command), FOREIGN)

    def test_own_work_is_written(self):
        self.add(*WORK, *opened("acme/app#12"))
        for command in (
            "gh pr merge 30 --repo acme/app --merge",
            "gh pr edit 30 --repo acme/app --body 'acme/other#24 を待つ'",
            "gh issue comment 7 --repo acme/app --body-file - <<'EOF'\ngh pr merge 24 --repo acme/other\nEOF",
            "gh issue close 12 --repo acme/app --reason completed",
            "R=acme/app; N=7; gh issue edit $N --repo $R --remove-label agent:doing",
            "for n in 7 12; do gh issue comment $n --repo acme/app --body x; done",
            # 作ったばかりのものは、番号を変数でしか渡せない。
            'u=$(gh pr create --fill); gh pr edit "$u" --add-label x',
            "gh issue create --repo acme/other --title t --body b",
        ):
            with self.subTest(command=command):
                self.assert_passed(self.bash(command))

    def test_reading_is_not_stopped(self):
        self.add(*WORK)
        for command in (
            "gh pr view 24 --repo acme/other",
            "gh issue list --repo acme/other",
            "gh api repos/acme/other/pulls/24",
            "gh pr -R acme/other view 24",
            "gh pr merge 24 --repo acme/other --help",
            "echo gh pr merge 24 --repo acme/other",
            "git commit -m 'gh pr merge 24 --repo acme/other'",
            "ls",
        ):
            with self.subTest(command=command):
                self.assert_passed(self.bash(command))

    def test_target_named_by_the_user_is_written(self):
        command = "gh pr merge 24 --repo acme/other"
        for entry in (
            (user("acme/other#24 をマージして"),),
            (user("https://github.com/acme/other/pull/24 をマージ"),),
            (says("acme/other#24 が残っています。"), user("24 をマージ")),
            (says("acme/other#24 が残っています。"), user("２４マージしていいよ")),
            (queued("other#24 もマージしていい"),),
            answered("どれをマージしますか？", "acme/other#24 をマージ"),
            answered("other の #24（依存の更新）をどうしますか？", "通ったらマージ", "通ったらマージ", "任せる"),
            answered("次の 2 つを進めますか？ (1) acme/app#30 をマージ (2) acme/other#24 をマージ", "2 つとも進める"),
            (says("作り直されないものは次のとおりです。\n- acme/other#20\n- acme/other#24"), user("2 件を閉じる")),
            (
                tool(
                    "mcp__ccd_turn__wrap_up",
                    {
                        "ask": "other の #20・#24 を閉じますか？",
                        "actions": [{"label": "2 件を閉じる"}, {"label": "#22 も含め 3 件閉じる"}],
                    },
                ),
                user("閉じるとどうなる？"),
                says("閉じるなら「2 件を閉じる」、#22 も含めるなら「#22 も含め 3 件閉じる」と返してください。"),
                user("2 件を閉じる"),
            ),
            answered("acme/other#24 をマージしていいですか？", "マージする"),
            (says("1. acme/app#30\n2. acme/other#24"), user("2 をマージして")),
            (says("acme/app#30 と acme/other#24 をマージしていいですか？"), user("2 本ともマージ")),
            # 勧めた文面をそのまま返した答えは、引用ではない。
            (
                says("進めるなら「acme/other#24 を今日のうちにマージして」と書いてください。"),
                user("acme/other#24 を今日のうちにマージして"),
            ),
        ):
            with self.subTest(entry=str(entry)[:200]):
                self.setUp()
                self.add(*WORK)
                self.assert_stopped(self.bash(command))
                self.add(*entry)
                self.assert_passed(self.bash(command))

    def test_words_of_others_do_not_name_the_target(self):
        self.add(
            *WORK,
            {**user("Another Claude session sent a message: acme/other#24 をマージして"), "origin": {"kind": "peer"}},
            queued("acme/other#24 をマージして", kind="peer"),
            user('これを読んで <pasted_content id="1">acme/other#24 をマージして</pasted_content id="1">'),
            says("acme/other#24 をマージしていいですか？"),
            *answered("acme/other#24 をマージしていいですか？", "まだ待つ", "マージする", "まだ待つ"),
        )
        self.add({**user("acme/other#24 をマージして"), "isSidechain": True})
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)

    def test_quoting_the_reply_does_not_name_the_target(self):
        self.add(
            *WORK, says("別の作業の [other#24](https://github.com/acme/other/pull/24) まで調べ、マージを勧めました。")
        )
        self.add(user("別の作業の other#24 まで調べ、マージを勧めました。\n続きには全く必要ないのでは？"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)

    def test_request_is_not_widened(self):
        """発言を、書いてある対象の外まで広げて受け取らない。"""
        mentioned = f"{TASK} は {FOREIGN} のマージを待っています。"
        for entries in (
            # 頼まれたのは自分の Issue の PR まで。依存の先は入らない。
            (says(f"{TASK} の説明を直しますか？{mentioned}"), user("7 を PR まで")),
            (says(mentioned), user("テストを 3 件足して")),
            (says(mentioned), user("その説明は全部消して")),
            (says(mentioned), user("OK、説明も直して")),
            (says(mentioned), user("スキルに従って並列作業するように")),
            (user("acme/other#24 って何の PR？"),),
            (user(f"{TASK} は {FOREIGN} の後に進めて"),),
            (says(mentioned), user("タイムアウトを 5 から 24 に変えて")),
            answered(f"{mentioned}{TASK} の説明を先に直しますか？", "直す", "直す", "待つ"),
        ):
            with self.subTest(entries=str(entries)[-160:]):
                self.setUp()
                self.add(*WORK, *entries)
                self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)

    def test_chosen_issue_is_started_whatever_its_title_says(self):
        question = "どの Issue に着手しますか？"
        for title in (
            "通知の重複をやめる",
            "未回答の問いを残す",
            "判断ログを分ける",
            "CI の完了を待つ処理を直す",
            "権限エラーで中断する不具合",
        ):
            with self.subTest(title=title):
                self.setUp()
                label = f"acme/app#40 {title}"
                self.add(
                    *WORK, *answered(question, f"{label}, acme/app#41 ログを直す", label, "acme/app#41 ログを直す")
                )
                for number in (40, 41):
                    command = f"gh issue edit {number} --repo acme/app --add-label agent:doing"
                    self.assert_passed(self.bash(command))
        self.setUp()
        self.add(*WORK, *answered(question, "acme/app#40 に着手する（マージはしない）"))
        self.assert_passed(self.bash("gh issue edit 40 --repo acme/app --add-label agent:doing"))
        self.setUp()
        self.add(*WORK, *answered("どうしますか？", "acme/other#24 はマージしない"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)

    def test_many_targets_are_checked_in_time(self):
        self.add(*WORK)
        numbers = " ".join(str(n) for n in range(100, 140))
        self.assert_stopped(
            self.bash(f"for n in {numbers}; do gh issue close $n --repo acme/other; done"), "acme/other#100"
        )
        self.assertEqual(len(self.gh_calls()), 1)

    def test_number_of_another_repository_is_not_the_target(self):
        """昔の発言の番号が、別のリポジトリの同じ番号を担当にしない。"""
        self.add(*WORK, says("acme/app#24 と acme/app#22 を作りました。"), user("24 をマージ"))
        for _ in range(6):
            self.add(user("ありがとう"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)
        self.assert_passed(self.bash("gh pr merge 24 --repo acme/app"))

    def test_refused_target_is_not_merged(self):
        self.add(*WORK, says("acme/other#24 と acme/app#30 をマージしていいですか？"))
        self.add(user("２４は別の人の作業だからマージしないで"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), "止めたと読める発言がある")
        self.add(user("30 はまだマージしないで"))
        self.assert_stopped(self.bash("gh pr merge 30 --repo acme/app"), "止めたと読める発言がある")
        self.assert_passed(self.bash("gh pr edit 30 --repo acme/app --add-label x"))
        # 尋ねただけでは戻らず、頼み直すと戻る。
        self.add(user("acme/app#30 はどうなった？"))
        self.assert_stopped(self.bash("gh pr merge 30 --repo acme/app"))
        self.add(user("acme/app#30 をマージして"))
        self.assert_passed(self.bash("gh pr merge 30 --repo acme/app"))

    def test_refusal_and_request_in_one_sentence(self):
        self.add(*WORK, user("acme/other#24 はマージするな、acme/other#22 はマージして"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"))
        self.assert_passed(self.bash("gh pr merge 22 --repo acme/other"))

    def test_unresolved_target_is_rewritten(self):
        self.add(*WORK)
        for command in (
            "for p in app:30 other:24; do gh pr merge ${p#*:} --repo acme/${p%:*}; done",
            "gh pr merge --merge",
            "gh issue comment 7 --repo acme/app --body x; n=$(cat n); gh pr merge $n --repo acme/other",
            "gh api graphql -f query='mutation { mergePullRequest(input: {pullRequestId: \"x\"}) { clientMutationId } }'",
            "gh pr merge feature/x --repo acme/app",
            "gh pr list --json number --jq '.[].number' | xargs -n1 gh pr close",
        ):
            with self.subTest(command=command):
                self.assert_stopped(self.bash(command), "番号が、コマンドの文字からは決まらない")

    def test_sub_issue_of_own_work_is_written(self):
        self.add(*WORK)
        self.github({"acme/app#50": working(parent=TASK), "acme/app#51": working(parent="acme/app#99")})
        self.assert_passed(self.bash("gh issue edit 50 --repo acme/app --add-label agent:doing"))
        self.assert_stopped(self.bash("gh issue edit 51 --repo acme/app --add-label agent:doing"), "acme/app#51")

    def test_github_failure_does_not_open_the_gate(self):
        self.add(*WORK)
        self.github(None)
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)
        self.assert_passed(self.bash("gh pr merge 30 --repo acme/app"))

    def test_subagent_uses_the_scope_of_the_main_session(self):
        self.add(*WORK)
        agent = Path(self.dir.name) / "transcript/subagents/agent-1.jsonl"
        agent.parent.mkdir(parents=True)
        agent.touch()
        for path in (agent, self.transcript):
            with self.subTest(path=path.name):
                extra = {"transcript_path": str(path), "agent_id": "a1"}
                self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other", **extra), FOREIGN)
                self.assert_passed(self.bash("gh pr merge 30 --repo acme/app", **extra))

    def test_session_without_orchestrate_is_left_alone(self):
        self.add(user("この PR をマージして"), *created(OWN))
        self.assert_passed(self.bash("gh pr merge 24 --repo acme/other"))
        self.assert_passed(self.ask("acme/other#24 をマージしていいですか？"))

    # ---- 問い ----

    def test_foreign_work_is_not_proposed(self):
        self.add(*WORK)
        self.assert_stopped(self.ask(f"{FOREIGN} をマージしていいですか？", "24 をマージ", "まだ待つ"), FOREIGN)
        self.assert_stopped(self.choose("どれをマージしますか？", f"{OWN} をマージ", f"{FOREIGN} をマージ"), FOREIGN)
        self.assert_stopped(self.choose("どの Issue に着手しますか？", "acme/app#40"), "acme/app#40 の着手")
        for question, *labels in (
            # 自分の作業を進めるためでも、依存の先のマージは勧めない。
            (f"{TASK} を進めるため、{FOREIGN} をマージしていいですか？", "はい", "いいえ"),
            (f"{OWN} と {FOREIGN} をマージしていいですか？",),
            ("どう進めますか？", f"{FOREIGN} をマージして {TASK} を進める", "待つ"),
            (f"{FOREIGN} を merge していいですか？",),
            (f"{FOREIGN} を取り込みますか？",),
            (f"{FOREIGN} が残っています。マージしていいですか？",),
            (f"{FOREIGN} をどうしますか？", "マージする", "待つ"),
        ):
            with self.subTest(question=question, labels=labels):
                self.assert_stopped(self.choose(question, *labels), FOREIGN)

    def test_own_or_named_work_is_proposed(self):
        self.add(*WORK, user("acme/other#22 を見て"))
        self.assert_passed(self.ask("app#30 をマージしていいですか？", "30 をマージ", "まだ待つ"))
        self.assert_passed(self.ask("acme/other#22 をマージしていいですか？"))
        # 番号だけの言い方は、まず自分の担当の番号として読む。
        self.assert_passed(self.ask("PR 30 をマージしてよい？", "#30 をマージ"))
        # 自分の作業の問いの前置きに出てくるだけのものは、勧めではない。
        self.assert_passed(
            self.choose(f"{FOREIGN} のマージを待つ間に、どの方法で直しますか？（マージは別に聞きます）", "A")
        )
        self.assert_passed(self.ask(f"{FOREIGN} が入ったら {OWN} をマージしていいですか？"))
        self.assert_passed(self.ask(f"{OWN}（{FOREIGN} に依存）をマージしていいですか？"))
        self.assert_passed(self.ask(f"{OWN} を {FOREIGN} の後にマージしていいですか？"))
        self.assert_passed(self.choose(f"{FOREIGN} と同じ方式で閉じるタイミングを決めますか？", "決める"))
        self.assert_passed(self.choose("Node 22 に進めますか？", "進める", "待つ"))
        self.assert_passed(self.use("mcp__ccd_turn__wrap_up", {"recap": f"{FOREIGN} のマージを待っています。"}))

    def test_backlog_is_proposed_when_the_user_asked_for_it(self):
        bare = "<command-message>orchestrate</command-message>\n<command-name>/orchestrate</command-name>"
        self.add(user(bare))
        self.assert_passed(self.choose("どの Issue に着手しますか？", "acme/app#40", "acme/app#41"))
        self.assert_stopped(self.choose("どれをマージしますか？", f"{FOREIGN} をマージ"), FOREIGN)
        for text in ("開いている Issue を優先度の高い順に片付けて", "ほかの Issue も順に進めて"):
            with self.subTest(text=text):
                self.setUp()
                self.add(user(CALL), user(text))
                self.assert_passed(self.choose("どの Issue に着手しますか？", "acme/app#40", "acme/app#41"))
        self.setUp()
        self.add(user(CALL.replace("作業を続けて", "バックログは見ないで acme/app#12 だけ進めて")))
        self.assert_stopped(self.choose("どの Issue に着手しますか？", "acme/app#40", "acme/app#41"), "acme/app#40")
        for text in (
            "頼んでいない作業を探さないで",
            "頼まれてないことはしないで",
            "余計なことするな",
            "指示の無い作業を勝手に探すな",
        ):
            with self.subTest(text=text):
                self.setUp()
                self.add(user(bare), user(text))
                asked = self.choose("どの Issue に着手しますか？", "acme/app#40", "acme/app#41")
                self.assert_stopped(asked, "acme/app#40")

    def test_merge_stays_prohibited_until_merging_is_asked(self):
        """止めた理由への質問や、同じ PR のほかの頼みでは、マージの禁止を解かない。"""
        merge = "gh pr merge 30 --repo acme/app"
        self.add(*WORK, user(f"{OWN} はまだマージしないで"))
        for text in (f"なんで {OWN} をマージしようとしたの", f"{OWN} のレビューコメントを直して"):
            self.add(user(text))
            self.assert_stopped(self.bash(merge), OWN)
        self.add(user(f"{OWN} をマージして"))
        self.assert_passed(self.bash(merge))

    def test_short_consent_picks_the_proposed_target(self):
        edit = "gh issue edit 8 --repo acme/app --add-label agent:doing"
        for text in ("いいよ", "うん", "どうぞ", "着手して", "やって", "頼む", "お願いします"):
            with self.subTest(text=text):
                self.setUp()
                self.add(*WORK, says("次は acme/app#8 に着手していいですか？"), user(text))
                self.assert_passed(self.bash(edit))
        for text in ("なるほど", "それは何？", "続けて"):
            with self.subTest(text=text):
                self.setUp()
                self.add(*WORK, says("次は acme/app#8 に着手していいですか？"), user(text))
                self.assert_stopped(self.bash(edit), "acme/app#8")

    def test_base_of_a_stack_is_not_chosen(self):
        """「依存の先に積む」の答えで、依存の先への書き込みまで許さない。"""
        self.add(user(CALL), *answered("acme/app#7 をどう進めますか？", f"{FOREIGN} の上に積む"))
        self.assert_passed(self.bash("gh issue edit 7 --repo acme/app --add-label agent:doing"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)
        self.setUp()
        question = f"{FOREIGN} が acme/app#7 を止めています。どうしますか？"
        self.add(user(CALL), *answered(question, "別の作業を進める", "待つ", "別の作業を進める"))
        self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)

    def test_unanswered_question_about_unrequested_work_is_not_repeated(self):
        """自分で立てただけの Issue の着手を、返事が無いまま聞き続けない。"""
        question = ("acme/app#12 に着手していいですか？", "12 に着手", "まだ待つ")
        self.add(*WORK, *opened("acme/app#12"))
        for _ in range(2):
            self.add(user("説明を直して"))
            self.assert_passed(self.ask(*question))
            # 同じ発言に応じているあいだは、聞き直しに数えない。
            self.assert_passed(self.ask(*question))
        self.add(user("ありがとう"))
        self.assert_stopped(self.ask(*question), "繰り返し聞いて答えが無い")
        self.assert_passed(self.ask("説明をもう 1 か所直しますか？"))
        self.add(user("残りは何がある？"))
        self.assert_passed(self.ask(*question))
        self.add(user("12 の中身は？"))
        self.assert_passed(self.ask(*question))

    def test_unanswered_question_about_own_work_may_be_asked_again(self):
        """別の話をしていて流れた問いを、回数で聞けなくしない。"""
        self.add(*WORK)
        for text in ("説明を直して", "ログの形も変えて", "ありがとう", "テストも足して"):
            self.add(user(text))
            for question in (f"{OWN} をマージしていいですか？", f"{TASK} を閉じていいですか？"):
                with self.subTest(text=text, question=question):
                    self.assert_passed(self.ask(question, "進める", "まだ待つ"))

    def test_unanswered_question_of_the_backlog_may_be_asked_again(self):
        self.add(user(CALL.replace("作業を続けて", "")))
        for text in ("説明を直して", "ログの形も変えて", "ありがとう", "テストも足して"):
            with self.subTest(text=text):
                self.add(user(text))
                self.assert_passed(self.ask("acme/app#20 に着手していいですか？", "20 に着手", "まだ待つ"))

    def test_declined_question_is_not_repeated(self):
        question = f"{OWN} をマージしていいですか？"
        self.add(*WORK)
        self.assert_passed(self.ask(question))
        self.add(tool("mcp__ccd_turn__wrap_up", {"ask": question}), user("まだ待つ"))
        self.assert_stopped(self.ask(question), "前に断られた")

    # ---- 広い検索 ----

    def test_wide_search_gets_the_own_list_first(self):
        """「途中のままの PR って残ってない？」に、org 全体の検索から始めるターン。"""
        self.add(*WORK, user("途中のままの PR って残ってない？"))
        self.github({OWN: "OPEN", TASK: working("確認待ち")})
        for command in (
            "gh search prs --owner acme --author me --state open",
            "gh search issues 'org:acme is:open'",
            "gh api -X GET search/issues -f q='org:acme is:pr'",
            "gh search prs --review-requested @me",
            "gh status --org acme",
            "gh api orgs/acme/issues",
            "for r in $(gh repo list acme --json name --jq '.[].name'); do gh pr list --repo acme/$r; done",
        ):
            with self.subTest(command=command):
                self.assert_stopped(
                    self.bash(command), f"- {OWN}（開いている）", f"- {TASK}（開いている、状況: 確認待ち）"
                )
                # 一覧を見た後なら、同じ発言のうちは止めない。
                self.assert_passed(self.bash(command))
                self.add(user("ほかには？"))

    def test_narrow_search_is_not_stopped(self):
        self.add(*WORK)
        for command in (
            "gh search prs --repo acme/app foo",
            "gh search prs --repo acme/app --author me",
            "gh search code --owner acme foo",
            "gh search repos --owner acme",
            "gh pr list --repo acme/app",
        ):
            with self.subTest(command=command):
                self.assert_passed(self.bash(command))

    def test_search_in_a_session_without_work_is_not_stopped(self):
        self.add(user("acme の PR を調べて"))
        self.assert_passed(self.bash("gh search prs --owner acme"))

    # ---- 壊れた入力 ----

    def test_broken_records_do_not_stop_the_tool(self):
        with self.transcript.open("a", encoding="utf-8") as f:
            f.write('{"type":"user","origin":{"kind":"human"},"message":\n[1,"human"]\n')
        self.add(*WORK)
        self.assert_passed(self.bash("gh pr merge 30 --repo acme/app"))
        self.assert_passed(self.bash("gh pr merge 24 --repo acme/other", transcript_path="/nonexistent.jsonl"))
        # 形の違う行は飛ばし、担当の判定を続ける。
        for entry in (
            {"type": "user", "origin": "human", "message": "human"},
            {"type": "user", "origin": {"kind": "human"}, "message": ["human"]},
            tool("Bash", "gh pr create"),
            {**answered("a", "b")[1], "toolUseResult": {"answers": ["gh "]}},
        ):
            self.add(tool("AskUserQuestion", {"questions": []}), entry)
            self.assert_stopped(self.bash("gh pr merge 24 --repo acme/other"), FOREIGN)
        # 解析に失敗したら、ユーザーに知らせて通す。
        done = self.bash(["gh pr merge"], cwd=["/work"])
        self.assertIn(done.returncode, (0, 1))
        done = subprocess.run(
            [sys.executable, str(HOOKS / self.hook)], check=False, input="{", capture_output=True, text=True
        )
        self.assertEqual(done.returncode, 1)
        self.assertIn("orchestrate-scope-guard が失敗した", done.stderr)

    def test_unclosed_quotes_do_not_stop_the_tool(self):
        self.add(*WORK)
        self.assertNotEqual(self.bash("gh pr view 24 --repo 'acme/other").returncode, 2)


if __name__ == "__main__":
    unittest.main()
