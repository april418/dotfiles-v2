"""dotfiles コマンドと zsh の補完が、install と同じ場所の checkout を先に選ぶことを確かめる。

本物の git で一時ディレクトリに checkout を作る。ネットワークとユーザーの HOME には触れない。
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FILES = Path(__file__).resolve().parents[1] / "ansible/roles/dotfiles/files"


def load_dotfiles():
    # HOME などは読み込み時に決まるので、環境変数を差し替えた後に呼ぶ。
    loader = importlib.machinery.SourceFileLoader("dotfiles_command", str(FILES / "dotfiles"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "dont_write_bytecode", True):
        loader.exec_module(module)
    return module


class CheckoutTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # macOS の一時ディレクトリは symlink の下にあり、git は実体のパスを返す。
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            # zsh は UTF-8 のロケールでないと、適用記録の \uXXXX を文字に戻せない。
            "LC_ALL": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.origin = self.root / "origin"
        self.git(self.root, "init", "-q", "-b", "master", str(self.origin))
        self.commit(self.origin, "one")

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, repo, text, directory="ansible"):
        path = repo / directory / "file"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", text)
        return self.git(repo, "rev-parse", "HEAD")

    def clone(self, path):
        self.git(self.root, "clone", "-q", str(self.origin), str(path))
        return path

    def record(self, repo, commit=None):
        path = self.home / ".local/state/dotfiles/applied.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"repo": str(repo), "commit": commit or self.git(repo, "rev-parse", "HEAD")}
        # record.yml の to_nice_json と同じ書き方。
        path.write_text(json.dumps(data, indent=4, sort_keys=True) + "\n", encoding="utf-8")

    def completion_checkout(self):
        script = 'compdef() { :; }; source <(sed "/^_dotfiles \\"/d" "$1"); _dotfiles_checkout; print -r -- "$REPLY"'
        p = subprocess.run(
            ["zsh", "-fc", script, "zsh", str(FILES / "_dotfiles")], check=True, capture_output=True, text=True
        )
        return p.stdout.strip()

    def assert_checkout(self, expected):
        self.assertEqual(load_dotfiles().locate()[0], str(expected) if expected else None)
        if shutil.which("zsh"):
            self.assertEqual(self.completion_checkout(), str(expected) if expected else "")

    def test_default_path_wins_over_the_record(self):
        default = self.clone(self.home / ".dotfiles")
        self.record(self.clone(self.root / "dev"))
        self.assert_checkout(default)

    def test_dotpath_wins_over_the_default_path_and_the_record(self):
        self.clone(self.home / ".dotfiles")
        self.record(self.clone(self.root / "dev"))
        os.environ["DOTPATH"] = str(self.clone(self.root / "custom"))
        self.assert_checkout(self.root / "custom")

    def test_record_is_used_when_the_default_path_is_missing(self):
        custom = self.clone(self.root / "カスタム")
        self.record(custom)
        self.assert_checkout(custom)

    def test_nothing_found(self):
        self.assert_checkout(None)

    def summaries(self):
        return [n["summary"] for n in load_dotfiles().check_dotfiles()["notices"]]

    def test_same_commit_applied_from_another_checkout_is_not_reported(self):
        self.clone(self.home / ".dotfiles")
        self.record(self.clone(self.root / "dev"))
        self.assertEqual(self.summaries(), [])

    def test_older_commit_applied_from_another_checkout_is_reported(self):
        old = self.git(self.origin, "rev-parse", "HEAD")
        self.commit(self.origin, "two")
        self.clone(self.home / ".dotfiles")
        self.record(self.clone(self.root / "dev"), old)
        self.assertEqual(self.summaries(), ["1 commits not applied"])

    def test_change_only_in_agents_is_reported(self):
        # 最初のコミットには agents/ が無い。
        old = self.git(self.origin, "rev-parse", "HEAD")
        self.commit(self.origin, "two", "agents")
        self.clone(self.home / ".dotfiles")
        self.record(self.clone(self.root / "dev"), old)
        self.assertEqual(self.summaries(), ["1 commits not applied"])

    def test_change_outside_the_deployed_paths_is_not_reported(self):
        old = self.git(self.origin, "rev-parse", "HEAD")
        self.commit(self.origin, "two", "docs")
        self.clone(self.home / ".dotfiles")
        self.record(self.clone(self.root / "dev"), old)
        self.assertEqual(self.summaries(), [])

    def test_commit_only_in_another_checkout_is_reported(self):
        self.clone(self.home / ".dotfiles")
        dev = self.clone(self.root / "dev")
        self.commit(dev, "local")
        self.record(dev)
        self.assertEqual(self.summaries(), ["applied commit not in the checkout"])


if __name__ == "__main__":
    unittest.main()
