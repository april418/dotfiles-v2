"""rule-inventory skill の inventory.py と rule-inventory-notice.py を、一時ディレクトリを HOME にして確かめる。

メモリと状態ファイルは合成したもので、本物の ~/.claude/ には触らない。
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files"
INVENTORY_PY = FILES / "skills/rule-inventory/scripts/inventory.py"
NOTICE_PY = FILES / "hooks/rule-inventory-notice.py"
TODAY = datetime.date(2026, 12, 16)


def load(name, path):
    # files/ は丸ごと配布先へコピーされるので、__pycache__ を作らせない。
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = saved
    return module


inventory = load("rule_inventory", INVENTORY_PY)
notice = load("rule_inventory_notice", NOTICE_PY)


def memory(body, kind="feedback", session="gone", modified="2026-12-01T00:00:00Z"):
    return (
        f"---\nname: x\ndescription: 説明\nmetadata:\n  type: {kind}\n"
        f"  originSessionId: {session}\n  modified: {modified}\n---\n\n{body}\n"
    )


class HomeTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # macOS の一時ディレクトリは symlink の下にあり、find_dir は実在の名前を辿るので先に解決する。
        self.home = Path(tmp.name).resolve()
        self.repo = self.home / "work/my-app"
        self.repo.mkdir(parents=True)

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def memory_dir(self, cwd=None):
        return self.home / ".claude/projects" / inventory.encode(str(cwd or self.repo)) / "memory"

    def collect(self, cwd=None):
        return inventory.collect(self.home, cwd, TODAY)

    def flags(self, name):
        return next(m["flags"] for m in self.collect()["memories"] if Path(m["file"]).name == name)


class InventoryTest(HomeTestCase):
    def one(self, line, text):
        self.put(self.memory_dir() / "MEMORY.md", line + "\n")
        self.put(self.memory_dir() / "a.md", text)
        return self.flags("a.md")

    def test_empty_home(self):
        out = self.collect()
        self.assertEqual(out["summary"]["memories"], 0)
        self.assertEqual(out["errors"], [])

    def test_expiry(self):
        good = memory("**Why:** 理由 #12")
        self.assertEqual(self.one("- [A](a.md) — x（期限: 2026-12-15）", good), ["expired"])
        self.assertEqual(self.one("- [A](a.md) — x（期限: 2026-12-16）", good), [])
        self.assertEqual(self.one("- [A](a.md) — x（期限: なし）", good), [])
        self.assertEqual(self.one("- [A](a.md) — x", good), ["no_expiry"])
        self.assertEqual(self.one("- [A](a.md) — x（期限: 2026-13-40）", good), ["no_expiry"])

    def test_evidence(self):
        line = "- [A](a.md) — x（期限: なし）"
        self.assertEqual(self.one(line, memory("**Why:** 理由だけ")), ["no_evidence"])
        for pointer in ("https://example.com/x", "#12", "GHSA-aaaa-bbbb-cccc", "0a1b2c3 で直した"):
            self.assertEqual(self.one(line, memory(f"**Why:** {pointer}")), [], pointer)
        self.assertEqual(self.one(line, memory("**Why:** PR 12 で直した")), [])
        # 英単語と日付は SHA に数えない。セッションの ID も、会話記録が消えると辿れない。
        for word in ("defaced 20261201", "0a1b2c3d-1111-2222-3333-444455556666"):
            self.assertEqual(self.one(line, memory(f"**Why:** {word}")), ["no_evidence"], word)

    def test_transcript_is_evidence(self):
        self.put(self.home / ".claude/projects/-other/s1.jsonl", "{}\n")
        self.assertEqual(self.one("- [A](a.md)（期限: なし）", memory("**Why:** 理由", session="s1")), [])

    def test_reason_is_asked_only_of_feedback(self):
        line = "- [A](a.md)（期限: なし）"
        self.assertEqual(self.one(line, memory("常に X する #1")), ["no_reason"])
        self.assertEqual(self.one(line, memory("X は Y にある #1", kind="reference")), [])

    def test_reason_forms(self):
        for reason in ("**Why（ユーザーの指摘）:** x", "## なぜ", "Why: x", "**理由:** x"):
            self.assertEqual(self.one("- [A](a.md)（期限: なし）", memory(f"{reason} #1")), [], reason)

    def test_index_mismatch(self):
        self.put(self.memory_dir() / "MEMORY.md", "- [消えた](gone.md)\n")
        self.put(self.memory_dir() / "orphan.md", memory("**Why:** #1"))
        self.assertEqual(self.flags("orphan.md"), ["unindexed"])
        self.assertEqual(self.collect()["projects"][0]["dangling"], ["- [消えた](gone.md)"])

    def test_index_over_limit(self):
        self.put(self.memory_dir() / "MEMORY.md", "- x\n" * 201)
        self.put(self.memory_dir() / "a.md", memory("x"))
        self.assertTrue(self.collect()["projects"][0]["over_limit"])

    def test_similar_names_across_projects(self):
        a = self.put(self.memory_dir() / "feedback_no_foo.md", memory("x"))
        b = self.put(self.memory_dir(self.home / "work/other") / "no-foo.md", memory("x"))
        self.put(self.memory_dir() / "no-bar.md", memory("x"))
        pairs = [set(p) for p in self.collect()["similar"]]
        self.assertEqual(pairs, [{str(a), str(b)}])

    def test_project_gone(self):
        self.put(self.memory_dir() / "a.md", memory("x"))
        self.put(self.memory_dir(self.home / "work/removed") / "b.md", memory("x"))
        self.assertEqual(self.collect()["summary"]["projects_gone"], 1)

    def test_find_dir_resolves_ambiguous_dashes(self):
        nested = self.home / "work/my/app-x"
        nested.mkdir(parents=True)
        self.assertEqual(inventory.find_dir(inventory.encode(str(self.repo))), str(self.repo))
        self.assertEqual(inventory.find_dir(inventory.encode(str(nested))), str(nested))
        self.assertIsNone(inventory.find_dir(inventory.encode(str(self.home / "work/my-ap"))))

    def state(self, cwd, text):
        return self.put(self.home / ".claude/session-state" / f"{inventory.encode(str(cwd))}.md", text)

    def test_session_state(self):
        end = inventory.PREMISES_END + "。前提の行はこの印より上に書く -->\n"
        self.state(
            self.repo,
            f"# セッション状態\n\n{inventory.PREMISES_HEADING}\n\n<!-- 案内 -->\n- 2026-12-02 b\n- 2026-11-30 a\n"
            f"{end}\n## 判断ログ\n\n- 2026-01-01 前提ではない行\n",
        )
        self.state(self.repo / ".claude/worktrees/gone", "# セッション状態\n")
        gone, live = self.collect()["session_state"]
        self.assertEqual((gone["flags"], gone["worktree"]), (["cwd_gone"], True))
        self.assertEqual((live["flags"], live["premises"], live["oldest_premise"]), ([], 2, "2026-11-30"))

    def test_premises_over_limit(self):
        self.state(self.repo, f"{inventory.PREMISES_HEADING}\n- 2026-12-02 " + "あ" * 3_500 + "\n")
        self.assertEqual(self.collect()["session_state"][0]["flags"], ["premises_over_limit"])

    def test_heading_quoted_in_a_code_block_is_not_the_section(self):
        self.state(
            self.repo,
            f"```\n{inventory.PREMISES_HEADING}\n- 2020-01-01 例\n```\n{inventory.PREMISES_HEADING}\n- 2026-12-02 本物\n",
        )
        self.assertEqual(self.collect()["session_state"][0]["premises"], 1)

    def test_unreadable_parent_is_unknown_not_gone(self):
        locked = self.home / "work/locked"
        (locked / "app").mkdir(parents=True)
        self.state(locked / "app", "# セッション状態\n")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        if os.access(locked, os.R_OK):
            self.skipTest("root はどのディレクトリも一覧できる")
        self.assertEqual(self.collect()["session_state"][0]["flags"], ["cwd_unknown"])

    def test_cwd_filter(self):
        (self.repo / ".git").mkdir()
        worktree = self.home / "elsewhere/w"
        self.put(worktree / ".git", f"gitdir: {self.repo}/.git/worktrees/w\n")
        self.put(self.memory_dir(self.home / "work") / "parent.md", memory("x"))

        def names(cwd):
            return [Path(m["file"]).name for m in self.collect(str(cwd))["memories"]]

        # 自分のメモリが無いリポジトリに、親ディレクトリのメモリを返さない。
        self.assertEqual(names(self.repo), [])
        self.put(self.memory_dir() / "a.md", memory("x"))
        for cwd in (self.repo, self.repo / "src", worktree):
            self.assertEqual(names(cwd), ["a.md"], cwd)

    def test_list_writes_nothing_and_done_leaves_a_stamp(self):
        self.put(self.memory_dir() / "a.md", memory("x"))
        before = sorted(p for p in self.home.rglob("*"))
        env = {**os.environ, "HOME": str(self.home)}
        run = [sys.executable, "-B", str(INVENTORY_PY)]
        out = subprocess.run([*run, "list"], env=env, capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out)["summary"]["memories"], 1)
        self.assertEqual(sorted(p for p in self.home.rglob("*")), before)
        subprocess.run([*run, "done"], env=env, check=True)
        self.assertTrue((self.home / inventory.STAMP).is_file())


class NoticeTest(HomeTestCase):
    def setUp(self):
        super().setUp()
        self.state_dir = self.home / ".local/state/rule-inventory"
        self.put(self.memory_dir() / "MEMORY.md", "- [A](a.md)（期限: 2999-01-01）\n")
        self.put(self.memory_dir() / "a.md", memory("x"))

    def run_hook(self):
        p = subprocess.run(
            [sys.executable, "-B", str(NOTICE_PY)],
            input="{}",
            env={**os.environ, "HOME": str(self.home)},
            capture_output=True,
            text=True,
            check=True,
        )
        out = json.loads(p.stdout) if p.stdout else {}
        # モデルのコンテキストには何も入れない。
        self.assertLessEqual(set(out), {"systemMessage"})
        return out.get("systemMessage")

    def stamp(self, name, days):
        path = self.put(self.state_dir / name, "")
        then = time.time() - days * 86400
        os.utime(path, (then, then))

    def test_shares_constants_with_the_script(self):
        self.assertEqual(notice.STAMP, notice.HOME / inventory.STAMP)
        line = "（期限: 2026-12-01）"
        self.assertEqual(notice.EXPIRY.search(line).group(1), inventory.EXPIRY.search(line).group(1))

    def test_silent_without_memories(self):
        (self.memory_dir() / "MEMORY.md").write_text("")
        (self.memory_dir() / "a.md").unlink()
        self.assertIsNone(self.run_hook())
        self.assertFalse(self.state_dir.exists())

    def test_counts_memories_missing_from_the_index(self):
        (self.memory_dir() / "MEMORY.md").unlink()
        self.assertIn("1 entries", self.run_hook())

    def test_notifies_once_a_week(self):
        self.assertIn("never reviewed", self.run_hook())
        self.assertIsNone(self.run_hook())
        self.stamp("last-notified", 8)
        self.assertIn("never reviewed", self.run_hook())

    def test_silent_after_a_recent_review(self):
        self.stamp("last-done", 29)
        self.assertIsNone(self.run_hook())

    def test_notifies_again_after_a_month(self):
        self.stamp("last-done", 31)
        self.assertIn("last reviewed 31 days ago", self.run_hook())

    def test_expired_entry_is_reported_even_after_a_recent_review(self):
        self.stamp("last-done", 1)
        self.put(self.memory_dir() / "MEMORY.md", "- [A](a.md)（期限: 2020-01-01）\n")
        self.assertIn("1 expired", self.run_hook())

    def test_failure_is_reported(self):
        self.put(self.home / ".local/state/rule-inventory", "")
        self.assertIn("failed", self.run_hook())


if __name__ == "__main__":
    unittest.main()
