"""フック guard-conventions.py を、一時的なリポジトリと PreToolUse の入力で確かめる。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks/guard-conventions.py"


class GuardConventionsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "XDG_"))},
            "HOME": str(self.home),
            "TMPDIR": str(self.home),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Someone")
        self.git("config", "user.email", "someone@example.com")
        self.commit("README.md", "hello\n")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def stage(self, name, content):
        self.write(name, content)
        self.git("add", name)

    def commit(self, name, content, message="change"):
        self.stage(name, content)
        self.git("commit", "-q", "-m", message)

    def run_hook(self, command, session="s1", tool="Bash"):
        payload = {"session_id": session, "cwd": str(self.repo), "tool_name": tool, "tool_input": {"command": command}}
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_passed(self, *commands):
        for command in commands:
            with self.subTest(command):
                done = self.run_hook(command)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def assert_stopped(self, *commands, says="止めた"):
        for command in commands:
            with self.subTest(command):
                done = self.run_hook(command)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn(says, done.stderr)

    # ---- corepack ----

    def test_corepack_is_stopped(self):
        self.assert_stopped(
            "corepack enable",
            "corepack pnpm install",
            "nvm exec 22 corepack enable",
            "mise exec node@22 -- corepack enable",
            "env -u FOO corepack enable",
            "timeout -s KILL 10 corepack enable",
            "FOO=1 corepack pnpm install",
            "cd sub && corepack pnpm install",
            "npx -y corepack@latest pnpm install",
            "pnpm dlx corepack enable",
            "sudo corepack enable",
            'bash -c "corepack enable"',
            "node ~/.cache/node/corepack/v1/pnpm/11.0.0/bin/pnpm.cjs install",
            "~/.cache/node/corepack/v1/pnpm/11.0.0/bin/pnpm.cjs install",
            says="corepack を使わない",
        )

    def test_mentioning_corepack_passes(self):
        self.assert_passed(
            "grep -rn corepack .",
            "ls ~/.cache/node/corepack",
            "which corepack",
            "corepack disable",
            "command -v corepack",
            "command -V corepack && pnpm -v",
            'echo "corepack enable"',
            "pnpm install",
        )

    # ---- マージコミット ----

    def test_update_branch_needs_rebase(self):
        self.assert_stopped(
            "gh pr update-branch",
            "gh pr update-branch 12",
            "gh pr update-branch 12 --repo acme/app",
            "gh -R acme/app pr update-branch 12",
            "for n in 1 2; do gh pr update-branch $n; done",
            "gh api -X PUT repos/acme/app/pulls/12/update-branch",
            says="update-branch",
        )
        self.assert_passed(
            "gh pr update-branch 12 --rebase",
            "gh pr update-branch --rebase 12",
            "gh pr update-branch 12 --rebase=true",
            "gh pr update-branch --help",
            "gh pr view 12",
            'echo "gh pr update-branch 12"',
        )

    def test_pull_needs_rebase_or_ff_only(self):
        self.assert_stopped(
            "git pull",
            "git pull origin main",
            "git pull --no-rebase",
            "git pull --rebase=false origin main",
            "git pull --rebase=no",
            "git pull --rebase --no-rebase",
            "git pull --no-ff origin main",
            "git -C . pull --ff",
            says="git pull",
        )
        self.assert_passed(
            "git pull --rebase origin main",
            "git pull -r",
            "git pull --rebase=merges",
            "git pull --ff-only origin main",
            "git pull --help",
        )

    def test_merge_behind_global_options_is_stopped(self):
        self.assert_stopped("git -C . merge main", "git merge main", says="git merge")
        self.assert_passed("git merge-base main HEAD", "git -C . merge --abort", "git log --merges", "gh pr merge 12")

    # ---- pnpm の overrides ----

    def test_override_in_package_json_is_stopped(self):
        self.stage("package.json", {"pnpm": {"overrides": {"left-pad": "1.3.0"}}})
        self.assert_stopped("git commit -m x", "git commit -qm x", says="package.json の pnpm.overrides に left-pad")

    def test_override_is_seen_before_it_is_staged(self):
        self.write("app/package.json", {"pnpm": {"overrides": {"left-pad": "1.3.0"}}})
        self.assert_passed("git commit -m x", "git commit -qm x")
        self.assert_stopped("git add -A && git commit -m x", says="app/package.json")
        self.git("add", "-N", "app/package.json")
        self.assert_stopped("git commit -am x", "git commit -m x app/package.json", says="app/package.json")

    def test_changes_outside_the_commit_are_not_seen(self):
        self.write("package.json", {"pnpm": {"overrides": {"left-pad": "1.3.0"}}})
        self.write("README.md", "more\n")
        self.assert_passed("git add README.md && git commit -m x", "git commit -m x README.md", "git commit -am x")
        self.assert_stopped("git add . && git commit -m x", "git add $F && git commit -m x", says="left-pad")
        self.git("add", "package.json")
        self.assert_passed("git commit -m x README.md")
        self.assert_stopped("git commit -i -m x README.md", says="left-pad")

    def test_child_package_follows_the_root_declaration(self):
        self.commit("package.json", {"packageManager": "pnpm@9.15.9"})
        self.stage("app/package.json", {"pnpm": {"overrides": {"a": "1.0.0"}}})
        self.assert_passed("git commit -m x")

    def test_changing_an_override_in_package_json_is_stopped(self):
        self.commit("package.json", {"pnpm": {"overrides": {"a": "1.0.0", "b": "1.0.0"}}})
        self.stage("package.json", {"name": "x", "pnpm": {"overrides": {"a": "1.0.0", "b": "1.0.0"}}})
        self.assert_passed("git commit -m x")
        self.stage("package.json", {"pnpm": {"overrides": {"a": "1.0.1", "b": "1.0.0"}}})
        self.assert_stopped("git commit -m x", says="a を書いている")

    def test_moving_overrides_to_the_workspace_passes(self):
        self.commit("package.json", {"pnpm": {"overrides": {"a": "1.0.0", "b": "1.0.0"}}})
        self.stage("pnpm-workspace.yaml", "overrides:\n  a: 1.0.0\n")
        self.assert_stopped("git commit -m x", says="残ったまま")
        self.stage("package.json", {"name": "x"})
        self.assert_passed("git commit -m x")

    def test_projects_that_do_not_read_the_workspace_pass(self):
        for declared, code in (
            ("pnpm@9.15.9", 0),
            ("pnpm@10.4.1", 0),
            ("yarn@4.0.0", 0),
            ("pnpm@10.5.0", 2),
            ("pnpm@11.28.5+sha512.abc", 2),
        ):
            with self.subTest(declared):
                self.stage("package.json", {"packageManager": declared, "pnpm": {"overrides": {"a": "1.0.0"}}})
                self.assertEqual(self.run_hook("git commit -m x").returncode, code)
        engines = {"packageManager": {"name": "pnpm", "version": "^9.0.0"}}
        self.stage("package.json", {"devEngines": engines, "pnpm": {"overrides": {"a": "1.0.0"}}})
        self.assert_passed("git commit -m x")

    def test_unbounded_override_is_asked_once(self):
        self.stage("pnpm-workspace.yaml", "packages:\n  - .\noverrides:\n  # 理由\n  'js-yaml@4': '>=4.1.0'\n")
        self.assert_stopped("git commit -m x", says="js-yaml@4: >=4.1.0 には上限が無く")
        self.assert_passed("git commit -m x")
        self.assertEqual(self.run_hook("git commit -m x", session="s2").returncode, 2)
        self.stage("pnpm-workspace.yaml", "overrides:\n  'js-yaml@4': '>=4.2.0'\n")
        self.assert_stopped("git commit -m x", says=">=4.2.0")

    def test_bounded_overrides_pass(self):
        values = ("4.1.0", "^4.1.0", "'>=4.1.0 <5'", '">=4.1.0 <5 || ^6"', "npm:other@1", "'catalog:'", "'-'", "$a")
        for value in values:
            with self.subTest(value):
                self.stage("pnpm-workspace.yaml", f"overrides:\n  a: {value} # 理由\n\npackages:\n  - .\n")
                self.assertEqual(self.run_hook("git commit -m x").stderr, "")

    def test_another_selector_for_the_same_package_is_asked(self):
        self.commit("pnpm-workspace.yaml", "overrides:\n  'js-yaml@4': 4.1.1\n  '@x/y@>=1 <2': 1.9.0\n")
        self.stage(
            "pnpm-workspace.yaml", "overrides:\n  'js-yaml@4': 4.1.1\n  '@x/y@>=1 <2': 1.9.0\n  'js-yaml@5': 5.2.2\n"
        )
        self.assert_stopped("git commit -m x", says="同じパッケージの override js-yaml@4")
        self.stage("pnpm-workspace.yaml", "overrides:\n  'js-yaml@4': 4.1.2\n  '@x/y@>=1 <2': 1.9.0\n  '@x/z': 2.0.0\n")
        self.assert_passed("git commit -m x")

    def test_first_versioned_selector_is_asked(self):
        self.stage("pnpm-workspace.yaml", "overrides:\n  'js-yaml@4.1.0': 4.1.1\n")
        self.assert_stopped("git commit -m x", says="js-yaml@4.1.0 のセレクタは")
        self.assert_passed("git commit -m x")

    # ---- 公開するリポジトリの語 ----

    def publish(self, url="git@github.com:octocat/tool.git", terms=("acme-corp", "b.js", "corp.example")):
        self.write("../.config/claude-guards/private-terms.json", {"repos": ["octocat/*"], "terms": list(terms)})
        self.git("remote", "add", "origin", url)
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def test_private_word_in_a_pushed_commit_is_stopped(self):
        self.publish()
        self.commit("a.txt", "for Acme-Corp\n")
        sha = self.git("rev-parse", "--short", "HEAD").strip()
        self.assert_stopped("git push", "git push -u origin main", "git push origin HEAD:x", says=f"{sha} の差分: acme")

    def test_private_word_outside_the_diff_is_stopped(self):
        self.publish()
        self.commit("a.txt", "ok\n", message="fix: acme-corp のため")
        self.assert_stopped("git push", says="メッセージ: acme-corp")
        self.git("commit", "-q", "--amend", "-m", "ok", "--author", "S <s@corp.example>")
        self.assert_stopped("git push", says="作者とコミッター: corp.example")
        self.git("commit", "-q", "--amend", "--reset-author", "-m", "ok")
        self.assert_passed("git push")
        self.assert_stopped("git push origin HEAD:acme-corp-fix", says="ブランチ名")

    def test_removed_and_published_words_pass(self):
        self.commit("a.txt", "acme-corp\n")
        self.publish()
        self.commit("a.txt", "lib.js\n")
        self.assert_passed("git push", "git push --dry-run", "git push origin --delete acme-corp")

    def test_file_names_are_checked_only_when_new(self):
        self.commit("acme-corp.txt", "1\n")
        self.publish()
        self.commit("acme-corp.txt", "2\n")
        self.assert_passed("git push")
        self.git("mv", "README.md", "acme-corp.md")
        self.git("commit", "-q", "-m", "rename")
        self.assert_stopped("git push", says="差分: acme-corp")

    def test_empty_file_name_is_checked(self):
        self.publish()
        self.commit("acme-corp.bin", "")
        self.assert_stopped("git push", says="差分: acme-corp")

    def test_commit_reached_only_by_a_tag_is_checked(self):
        self.publish()
        self.git("switch", "-q", "--detach")
        self.commit("a.txt", "acme-corp\n")
        self.git("tag", "v1")
        self.git("switch", "-q", "main")
        self.assert_passed("git push")
        self.assert_stopped("git push --tags", "git push origin v1", says="差分: acme-corp")

    def test_word_added_in_a_merge_commit_is_stopped(self):
        self.publish()
        self.git("switch", "-q", "-c", "side")
        self.commit("b.txt", "side\n")
        self.git("switch", "-q", "main")
        self.commit("c.txt", "main\n")
        self.git("merge", "-q", "--no-commit", "side")
        self.commit("d.txt", "acme-corp\n")
        self.assert_stopped("git push", says="差分: acme-corp")

    def test_commit_and_push_in_one_command_are_split(self):
        self.publish()
        self.assert_stopped(
            "git commit --allow-empty -m x && git push",
            "git switch side && git push",
            "gh repo create octocat/new --public --source . --push",
            says="別のコマンドに分ける",
        )

    def test_gh_writes_are_checked(self):
        self.publish()
        self.write("body.md", "acme-corp の障害\n")
        self.assert_stopped(
            'gh pr create --title x --body "acme-corp"',
            "gh pr create --title x --body-file body.md",
            "gh pr create --title x --body-file=body.md",
            'gh pr create --title x --body "$(cat body.md)"',
            "gh pr create --title x --body-file - < body.md",
            "gh issue comment 1 -F- <body.md",
            "gh workflow run x.yml -f name=acme-corp",
            "gh api graphql -f query='mutation { addComment(input: {body: \"acme-corp\"}) { clientMutationId } }'",
            "gh pr create --title x --body-file - <<'E'\nacme-corp\nE",
            "gh issue comment 1 --repo octocat/other --body acme-corp",
            "gh api repos/octocat/tool/issues/1/comments -f body=acme-corp",
            "gh api repos/octocat/tool/issues/1/comments -F body=@body.md",
            "gh gist create body.md",
            says="acme-corp",
        )
        self.assert_passed(
            "gh pr create --title x --body ok",
            "gh issue list --search acme-corp",
            "gh api repos/octocat/tool/issues",
            "gh api graphql -f query='query { search(query: \"acme-corp\") { issueCount } }'",
            "gh repo create notes --private --description acme-corp",
            "gh pr comment https://github.com/acme-corp/app/pull/1 --body ok",
            "gh issue comment 1 --repo acme-corp/app --body acme-corp",
        )

    def test_other_repositories_are_not_checked(self):
        self.publish(url="https://github.com/acme-corp/app.git")
        self.commit("a.txt", "acme-corp\n")
        self.assert_passed("git push", "gh pr create --title x --body acme-corp")
        self.assert_stopped(
            "gh issue comment https://github.com/octocat/tool/issues/1 --body acme-corp",
            "gh pr create -R octocat/tool --body acme-corp",
            says="octocat/tool",
        )

    def test_without_the_list_words_are_not_checked(self):
        self.git("remote", "add", "origin", "git@github.com:octocat/tool.git")
        self.commit("a.txt", "acme-corp\n")
        self.assert_passed("git push", "gh pr create --title x --body acme-corp")

    def test_broken_list_is_reported_without_stopping(self):
        self.publish()
        self.write("../.config/claude-guards/private-terms.json", "{")
        done = self.run_hook("git push")
        self.assertEqual(done.returncode, 1)
        self.assertIn("guard-conventions が失敗した", done.stderr)
        self.assert_stopped("corepack enable", "git -C . merge x", "gh pr update-branch 1", "git pull")

    # ---- 共通 ----

    def test_other_tools_pass(self):
        self.assertEqual(self.run_hook("corepack enable", tool="Read").returncode, 0)


if __name__ == "__main__":
    unittest.main()
