"""フック reload-claude-md.sh と save-session-state.sh を、一時ディレクトリを HOME にして確かめる。

状態ファイルは合成したもので、本物の ~/.claude/session-state/ には触らない。
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks"
CWD = "/home/test/Repositories/example"
# reload-claude-md.sh の上限。ハーネスの 10,000 文字に余裕を取った値。
LIMIT = 9_000

PREMISE = (
    "- 2026-12-02 [流れの設計] audit の失敗は定形の手順で直し、CI が落ちたときだけ Agent に回す（ユーザーの指示）\n"
)

# フックが置く節の終わりの印。2 つのフックと同じ文字列。
END = "<!-- 決まった前提はここまで。前提の行はこの印より上に書く -->"


def state_key(cwd):
    # session-state-path.sh と同じく、英数字以外を - にする。
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in cwd)


def u16(s):
    return len(s.encode("utf-16-le")) // 2


def log_lines(n):
    """古い順に並んだ、1 行 100 文字ほどの判断ログ。"""
    return "".join(f"- 2026-12-02 判断その {i} " + "あ" * 90 + "\n" for i in range(n))


class HookTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / ".claude/session-state").mkdir(parents=True)
        self.state = self.home / ".claude/session-state" / f"{state_key(CWD)}.md"
        # save-session-state.sh は active-projects.py を読み込む。hooks/ は丸ごと配布先へコピーされるので、
        # __pycache__ を作らせない。
        self.env = {**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}

    def tearDown(self):
        self.tmp.cleanup()

    def reload(self, body=None, source="compact", cwd=CWD):
        if body is not None:
            (self.home / ".claude/session-state" / f"{state_key(cwd)}.md").write_text(body, encoding="utf-8")
        p = subprocess.run(
            ["bash", str(HOOKS / "reload-claude-md.sh")],
            input=json.dumps({"cwd": cwd, "source": source}),
            capture_output=True,
            text=True,
            env=self.env,
            check=True,
        )
        if not p.stdout.strip():
            return ""
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]

    def save(self, cwd=CWD):
        return subprocess.run(
            ["bash", str(HOOKS / "save-session-state.sh")],
            input=json.dumps({"cwd": cwd, "trigger": "auto", "session_id": "t", "transcript_path": ""}),
            capture_output=True,
            text=True,
            env=self.env,
            check=True,
        )


class PremisesTest(HookTestCase):
    def test_premises_survive_truncation(self):
        # 前提を先頭に置き、判断ログを上限より大きくする。前提は省かれる古い側にある。
        body = "# セッション状態\n\n## 決まった前提\n\n" + PREMISE + "\n## 判断ログ\n\n" + log_lines(300)
        out = self.reload(body)
        self.assertIn(PREMISE.strip(), out)
        self.assertLess(out.index("## 決まった前提"), out.index("新しい側の"))
        self.assertIn("判断その 299 ", out)
        self.assertNotIn("判断その 0 ", out)
        self.assertLessEqual(u16(out), LIMIT)

    def test_premises_found_anywhere(self):
        body = "# セッション状態\n\n## 判断ログ\n\n" + log_lines(300) + "\n## 決まった前提\n\n" + PREMISE
        out = self.reload(body)
        self.assertEqual(out.count(PREMISE.strip()), 1)
        self.assertLess(out.index("## 決まった前提"), out.index("新しい側の"))

    def test_oversized_premises_are_cut_with_note(self):
        many = "".join(f"- 2026-12-02 [x] 前提その {i} " + "い" * 80 + "\n" for i in range(80))
        body = "# セッション状態\n\n## 決まった前提\n\n" + many + "\n## 判断ログ\n\n" + log_lines(300)
        out = self.reload(body)
        self.assertIn("前提その 79 ", out)
        self.assertNotIn("前提その 0 ", out)
        self.assertIn("行目から Read", out)
        # 判断ログの新しい側にも枠が残る。
        self.assertIn("判断その 299 ", out)
        self.assertLessEqual(u16(out), LIMIT)

    def test_empty_section_is_not_emitted(self):
        body = "# セッション状態\n\n## 決まった前提\n\n<!-- 案内 -->\n\n## 判断ログ\n\n- 2026-12-02 何か決めた\n"
        out = self.reload(body)
        self.assertNotIn("## 決まった前提", out)
        self.assertIn("何か決めた", out)

    def test_heading_in_code_block_is_ignored(self):
        body = "# セッション状態\n\n```\n## 決まった前提\n- 引用\n```\n\n## 判断ログ\n\n- 2026-12-02 本物\n"
        out = self.reload(body)
        self.assertEqual(out.count("## 決まった前提"), 1)
        self.assertLess(out.index("```"), out.index("## 決まった前提"))

    def test_resume_also_puts_premises_first(self):
        body = "# セッション状態\n\n## 決まった前提\n\n" + PREMISE + "\n## 判断ログ\n\n" + log_lines(300)
        out = self.reload(body, source="resume")
        self.assertIn("セッションが再開された", out)
        self.assertIn(PREMISE.strip(), out)

    def test_without_section_tail_is_kept(self):
        out = self.reload("# セッション状態\n\n## 判断ログ\n\n" + log_lines(300))
        self.assertNotIn("## 決まった前提", out)
        self.assertNotIn("「決まった前提」節のほかの", out)
        self.assertIn("判断その 299 ", out)
        self.assertLessEqual(u16(out), LIMIT)

    def test_small_file_is_emitted_whole(self):
        body = "# セッション状態\n\n## 決まった前提\n\n" + PREMISE + "\n## 判断ログ\n\n" + log_lines(3)
        out = self.reload(body)
        self.assertNotIn("新しい側の", out)
        self.assertIn("判断その 0 ", out)
        self.assertIn(PREMISE.strip(), out)

    def test_end_marker_stops_lines_appended_after_it(self):
        # 節が末尾にあっても、印の後に足した判断は節に入らない。
        body = "# セッション状態\n\n## 決まった前提\n\n" + PREMISE + END + "\n- 2026-12-03 X を仮置き（推奨）\n"
        out = self.reload(body)
        section = out[out.index("## 決まった前提") :]
        # 節は前提の行で終わり、仮置きの行はその後ろに本文として出る。
        self.assertTrue(section.startswith("## 決まった前提\n\n" + PREMISE + "\n"), section[:200])
        self.assertIn("- 2026-12-03 X を仮置き（推奨）", section)
        self.assertNotIn(END, out)

    def test_top_level_heading_closes_section(self):
        body = "# セッション状態\n\n## 決まった前提\n\n" + PREMISE + "\n# 判断ログ: 別の作業\n\n" + log_lines(300)
        out = self.reload(body)
        premises_part = out[out.index("## 決まった前提") : out.index("新しい側の")]
        self.assertNotIn("判断ログ: 別の作業", premises_part)

    def test_unclosed_fence_in_section_does_not_swallow_log(self):
        body = "# セッション状態\n\n## 決まった前提\n\n- p1\n```\n- p2\n\n## 判断ログ\n\n" + log_lines(300)
        out = self.reload(body)
        premises_part = out[out.index("## 決まった前提") : out.index("新しい側の")]
        self.assertNotIn("判断その", premises_part)
        self.assertNotIn("-1 行", out)
        self.assertLessEqual(u16(out), LIMIT)

    def test_lead_sentence_only_with_section(self):
        without = self.reload("# セッション状態\n\n## 判断ログ\n\n- 2026-12-02 何か\n")
        self.assertNotIn("「決まった前提」節は", without)
        with_section = self.reload("# セッション状態\n\n## 決まった前提\n\n" + PREMISE + END + "\n")
        self.assertIn("「決まった前提」節は", with_section)

    def test_long_cwd_still_fits(self):
        # cwd は案内文に 2 回入るので、長いほど判断ログの枠が減る。
        cwd = "/home/test/" + "very-long-directory-name/" * 9
        many = "".join(f"- 2026-12-02 [x] 前提その {i} " + "い" * 80 + "\n" for i in range(80))
        body = "# セッション状態\n\n## 決まった前提\n\n" + many + END + "\n" + log_lines(300)
        for source in ("compact", "resume"):
            out = self.reload(body, source=source, cwd=cwd)
            self.assertIn("前提その 79 ", out)
            self.assertLessEqual(u16(out), LIMIT, source)


class SaveTest(HookTestCase):
    def test_inserts_section_after_first_heading(self):
        self.state.write_text("# 判断ログ: 何かの作業\n- 2026-12-02 前からある判断\n", encoding="utf-8")
        self.save()
        lines = self.state.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "# 判断ログ: 何かの作業")
        self.assertEqual(lines[2], "## 決まった前提")
        self.assertLess(lines.index(END), lines.index("- 2026-12-02 前からある判断"))

    def test_inserts_section_at_top_without_heading(self):
        self.state.write_text("- 2026-12-02 前からある判断\n", encoding="utf-8")
        self.save()
        lines = self.state.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "## 決まった前提")
        self.assertIn("- 2026-12-02 前からある判断", lines)

    def test_does_not_insert_twice(self):
        self.state.write_text("# 判断ログ\n- 2026-12-02 判断\n", encoding="utf-8")
        self.save()
        self.save()
        text = self.state.read_text(encoding="utf-8")
        self.assertEqual(text.count("## 決まった前提"), 1)
        self.assertEqual(text.count(END), 1)

    def test_quoted_heading_in_fence_does_not_count(self):
        self.state.write_text("# 判断ログ\n\n```\n## 決まった前提\n```\n", encoding="utf-8")
        self.save()
        self.assertEqual(self.state.read_text(encoding="utf-8").count("## 決まった前提"), 2)

    def test_section_survives_precompact(self):
        body = "# セッション状態\n\n## 決まった前提\n\n" + PREMISE + "\n## 判断ログ\n\n- 2026-12-02 何か決めた\n"
        self.state.write_text(body, encoding="utf-8")
        self.save()
        after = self.state.read_text(encoding="utf-8")
        self.assertIn("## 決まった前提\n\n" + PREMISE, after)
        self.assertIn("## 作業ツリーの状態（自動収集", after)

    def test_new_file_template_has_empty_section(self):
        self.save()
        self.assertIn("## 決まった前提", self.state.read_text(encoding="utf-8"))
        self.assertNotIn("## 決まった前提", self.reload())


class LaunchDirTest(HookTestCase):
    """起動した場所といまの cwd が違えば、起動した場所の状態ファイルも足して戻す。"""

    LAUNCH = "/home/test/Repositories/launch"
    MOVED = "/home/test/Repositories/launch/.claude/worktrees/x"

    def path_for(self, cwd):
        return self.home / ".claude/session-state" / f"{state_key(cwd)}.md"

    def transcript(self, first_cwd, cwds=None):
        t = self.home / "t.jsonl"
        lines = [{"type": "queue-operation"}]
        if cwds is None:
            cwds = [first_cwd, self.MOVED] if first_cwd else []
        lines += [{"type": "user", "cwd": c} for c in cwds]
        t.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")
        return t

    def run_reload(self, cwd=MOVED, first_cwd=LAUNCH, source="compact", cwds=None):
        p = subprocess.run(
            ["bash", str(HOOKS / "reload-claude-md.sh")],
            input=json.dumps({"cwd": cwd, "source": source, "transcript_path": str(self.transcript(first_cwd, cwds))}),
            capture_output=True,
            text=True,
            env=self.env,
            check=True,
        )
        if not p.stdout.strip():
            return ""
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_launch_file_is_added_when_moved_file_is_missing(self):
        launch = self.path_for(self.LAUNCH)
        launch.write_text("- 2026-12-04 移る前に決めた判断\n", encoding="utf-8")
        out = self.run_reload()
        self.assertIn("移る前に決めた判断", out)
        self.assertIn(f"前にいた場所の状態 ({launch})", out)
        # 新しい判断の書き先はいまの cwd 側のまま。
        self.assertIn(f"{self.path_for(self.MOVED)} の「判断ログ」節へ追記", out)

    def test_current_file_comes_first(self):
        self.path_for(self.MOVED).write_text("- 2026-12-04 移った後の判断\n", encoding="utf-8")
        self.path_for(self.LAUNCH).write_text("- 2026-12-04 移る前の判断\n", encoding="utf-8")
        out = self.run_reload()
        self.assertLess(out.index("移った後の判断"), out.index("移る前の判断"))

    def test_session_launched_here_gets_nothing_extra(self):
        self.path_for(self.MOVED).write_text("- 2026-12-04 自分の判断\n", encoding="utf-8")
        self.path_for(self.LAUNCH).write_text("- 2026-12-04 別の作業の判断\n", encoding="utf-8")
        out = self.run_reload(first_cwd=self.MOVED)
        self.assertIn("自分の判断", out)
        self.assertNotIn("別の作業の判断", out)

    def test_no_cwd_in_transcript_gets_nothing_extra(self):
        self.path_for(self.MOVED).write_text("- 2026-12-04 自分の判断\n", encoding="utf-8")
        self.path_for(self.LAUNCH).write_text("- 2026-12-04 別の作業の判断\n", encoding="utf-8")
        self.assertNotIn("別の作業の判断", self.run_reload(first_cwd=None))

    def test_both_large_still_fit_with_launch_premises(self):
        self.path_for(self.MOVED).write_text(log_lines(200) + "- 2026-12-04 移った後の最新の判断\n", encoding="utf-8")
        self.path_for(self.LAUNCH).write_text(
            "# セッション状態\n\n## 決まった前提\n\n"
            + PREMISE
            + END
            + "\n\n## 判断ログ\n\n"
            + log_lines(200)
            + "- 2026-12-04 移る前の最新の判断\n",
            encoding="utf-8",
        )
        out = self.run_reload()
        self.assertIn("移った後の最新の判断", out)
        self.assertIn("移る前の最新の判断", out)
        self.assertIn(PREMISE.strip(), out)
        self.assertLessEqual(u16(out[out.index("# 前にいた場所の状態") :]), 3_500)
        self.assertLessEqual(u16(out), LIMIT)

    def test_launch_auto_section_is_dropped(self):
        self.path_for(self.LAUNCH).write_text(
            "- 2026-12-04 移る前の判断\n\n## 作業ツリーの状態（自動収集 / trigger=auto / x）\n\ncwd: `/x`\n\n"
            "（作業中のリポジトリを特定できなかった）\n\n"
            "<!-- 作業ツリーの状態はここまで。PreCompact フックが毎回書き換えるので、追記はこの行より後ろへ -->\n"
            "- 2026-12-04 印の後ろの判断\n",
            encoding="utf-8",
        )
        out = self.run_reload()
        self.assertIn("移る前の判断", out)
        self.assertIn("印の後ろの判断", out)
        self.assertNotIn("cwd: `/x`", out)

    def test_legacy_auto_section_keeps_following_lines(self):
        self.path_for(self.LAUNCH).write_text(
            "## 作業ツリーの状態（自動収集 / trigger=auto / x）\n\ncwd: `/x`\n\n### repo\n\n- ブランチ: `master`\n"
            "- 未コミットの変更: なし\n\n- 2026-12-04 節の後ろの判断\n",
            encoding="utf-8",
        )
        out = self.run_reload()
        self.assertIn("節の後ろの判断", out)
        self.assertNotIn("- ブランチ: `master`", out)

    MIDDLE = "/home/test/Repositories/launch/.claude/worktrees/y"

    def test_every_previous_place_is_added_newest_first(self):
        self.path_for(self.LAUNCH).write_text("- 2026-12-04 最初の場所の判断\n", encoding="utf-8")
        self.path_for(self.MIDDLE).write_text("- 2026-12-04 途中の場所の判断\n", encoding="utf-8")
        out = self.run_reload(cwds=[self.LAUNCH, self.MIDDLE, self.MOVED])
        self.assertLess(out.index("途中の場所の判断"), out.index("最初の場所の判断"))

    def test_returning_to_launch_adds_the_worktree(self):
        self.path_for(self.MIDDLE).write_text("- 2026-12-04 worktree にいた間の判断\n", encoding="utf-8")
        out = self.run_reload(cwd=self.LAUNCH, cwds=[self.LAUNCH, self.MIDDLE, self.LAUNCH])
        self.assertIn("worktree にいた間の判断", out)

    def test_many_previous_places_share_the_cap(self):
        places = [f"/home/test/Repositories/p{i}" for i in range(6)]
        for place in places:
            self.path_for(place).write_text(log_lines(50) + f"- 2026-12-04 {place} の最新\n", encoding="utf-8")
        self.path_for(self.MOVED).write_text(log_lines(200), encoding="utf-8")
        out = self.run_reload(cwds=[*places, self.MOVED])
        self.assertIn(f"{places[-1]} の最新", out)
        self.assertLessEqual(u16(out[out.index("# 前にいた場所の状態") :]), 3_500)
        self.assertLessEqual(u16(out), LIMIT)

    def test_premises_rule_is_added_when_only_previous_place_has_premises(self):
        self.path_for(self.LAUNCH).write_text("## 決まった前提\n\n" + PREMISE + END + "\n", encoding="utf-8")
        out = self.run_reload()
        self.assertIn(PREMISE.strip(), out)
        self.assertIn("「決まった前提」節はユーザーが決めた方針と制約", out)


if __name__ == "__main__":
    unittest.main()
