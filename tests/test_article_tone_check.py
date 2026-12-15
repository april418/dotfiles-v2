"""article-tone skill の check_article.py を、規則ごとの短い記事で確かめる。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/skills/article-tone/scripts"


def load_check():
    # scripts/ は丸ごと ~/.claude/skills/ へコピーされるので、読み込みで __pycache__ を作ると配布先にも入る。
    spec = importlib.util.spec_from_file_location("check_article", SCRIPTS / "check_article.py")
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
        sys.dont_write_bytecode = saved
    return module


checker = load_check()

CLEAN = """## TL;DR

- 画像を圧縮してページを軽くした

## はじめに

皆さんはページの重さが気になったことはありませんか？
この記事では画像の圧縮を紹介していきます！

## おわりに

最後まで読んでいただきありがとうございました！
"""


def found(text, level="直す", kind="tech"):
    return [(number, rule) for lv, number, rule, _ in checker.check(text, kind) if lv == level]


def rules(text, level="直す", kind="tech"):
    return [rule for _, rule in found(text, level, kind)]


class CheckArticleTest(unittest.TestCase):
    def test_clean_article_has_nothing_to_fix(self):
        self.assertEqual(found(CLEAN), [])

    def test_wording(self):
        for text in (
            "速いです。ですので、直します。",
            "- ですので、直します。",
            "時間が要ります。",
            "ですので、直します。",
            "無くなりました。",
            "設定無しで動きます。",
            "是非ご覧ください！",
        ):
            with self.subTest(text):
                self.assertIn("ルール 6・8 表記", rules(text))
        self.assertIn("ルール 6・8 表記", rules("時間が要る作業です。"))

    def test_wording_ignores_other_words_code_and_quotes(self):
        for text in ("必要な作業です。", "是非を問います。", "重要る。", "```\n是非\n```", "`無し` です。", "> 是非"):
            with self.subTest(text):
                self.assertNotIn("ルール 6・8 表記", rules(text))

    def test_missing_period_before_image(self):
        self.assertEqual(found("結果はこうなりました\n\n![図](a.png)"), [(1, "ルール 2 句点")])
        self.assertEqual(found(":::note info\n社内の例です\n:::"), [])
        self.assertNotIn("ルール 2 句点", rules("- 箇条書きです"))

    def test_table_unit(self):
        table = "| 名前 | 差 |\n| --- | --- |\n| A | 12 円 |\n| B | 0 |"
        self.assertEqual(found(table), [(4, "ルール 6 表の単位")])
        self.assertEqual(found(table.replace("12 円", "12")), [])
        self.assertEqual(found(table.replace("| 0 |", "| 0 円 |")), [])

    def test_table_scale(self):
        table = "| 大きさ |\n| --- |\n| 小 |\n| 中 |\n| 大 |\n| 超過 |"
        self.assertIn("ルール 6 段階の語", rules(table, "読む"))
        self.assertNotIn("ルール 6 段階の語", rules(table.replace("超過", "特大"), "読む"))

    def test_money_only_outside_code(self):
        self.assertIn("ルール 6 金額", rules("費用は \\\\$12 です。"))
        self.assertNotIn("ルール 6 金額", rules("```bash\necho $1\n```\n\n`$1` です。"))

    def test_section_reference(self):
        self.assertIn("ルール 8 節で指す", rules("後の節で説明します。"))
        self.assertNotIn("ルール 8 節で指す", rules("季節の話です。"))

    def test_unknowns_are_counted_outside_their_heading(self):
        three = "速度は測っていません。\n原因は確かめていません。\n影響は確認できていません。\n"
        self.assertIn("ルール 9 断りの数", rules("## 結果\n\n" + three, "読む"))
        self.assertEqual(rules("## まだ測れていないこと\n\n" + three, "読む"), [])
        self.assertNotIn("ルール 9 断りの数", rules("## 結果\n\n速度は測っていません。", "読む"))

    def test_tldr_has_no_aside_or_hedge(self):
        for item in ("費用を減らした（速度は別）", "費用を減らす見積もり", "割合は調整中"):
            with self.subTest(item):
                self.assertIn("ルール 1 TL;DR", rules(f"## TL;DR\n\n- {item}"))
        self.assertEqual(found("## TL;DR\n\n- 1 回あたりの応答時間を 30% 短縮"), [])

    def test_tldr_counts_only_result_numbers(self):
        self.assertEqual(len(rules("## TL;DR\n\n- 応答が 3 秒から 2 秒に短縮", "読む")), 2)
        for item in ("Node 22 と pnpm 10 への更新で 30% 減", "S3 への移行で 30% 減", "圧縮で 95〜120 ミリ秒短縮"):
            with self.subTest(item):
                self.assertEqual(len(rules(f"## TL;DR\n\n- {item}", "読む")), 1)

    def test_summary(self):
        self.assertIn("ルール 9 断り", rules("## まとめ\n\n速度は測っていません。"))
        self.assertIn("ルール 1 まとめ", rules("## まとめ\n\n- 速くなりました"))

    def test_introduction(self):
        self.assertIn("ルール 1 はじめに", rules("## はじめに\n\n画像を圧縮しました。"))
        self.assertNotIn("ルール 1 はじめに", rules("## はじめに\n\nこの記事では圧縮を扱います。"))

    def test_headings(self):
        self.assertIn("ルール 6 見出し", rules("## 応答時間は半分に"))
        self.assertNotIn("ルール 6 見出し", rules(CLEAN))

    def test_flat_run(self):
        flat = "圧縮しました。\n"
        self.assertIn("ルール 2 報告調", rules(flat * 22, "読む"))
        self.assertNotIn("ルール 2 報告調", rules(flat * 21, "読む"))
        self.assertNotIn("ルール 2 報告調", rules(flat * 21 + "軽いですね。\n" + flat * 21, "読む"))

    def test_repeated_noun_and_topic_marker(self):
        self.assertIn("ルール 8 同じ名詞", rules("時間のうち検索の時間と描画の時間が長いです。", "読む"))
        self.assertIn("ルール 8 「は」の並び", rules("件数は実際は 80 件です。", "読む"))

    def test_parallel_phrases(self):
        self.assertIn("ルール 8 並びの切れ目", rules("入力・出力と理由を書いた表と元の値を残します。", "読む"))
        self.assertNotIn("ルール 8 並びの切れ目", rules("入力・出力と理由を書いた表と、元の値を残します。", "読む"))

    def test_hobby_skips_technical_rules(self):
        self.assertEqual(found("布団が飛びそうなので購入だ。", kind="hobby"), [])

    def test_dates_and_reports(self):
        for text in ("2025 年 4 月 1 日に変えました。", "4 月 1 日に変えました。", "2025-04-01 に変えました。"):
            with self.subTest(text):
                self.assertIn("ルール 9 日付", rules(text, "読む"))
        self.assertNotIn("ルール 9 日付", rules("料金表（2025-04-01 時点）です。", "読む"))
        self.assertIn("ルール 9 報告", rules("失敗するという Issue もあります。", "読む"))

    def test_section_reference_forms(self):
        for text in ("「結果」の節で話します。", "第 3 章で話します。", "後述の節で話します。"):
            with self.subTest(text):
                self.assertIn("ルール 8 節で指す", rules(text))

    def test_question_clause(self):
        for text in ("何が起きたか分からないです。", "- **誰がいつ触ったか**: 履歴"):
            with self.subTest(text):
                self.assertIn("ルール 8 疑問の節", rules(text, "読む"))
        self.assertIn("ルール 6 見出し", rules("## なぜ速くなったのか"))

    def test_unknown_forms(self):
        text = "## 結果\n\n原因は分かっていません。\n理由は分かりません。\n影響は不明です。"
        self.assertIn("ルール 9 断りの数", rules(text, "読む"))

    def test_subheadings_belong_to_the_parent(self):
        text = "## まだ測れていないこと\n\n### 速度\n\n測っていません。\n確かめていません。\n不明です。"
        self.assertEqual(rules(text, "読む"), [])
        self.assertEqual(found("## おわりに\n\n### お礼\n\nありがとうございました！"), [])

    def test_bold_notes_and_emoji(self):
        self.assertIn("ルール 5 太字", rules("**速い**です。\n" * 5))
        self.assertNotIn("ルール 5 太字", rules("- **速い**: 説明\n" * 5))
        self.assertIn("ルール 5 注記", rules(":::note info\n例\n:::\n" * 3))
        self.assertIn("ルール 5 絵文字", rules("速いです🎉\n" * 2))
        self.assertNotIn("ルール 5 絵文字", rules("| 可否 |\n| --- |\n| ✅ |\n| ❌ |"))
        self.assertNotIn("ルール 5 絵文字", rules("速いです🎉\n" * 4, kind="slide"))

    def test_plain_style_and_invitations(self):
        self.assertIn("ルール 2 常体", rules("これは速いのだ。"))
        self.assertIn("ルール 2 しましょう", rules("試しましょう！\n" * 3))

    def test_ratios(self):
        self.assertIn("ルール 2 行末", rules("圧縮しました。\n" * 20))
        self.assertIn("ルール 8 読点", rules("圧縮して、保存しました。\n" * 20))

    def test_missing_introduction_in_whole_article(self):
        self.assertIn("ルール 1 はじめに", rules("## 結果\n\n" + "圧縮しました。\n" * 20))
        self.assertIn("ルール 1 おわりに", rules("## 結果\n\n" + "圧縮しました。\n" * 20))

    def test_amounts(self):
        self.assertIn("ルール 8 量の書き方", rules("60 万件です。\n1,500,000 件です。", "読む"))
        self.assertNotIn("ルール 8 量の書き方", rules("60 万件です。\n約 16%（67,427 件中 10,833 件）です。", "読む"))

    def test_table_unit_candidates(self):
        self.assertEqual(found("| 版 |\n| --- |\n| 22 |\n| 10.1 系 |"), [])
        self.assertIn("ルール 6 表の単位", rules("| 応答 |\n| --- |\n| 22 |\n| 10 |", "読む"))
        self.assertNotIn("ルール 6 表の単位", rules("| 応答（秒） |\n| --- |\n| 22 |\n| 10 |", "読む"))

    def test_frontmatter_and_comments_are_skipped(self):
        self.assertEqual(found("---\ntitle: 是非\n---\n\n<!-- 是非 -->\n\n速いです。"), [])
        self.assertEqual(found("---\ntitle: a\n---\n\n是非どうぞ！")[0][0], 5)

    def test_unreadable_article(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            checker.main(["/nonexistent/a.md"])
        self.assertEqual(raised.exception.code, 2)

    def test_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            article = Path(directory) / "a.md"
            for text, code in ((CLEAN, 0), ("是非どうぞ！", 1)):
                article.write_text(text, encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(checker.main([str(article)]), code)


if __name__ == "__main__":
    unittest.main()
