"""フック guard-publish.py を、偽の gh で確かめる。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest

from guard_hooks import GuardTest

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


class PublishTest(GuardTest):
    hook = "guard-publish.py"

    def setUp(self):
        super().setUp()
        (self.home / "bin/gh").write_text(GH, encoding="utf-8")
        (self.home / "bin/gh").chmod(0o755)

    def clone(self, folder, url):
        path = self.home / folder
        path.mkdir(parents=True)
        for args in (["init", "-q", "-b", "main"], *([["remote", "add", "origin", url]] if url else [])):
            subprocess.run(["git", *args], cwd=path, env=self.env, check=True, capture_output=True)
        return path

    def publish(self):
        self.git("remote", "add", "origin", "git@github.com:octocat/tool.git")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def commit_as(self, address):
        self.git("-c", f"user.email={address}", "commit", "-q", "--allow-empty", "-m", "x")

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

    def test_address_new_to_the_public_history_is_asked(self):
        self.publish()
        self.commit_as("someone@example.com")
        self.commit_as("1+someone@users.noreply.github.com")
        self.assert_passed("git push", "git push -u origin main", "git push origin HEAD:x", 'git push origin "$B"')
        self.git("branch", "clean")
        self.commit_as("someone@work.example")
        self.assert_asked(
            "git push",
            "git push -u origin main",
            "git push origin +HEAD:x",
            'git push origin "$B"',
            "git push --all",
            "git push https://github.com/octocat/tool.git main",
            says="someone@work.example",
        )
        self.assert_passed(
            "git push origin clean", "git push origin :old", "git push --dry-run", "git push ../mirror.git"
        )
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit_as("someone@work.example")
        self.assert_passed("git push")

    def test_rewritten_author_still_checks_the_committer(self):
        self.publish()
        self.git(
            *("-c", "user.email=someone@work.example", "commit", "-q", "--allow-empty", "-m", "x"),
            *("--author", "Someone <someone@example.com>"),
        )
        self.assert_asked("git push", says="someone@work.example")

    def test_address_of_a_commit_made_by_the_same_command_is_asked(self):
        self.publish()
        self.assert_passed("git commit -qam x && git push")
        self.assert_asked(
            "git -c user.email=someone@work.example commit -qam x && git push",
            "git commit -qam x --author='A <someone@work.example>' && git push",
            "git commit -qam x --author 'A <someone@work.example>' && git push",
            says="someone@work.example",
        )
        self.git("config", "user.email", "someone@work.example")
        self.assert_passed("git push")
        self.assert_asked("git commit -qam x && git push", says="someone@work.example")

    def test_address_known_only_to_a_private_remote_is_asked(self):
        self.publish()
        self.commit_as("someone@work.example")
        self.git("remote", "add", "upstream", "https://github.com/octocat/lib.git")
        self.git("update-ref", "refs/remotes/upstream/main", "HEAD")
        self.assert_passed("git push")
        self.git("remote", "set-url", "upstream", "https://github.com/acme/app.git")
        self.assert_asked("git push", says="someone@work.example")
        self.assert_passed("git push upstream main")

        self.git("remote", "set-url", "--push", "upstream", "https://github.com/octocat/lib.git")
        self.assert_asked("git push upstream main", says="someone@work.example")

    def test_commits_that_cannot_be_pinned_down_are_looked_for_everywhere(self):
        self.publish()
        self.git("branch", "other")
        self.assert_passed("git switch other && git push", "git push origin :", 'git push origin "$B"')
        self.git("switch", "-q", "other")
        self.commit_as("someone@work.example")
        self.git("tag", "v1")
        self.git("switch", "-q", "main")
        self.assert_passed("git push", "git push origin main")
        self.assert_asked(
            "git switch other && git push -u origin HEAD",
            "git checkout other && git push",
            "git cherry-pick other && git push",
            "git reset --hard other && git push",
            "git push origin 'refs/heads/*:refs/heads/*'",
            "git push origin 'refs/tags/*'",
            "git push origin v1",
            "git push --tags",
            "git push --mirror",
            "git push origin :",
            "git push origin +:",
            says="someone@work.example",
        )
        for key, value in (
            ("push.default", "matching"),
            ("remote.origin.push", "refs/heads/*"),
            ("remote.origin.mirror", "1"),
        ):
            self.git("config", key, value)
            self.assert_asked("git push", says="someone@work.example")
            self.git("config", "--unset", key)

    def test_address_that_cannot_be_checked_is_asked(self):
        self.publish()
        self.assert_asked(
            "GIT_AUTHOR_EMAIL=someone@work.example git commit -qam x && git push",
            "export GIT_COMMITTER_EMAIL=someone@work.example; git commit -qam x; git push",
            "git config user.email someone@work.example && git commit -qam x && git push",
            "for d in ../x; do (cd $d && git push); done",
            says="メールアドレスを確かめられなかった",
        )

    def test_many_addresses_and_mailmap(self):
        self.publish()
        self.write(".mailmap", "Someone <someone@example.com> <someone@work.example>\n")
        self.commit_as("someone@work.example")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit_as("someone@work.example")
        self.assert_passed("git push")
        for n in range(5):
            self.commit_as(f"a{n}@work.example")
        self.assert_asked("git push", says="ほか 2 件")

    def test_first_push_to_a_new_public_repository_is_asked(self):
        self.assert_asked("gh repo create octocat/new --public --source . --push", says="someone@example.com")
        self.assert_passed("gh repo create octocat/new --private --source . --push")
        self.clone("other", "")
        for args in (["config", "user.email", "o@work.example"], ["config", "user.name", "O"]):
            subprocess.run(["git", *args], cwd=self.home / "other", env=self.env, check=True)
        subprocess.run(
            ["git", "commit", "-q", "--allow-empty", "-m", "x"], cwd=self.home / "other", env=self.env, check=True
        )
        for source in ("--source ../other", "--source=../other", "-s ../other"):
            self.assert_asked(f"gh repo create octocat/new --public {source} --push", says="o@work.example")

    def test_codex_is_stopped_instead_of_asked(self):
        self.publish()
        self.clone("app", "git@github.com:acme/app.git")
        command = "gh issue comment 1 --body-file ~/app/a.md"
        done = self.run_hook(command, turn_id="1", transcript_path=None)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("自分で流してもらう", done.stderr)
        self.assertEqual(self.run_hook("git push", session="s2", turn_id="1", transcript_path=None).returncode, 0)
        self.commit_as("someone@work.example")
        done = self.run_hook("git push", session="s2", turn_id="1", transcript_path=None)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertIn("someone@work.example", done.stderr)


if __name__ == "__main__":
    unittest.main()
