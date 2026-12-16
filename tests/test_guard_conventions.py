"""フック guard-conventions.py を、一時的なリポジトリと PreToolUse の入力で確かめる。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "ansible/roles/claude/files/hooks/guard-conventions.py"

# 偽の gh。公開なのは octocat/tool と octocat/lib、公開でないのは acme/app で、ほかは無いものとして答える。
GH = f"""#!{sys.executable}
import json, os, re, sys
if os.environ.get("GH_DOWN"):
    sys.exit("no network")
kinds = {{"octocat/tool": "PUBLIC", "octocat/lib": "PUBLIC", "acme/app": "PRIVATE"}}
if "nodes(ids" in " ".join(sys.argv):
    owners = {{"I_publicissue": "octocat/tool", "I_privateissue": "acme/app"}}
    ids = [a[6:] for a in sys.argv if a.startswith("ids[]=")]
    nodes = [i in owners and {{"repository": {{"nameWithOwner": owners[i]}}}} or None for i in ids]
    print(json.dumps({{"data": {{"nodes": nodes}}}}))
    sys.exit()
found = re.findall(r'(r\\d+): repository\\(owner: "(.*?)", name: "(.*?)"\\)', sys.argv[-1])
seen = {{k: kinds.get(o + "/" + n) for k, o, n in found}}
print(json.dumps({{"data": {{k: v and {{"visibility": v}} for k, v in seen.items()}}}}))
sys.exit(None in seen.values())
"""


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
            "TMPDIR": str(self.home / "tmp"),
            "PATH": f"{self.home / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        (self.home / "tmp").mkdir()
        (self.home / "bin").mkdir()
        (self.home / "bin/gh").write_text(GH, encoding="utf-8")
        (self.home / "bin/gh").chmod(0o755)
        self.transcript = self.home / ".claude/projects/-repo/s1.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text("", encoding="utf-8")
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

    def run_hook(self, command, session="s1", tool="Bash", **more):
        payload = {
            "session_id": session,
            "transcript_path": str(self.transcript),
            "cwd": str(self.repo),
            "tool_name": tool,
            "tool_input": {"command": command},
            **more,
        }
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

    # ---- 公開するリポジトリへの書き込み ----

    def clone(self, folder, url):
        path = self.home / folder
        path.mkdir(parents=True)
        for args in (["init", "-q", "-b", "main"], *([["remote", "add", "origin", url]] if url else [])):
            subprocess.run(["git", *args], cwd=path, env=self.env, check=True, capture_output=True)
        return path

    def publish(self):
        self.git("remote", "add", "origin", "git@github.com:octocat/tool.git")

    def record(self, name="Read", agent="", **given):
        block = {"type": "tool_use", "id": "t", "name": name, "input": given}
        entry = {"type": "assistant", "cwd": str(self.repo), "message": {"content": [block]}}
        path = self.transcript.with_suffix("") / "subagents" / agent if agent else self.transcript
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def assert_asked(self, *commands, says="公開でないリポジトリ", session="s1"):
        for command in commands:
            with self.subTest(command):
                done = self.run_hook(command, session=session)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                given = json.loads(done.stdout)["hookSpecificOutput"]
                self.assertEqual(given["permissionDecision"], "ask")
                self.assertIn(says, given["permissionDecisionReason"])
                self.assertNotIn("acme", given["permissionDecisionReason"])

    def test_session_in_public_repositories_passes(self):
        self.publish()
        self.clone("oss", "https://github.com/octocat/lib.git")
        self.record(file_path=str(self.home / "oss/a.txt"))
        self.record("Bash", command="gh issue list -R octocat/lib")
        self.assert_passed("git push", "gh pr create --title x --body y", "gh gist create README.md")

    def test_touching_a_private_repository_asks(self):
        self.publish()
        self.clone("src/app", "git@github.com:acme/app.git")
        touches = (
            ("Read", {"file_path": str(self.home / "src/app/a.txt")}),
            ("Bash", {"command": "cat ~/src/app/a.txt"}),
            ("Bash", {"command": 'cat "$HOME/src/app/a.txt"'}),
            ("Bash", {"command": "ls ../src/app"}),
            ("Bash", {"command": "ls ~/src"}),
            ("Bash", {"command": "git -C ~/src/app/deleted log"}),
            ("Bash", {"command": "gh issue list -R acme/app"}),
            ("Bash", {"command": "gh api repos/acme/app/issues"}),
            ("Bash", {"command": "gh repo view acme/app"}),
            ("Bash", {"command": "gh issue list -Racme/app"}),
            ("Bash", {"command": "for r in $(cat l); do gh issue list -R $r; done"}),
            ("Bash", {"command": 'gh api "repos/acme/$R/issues"'}),
            ("Bash", {"command": 'gh api graphql -f query=\'{ repository(owner: "acme", name: "app") { id } }\''}),
            ("Bash", {"command": "gh api graphql -F owner=acme -F name=app -f query='query { x }'"}),
            ("Bash", {"command": "curl https://api.github.com/repos/acme/app"}),
            ("Bash", {"command": "python3 - <<'E'\nopen('~/src/app/a.txt')\nE"}),
            ("Bash", {"command": "cat ~/.claude/projects/*/memory/*.md"}),
            ("Bash", {"command": "grep -rn x ~/.claude/projects"}),
            ("Glob", {"pattern": str(self.home / "src/app/**/*.ts")}),
            ("Bash", {"command": "git clone https://github.com/acme/app.git"}),
            ("WebFetch", {"url": "https://github.com/acme/app/pull/1"}),
            ("mcp__github__get_issue", {"owner": "acme", "repo": "app"}),
            ("Read", {"file_path": str(self.home / ".claude/projects/-work-app/memory/a.md")}),
        )
        for n, (name, given) in enumerate(touches):
            with self.subTest(given):
                self.transcript.write_text("", encoding="utf-8")
                self.record(name, **given)
                self.assert_asked("git push", session=f"touch-{n}")

    def test_mentioning_a_private_repository_passes(self):
        self.publish()
        self.record("Write", file_path=str(self.repo / "a.md"), content="https://github.com/acme/app")
        self.record("Bash", command="cat > a.md <<'E'\nhttps://github.com/acme/app\ngh issue list -R acme/app\nE")
        self.record("Bash", command="gh repo create acme/later --public")
        self.clone("src/app", "git@github.com:acme/app.git")
        self.record("Bash", command="cat > a.md <<'E'\n~/src\nE")
        self.record("Bash", command="git commit -m 'describe ~/src layout'")
        self.record("Bash", command="gh repo clone octocat/lib /tmp/work/lib")
        for page in ("orgs/community/discussions/1", "advisories/GHSA-1", "marketplace/actions/x"):
            self.record("WebFetch", url=f"https://github.com/{page}")
        self.assert_passed("git push")

    def test_own_records_and_scratch_repositories_pass(self):
        self.publish()
        slug = re.sub("[^A-Za-z0-9]", "-", str(self.repo))
        self.record(file_path=str(self.home / f".claude/projects/{slug}/memory/a.md"))
        self.record(file_path=str(self.home / f".claude/session-state/{slug}--claude-worktrees-x.md"))
        self.clone("tmp/trial", "")
        self.record(file_path=str(self.home / "tmp/trial/a.txt"))
        self.assert_passed("git push")
        self.clone("notes", "")
        self.record(file_path=str(self.home / "notes/a.txt"))
        self.assert_asked("git push")

    def test_current_command_and_subagents_count(self):
        self.publish()
        self.clone("app", "git@github.com:acme/app.git")
        self.assert_asked("gh issue comment 1 --body-file ~/app/a.md", session="now")
        self.record(agent="agent-1.jsonl", file_path=str(self.home / "app/a.txt"))
        self.assert_asked("git push", session="agent")

    def test_later_touch_is_seen_and_remembered(self):
        self.publish()
        self.clone("app", "git@github.com:acme/app.git")
        self.assert_passed("git push")
        saved = "".join(p.read_text(encoding="utf-8") for p in self.home.glob("tmp/claude-session-scope-*/*"))
        self.assertNotIn(str(self.home), saved)
        self.record(file_path=str(self.home / "app/a.txt"))
        self.assert_asked("git push")
        self.transcript.write_text("", encoding="utf-8")
        self.assert_asked("git push")
        saved = "".join(p.read_text(encoding="utf-8") for p in self.home.glob("tmp/claude-session-scope-*/*"))
        self.assertNotIn("acme", saved)
        self.assertNotIn(str(self.home / "app"), saved)

    def test_writes_to_private_repositories_pass(self):
        self.git("remote", "add", "origin", "https://github.com/acme/app.git")
        self.assert_passed(
            "git push",
            "git push origin HEAD:x",
            "gh pr create --title x --body y",
            "gh api repos/{owner}/{repo}/issues/1/comments -f body=x",
            "gh repo create notes --private",
            "gh api graphql -f query='mutation($i: ID!) { x }' -f i=I_privateissue",
            "gh api graphql -f query='query($n: Int!) { x }' -F n=$N",
            "cd . && git push",
        )
        self.assert_asked(
            "gh issue comment 1 -R octocat/tool --body x",
            "gh issue comment https://github.com/octocat/tool/issues/1 --body x",
            "gh api repos/octocat/tool/issues/1/comments -f body=x",
            "git push https://github.com/octocat/tool.git",
            "gh gist create README.md",
            "gh repo create octocat/new --public --source . --push",
            "gh repo edit --visibility public",
            "gh api -X PATCH repos/acme/app -F private=false",
            "gh issue comment 1 -R octocat/gone --body x",
            'gh issue comment 1 -R "$REPO" --body x',
            "git push git@example.com:a/b.git",
            'bash -c "gh issue comment 1 -R octocat/tool --body x"',
            'cd "$D" && git push',
            "git clone https://github.com/octocat/tool w && cd w && gh issue create --title x --body y",
            "git remote set-url origin https://github.com/octocat/tool && git push",
            "gh pr revert 1 -R octocat/tool --body x",
            "git subtree push --prefix=a origin b",
            "curl -X POST https://api.github.com/repos/octocat/tool/issues -d '{}'",
            'gh api graphql -f query="$(cat m.graphql)"',
            "gh api graphql -F query=@m.graphql",
            "gh api graphql -f query='mutation { addComment(input: {subjectId: \"I_publicissue\"}) { x } }'",
            "gh api graphql -f query='mutation($i: ID!) { x }' -f i=$ID",
        )

    def test_commands_that_send_nothing_pass(self):
        self.publish()
        self.record("Bash", command="gh issue list -R acme/app")
        self.assert_passed(
            "git push --dry-run",
            "git push origin --delete old",
            "git push ../mirror.git",
            "gh issue list --search x",
            "gh api repos/octocat/tool/issues",
            "gh api graphql -f query='query { viewer { login } }'",
            "gh pr create --help",
            "gh pr merge 1 --merge --delete-branch",
            "gh issue close 1 --reason completed",
        )
        self.assert_asked("gh pr merge 1 --body x", "gh issue close 1 -c x", "gh issue close 1 --comment=x")

    def test_every_remote_is_a_possible_target(self):
        self.git("remote", "add", "origin", "https://github.com/acme/app.git")
        self.git("remote", "add", "upstream", "https://github.com/octocat/tool.git")
        self.assert_asked("gh issue comment 1 --body x")
        self.assert_passed("git push")
        self.git("remote", "set-url", "--add", "--push", "origin", "https://github.com/acme/app.git")
        self.git("remote", "set-url", "--add", "--push", "origin", "https://github.com/octocat/tool.git")
        self.assert_asked("git push")

    def test_what_cannot_be_checked_is_asked(self):
        self.publish()
        self.env["GH_DOWN"] = "1"
        self.assert_asked("git push", says="確かめられなかった")
        del self.env["GH_DOWN"]
        self.assert_passed("git push")
        (self.home / "bin/git").write_text("#!/bin/sh\nexec sleep 20\n", encoding="utf-8")
        (self.home / "bin/git").chmod(0o755)
        self.assert_asked("git push", says="確かめられなかった")
        (self.home / "bin/git").unlink()
        self.transcript.unlink()
        self.assert_asked("git push", says="確かめられなかった")

    def test_codex_is_stopped_instead_of_asked(self):
        self.publish()
        self.clone("app", "git@github.com:acme/app.git")
        command = "gh issue comment 1 --body-file ~/app/a.md"
        done = self.run_hook(command, turn_id="1", transcript_path=None)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("自分で流してもらう", done.stderr)
        self.assertEqual(self.run_hook("git push", session="s2", turn_id="1", transcript_path=None).returncode, 0)

    # ---- 共通 ----

    def test_other_tools_pass(self):
        self.assertEqual(self.run_hook("corepack enable", tool="Read").returncode, 0)


if __name__ == "__main__":
    unittest.main()
