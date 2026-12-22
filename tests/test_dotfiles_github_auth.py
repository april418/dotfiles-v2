"""dotfiles コマンドが GitHub API に渡すトークンを、環境変数、gh のログインの順に選ぶことを確かめる。

gh は一時ディレクトリに置いた偽のスクリプトで代える。ネットワークとユーザーの gh のログインには触れない。
"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_dotfiles_checkout import load_dotfiles


class GithubTokenTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = self.root / "calls"
        patcher = mock.patch.dict(os.environ, {"PATH": os.environ["PATH"], "HOME": str(self.root)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_gh(self, stdout, code=0):
        """呼ばれるたびに calls へ引数を書き、stdout を出して code で終わる gh。"""
        path = self.root / "gh"
        path.write_text(f'#!/bin/sh\necho "$@" >> {self.calls}\nprintf "%s" "{stdout}"\nexit {code}\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def token(self, gh, env=None):
        os.environ.update(env or {})
        module = load_dotfiles()
        with mock.patch.object(module, "find_tool", return_value=gh):
            return module.github_token(), module.github_token()

    def gh_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_environment_wins_over_gh(self):
        gh = self.fake_gh("from-gh")
        self.assertEqual(self.token(gh, {"GH_TOKEN": "from-env"}), ("from-env", "from-env"))
        self.assertEqual(self.gh_calls(), [])

    def test_github_token_wins_over_gh_token(self):
        self.assertEqual(self.token(None, {"GITHUB_TOKEN": "a", "GH_TOKEN": "b"}), ("a", "a"))

    def test_gh_login_is_used_once_without_environment(self):
        gh = self.fake_gh("from-gh")
        self.assertEqual(self.token(gh), ("from-gh", "from-gh"))
        self.assertEqual(self.gh_calls(), ["auth token --hostname github.com"])

    def test_gh_without_login_falls_back_to_no_token(self):
        gh = self.fake_gh("", code=1)
        self.assertEqual(self.token(gh), (None, None))
        self.assertEqual(len(self.gh_calls()), 1)

    def test_no_gh_means_no_token(self):
        self.assertEqual(self.token(None), (None, None))


if __name__ == "__main__":
    unittest.main()
