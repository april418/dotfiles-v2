"""フック guard-publish.py を、偽の gh で確かめる。"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest

from guard_hooks import GuardTest

# 偽の gh。kinds に無いリポジトリは、無いものとして答える。
GH = f"""#!{sys.executable}
import json, os, re, sys
if os.environ.get("GH_DOWN"):
    sys.exit("no network")
kinds = {{
    "octocat/tool": "PUBLIC", "octocat/lib": "PUBLIC", "octocat/toolbox": "PUBLIC",
    "acme/app": "PRIVATE", "acme/billing": "PRIVATE", "acme/toolbox": "PRIVATE", "someone/memo-box": "PRIVATE",
    "deep/ledger": "PRIVATE", "away/archive": "PRIVATE",
    "octocat/secret-plan": "PRIVATE",
}}
if "viewer" in sys.argv[-1]:
    print(json.dumps({{"data": {{"viewer": {{"login": "Someone"}}}}}}))
    sys.exit()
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
    NAMED = "持ち主の名前がある"
    UNCHECKED = "名前があるかを確かめられなかった"

    def setUp(self):
        super().setUp()
        (self.home / "bin/gh").write_text(GH, encoding="utf-8")
        (self.home / "bin/gh").chmod(0o755)
        self.clone("src/app", "git@github.com:acme/app.git")
        self.clone("src/team/billing", "https://github.com/acme/billing.git")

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

    def branch(self, name="topic"):
        """公開側の履歴から、新しいブランチを切り直す。"""
        self.git("switch", "-q", "--force-create", name, "origin/main")

    def assert_asked(self, *commands, says=NAMED):
        for command in commands:
            with self.subTest(command):
                done = self.run_hook(command)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                given = json.loads(done.stdout)["hookSpecificOutput"]
                self.assertEqual(given["permissionDecision"], "ask")
                self.assertIn(says, given["permissionDecisionReason"])
                self.assertNotIn("acme", given["permissionDecisionReason"])

    def test_content_without_private_names_passes(self):
        self.publish()
        self.commit("a.md", "hello\n")
        self.write("body.md", "hello\n")
        self.assert_passed(
            "git push",
            "git push -u origin main",
            "cat ~/src/app/a.txt; git push",
            "gh pr create --title x --body y",
            "gh pr create --title x --body-file body.md",
            "gh pr create --title x --body \"$(cat <<'EOF'\nhello $X\nEOF\n)\"",
            "gh api repos/octocat/tool/issues/1/comments --input - <<'EOF'\n{}\nEOF",
            "cat > new.md <<'EOF'\nhello\nEOF\ngh issue create --title x --body-file new.md",
            "gh gist create README.md",
            'gh pr comment "$N" --body x',
        )

    def test_private_name_in_pushed_commits_is_asked(self):
        self.publish()
        self.commit("old.md", "see acme/app\nhello\n")
        self.assert_asked("git push", "git push origin HEAD:x", "git push --all")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("old.md", "see acme/app\nhello again\n")
        self.commit("old.md", "hello again\n")
        self.assert_passed("git push")

        self.branch()
        self.commit("a.md", "hello\n", message="change\n\nsame as acme/billing")
        self.assert_asked("git push -u origin topic", says="のメッセージ")
        self.branch()
        self.commit("docs/billing.md", "hello\n")
        self.assert_asked("git push -u origin topic")
        self.branch("acme-topic")
        self.assert_asked("git push -u origin HEAD", says="ブランチかタグの名前")
        self.branch()
        self.assert_asked("git push origin HEAD:acme-topic", says="ブランチかタグの名前")

        self.branch()
        self.commit("a.md", "acme\n")
        self.commit("a.md", "hello\n")
        self.assert_asked("git push -u origin topic", says="a.md")
        self.branch()
        self.commit(".gitattributes", "*.lock -diff\n")
        self.commit("a.lock", "acme\n")
        self.assert_asked("git push -u origin topic", says="a.lock")
        self.branch()
        self.git("config", "diff.hide.textconv", "true")
        self.git("config", "diff.external", "true")
        self.commit(".gitattributes", "*.md diff=hide\n")
        self.write("README.md", "acme\n")
        self.assert_asked("git commit -qam x && git push -u origin topic", says="README.md")
        self.commit("README.md", "acme\n")
        self.assert_asked("git push -u origin topic", says="README.md")
        self.git("config", "--unset", "diff.external")
        self.branch()
        self.commit("acme/.gitkeep", "")
        self.assert_asked("git push -u origin topic")
        self.branch()
        self.git("mv", "old.md", "acme.md")
        self.git("commit", "-q", "-m", "rename")
        self.assert_asked("git push -u origin topic")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("acme.md", "hello\n")
        self.git("rm", "-q", "acme.md")
        self.git("commit", "-q", "-m", "remove")
        self.assert_passed("git push -u origin topic")

    def test_private_name_in_branches_and_tags_is_asked(self):
        self.publish()
        self.write("README.md", "hello again\n")
        self.assert_asked(
            "git switch -c acme-topic && git commit -qam x && git push -u origin HEAD",
            "git checkout -b acme-topic && git push -u origin HEAD",
            "git branch -m acme-topic && git push -u origin HEAD",
            "git tag acme-1 && git push origin HEAD",
        )
        self.assert_asked('git switch -c "$B" && git push -u origin HEAD', says=self.UNCHECKED)
        self.git("branch", "acme-topic")
        self.assert_passed("git push", "git push origin main")
        self.assert_asked(
            "git push --all", "git push --mirror", "git push origin 'refs/heads/*:refs/heads/*'", 'git push origin "$B"'
        )
        self.git("branch", "-D", "acme-topic")
        self.assert_passed("git push --tags")
        self.git("tag", "acme-1")
        self.assert_asked("git push --tags")

    def test_private_name_in_a_merge_commit_is_asked(self):
        self.publish()
        self.commit("a.md", "one\n")
        self.git("branch", "other", "HEAD~1")
        self.git("switch", "-q", "other")
        self.commit("a.md", "two\n")
        subprocess.run(["git", "merge", "-q", "main"], cwd=self.repo, env=self.env, check=False, capture_output=True)
        self.stage("a.md", "acme\n")
        self.git("commit", "-q", "-m", "merge")
        self.assert_asked("git push -u origin other", says="a.md")

    def test_private_name_in_commits_made_by_the_same_command_is_asked(self):
        self.publish()
        self.write("new.md", "acme\n")
        self.write("message.txt", "same as acme/app\n")
        self.assert_passed("git commit -qam x && git push")
        self.assert_asked(
            "git add new.md && git commit -qm x && git push",
            "git commit -qam 'same as acme/app' && git push",
            "git commit -qa -F message.txt && git push",
            "git commit -qam \"$(cat <<'EOF'\nsame as acme/app\nEOF\n)\" && git push",
            "git commit -qa -F - <<'EOF' && git push\nsame as acme/app\nEOF",
        )
        self.assert_asked(
            "git stage new.md && git commit -qm x && git push",
            "echo 'see acme/app' >> README.md && git commit -qam x && git push",
            "git tag -a v1 -m 'same as acme/app' && git push origin v1",
            "git tag -a v1 -F message.txt && git push origin v1",
        )
        self.assert_asked('git tag -a v1 -m "$M" && git push origin v1', says=self.UNCHECKED)
        (self.home / "outside").mkdir()
        (self.repo / "new.md").unlink()
        (self.repo / "link").symlink_to("../outside")
        (self.repo / "broken").symlink_to("missing")
        self.clone("repo/nested", "")
        self.assert_passed("git add README.md && git commit -qm x && git push")
        (self.repo / "link-2").symlink_to("../src/acme")
        self.assert_asked("git add . && git commit -qm x && git push")
        (self.repo / "link-2").unlink()
        self.write("README.md", "acme\n")
        self.assert_asked("git commit -qam x && git push", says="README.md")
        (self.repo / "sub").mkdir()
        self.assert_asked("cd sub && git commit -qam x && git push", says="README.md")
        self.write("README.md", "hello\n")
        self.write("sub/new.md", "acme\n")
        self.assert_asked("cd sub && git add new.md && git commit -qm x && git push", says="sub/new.md")

    def test_content_brought_in_by_git_is_asked(self):
        self.publish()
        self.assert_passed("git stash push -- README.md; git commit -qam x; git push")
        self.assert_asked(
            "git stash pop && git commit -qam x && git push",
            "git restore --source other -- a.md && git commit -qam x && git push",
            "git restore --source=other -- a.md && git commit -qam x && git push",
            "git am x.patch && git push",
            "git apply x.patch && git commit -qam x && git push",
            "git add -f ignored.md && git commit -qm x && git push",
            says=self.UNCHECKED,
        )

    def test_private_name_in_text_sent_by_gh_is_asked(self):
        self.publish()
        self.write("body.md", "see acme/app\n")
        self.write("body.json", '{"body": "see acme/app"}')
        self.assert_asked(
            "gh pr create --title x --body 'see acme/app'",
            "gh pr create --title x --body='see acme/app'",
            "gh pr create --title 'same as acme' --body x",
            "gh pr create --title x --body-file body.md",
            "gh pr create --title x --body-file=body.md",
            "gh pr create --title x -Fbody.md",
            f"gh pr create --title x -F {self.repo}/body.md",
            "cd . && gh pr create --title x -F ~/repo/body.md",
            'gh pr create --title x --body "$(cat body.md)"',
            'gh pr create --title x --body "$(< body.md)"',
            'B="$(cat body.md)"; gh pr create --title x --body "$B"',
            "gh pr create --title x --body \"$(cat <<'EOF'\nsee acme/app\nEOF\n)\"",
            "gh pr create --title x --body-file - <<'EOF'\nsee acme/app\nEOF",
            "cat >> body.md <<'EOF'\nhello\nEOF\ngh pr create --title x --body-file body.md",
            "cat > new.md <<'EOF'\nsee acme/app\nEOF\ngh pr create --title x --body-file new.md",
            "gh pr create --title x --body-file - <<'EOF'\nrun $(cat ~/src/acme/a.txt)\nEOF",
            "gh issue close 1 -c 'see acme/app'",
            "gh api repos/octocat/tool/issues/1/comments -f body='see acme/app'",
            "gh api repos/octocat/tool/issues/1/comments -F body=@body.md",
            "gh api repos/octocat/tool/issues/1/comments --field=body=@body.md",
            "gh api repos/octocat/tool/issues/1/comments --input body.json",
            "gh release create v1 --notes-file body.md",
            "gh release create v1 --notes x body.md",
            "gh gist create body.md",
            "gh gist create *.json",
            'curl https://api.github.com/repos/octocat/tool/issues -d \'{"title": "acme"}\'',
            "curl https://api.github.com/repos/octocat/tool/issues --data-binary @body.json",
            "curl -sSd@body.json https://api.github.com/repos/octocat/tool/issues",
            "curl -T body.md 'https://uploads.github.com/repos/octocat/tool/releases/1/assets?name=a'",
            "curl https://api.github.com/repos/octocat/tool/issues --data-urlencode body@body.md",
        )

    def test_option_forms(self):
        """値を取らないオプションの直後と、1 文字のオプションをまとめた形でも、文面とファイルを読む。"""
        self.publish()
        self.write("body.md", "see acme/app\n")
        self.assert_asked(
            "gh pr review 1 --comment --body-file=body.md",
            "gh pr review 1 -c -Fbody.md",
            "gh release create v1 -d --notes-file=body.md",
            "gh pr create --title x -dFbody.md",
            "gh pr merge 1 -sF body.md",
            "gh pr merge 1 -sb 'see acme/app'",
            "gh pr merge 1 -st 'see acme/app'",
            "git commit -q --allow-empty -am'see acme/app' && git push",
        )
        self.assert_passed("gh pr create --title x --body '-Fix it'", "gh pr create --title x --body '--input=x'")

    def test_escaped_text(self):
        """エスケープの直後の名前も、英数字が続いているとはみなさない。"""
        self.publish()
        self.write("body.json", r'{"body": "hello\nacme/app"}')
        self.write("ja.json", json.dumps({"body": "社内のacme/app"}))
        self.write("utf16.md", "")
        (self.repo / "utf16.md").write_bytes("see acme/app".encode("utf-16"))
        self.assert_asked(
            "gh api repos/octocat/tool/issues/1/comments --input body.json",
            "gh api repos/octocat/tool/issues/1/comments --input ja.json",
            r"gh issue create --title x --body $'hello\nacme/app'",
            "gh issue create --title x --body 'https://example.com/?r=%2Facme%2Fapp'",
            "gh issue create --title x --body-file utf16.md",
        )
        self.assert_passed(r"gh issue create --title x --body 'C:\nacmes'")
        self.commit("社内acme.md", "hello\n")
        self.assert_asked("git push")

    def test_heredocs(self):
        self.publish()
        self.write("gen.md", "hello\n")
        self.assert_passed(
            "cat <<'EOF' | gh pr create --title x --body-file - 2>&1 | tail -1\nhello\nEOF",
            "gh pr create --title 'a; b' \\\n  --body-file - <<'EOF'\nhello\nEOF",
            'F=gen.md; cat > "$F" <<\'EOF\'\nhello\nEOF\ngh pr create --title x --body-file "$F"',
        )
        self.assert_asked(
            "gh pr create --title x --body-file - <<'EOF'\nhello\n  EOF\nsee acme/app\nEOF",
            "gh pr create --title x --body-file - <<-EOF\nhello\nsee acme/app\n\tEOF",
            "gh pr create --title x --body-file - <<'EOF-BODY'\nsee acme/app\nEOF-BODY",
            "gh pr create --title x --body-file - <<\\EOF\nsee acme/app\nEOF",
        )
        self.assert_asked(
            "python3 - <<'EOF' > gen.md\nprint(1)\nEOF\ngh pr create --title x --body-file gen.md",
            "python3 - <<'EOF' | gh pr create --title x --body-file -\nprint(1)\nEOF",
            "cat > a.md <<'EOF'\nhello\nEOF\ngit log > gen.md; gh pr create --title x --body-file gen.md",
            "cat > a.md <<'EOF'\nhello\nEOF\ngh issue list | gh pr create --title x --body-file -",
            "cat > a.md <<'EOF'\nhello\nEOF\ngh pr create --title x --body-file \"$F\"",
            "cat > a.md <<'A'; cat > b.md <<'B'\nhello\nA\nsee acme/app\nB\ngh pr create --title x --body-file b.md",
            "gh pr create --title x --body-file - <<'END OF'\nsee acme/app\nEND OF",
            says=self.UNCHECKED,
        )

    def test_which_names_count(self):
        self.publish()
        self.clone("src/toolbox", "git@github.com:acme/toolbox.git")
        self.clone("oss/toolbox", "git@github.com:octocat/toolbox.git")
        self.clone("memo", "git@github.com:someone/memo-box.git")
        self.clone("gone", "git@github.com:vanished/unreadable.git")
        self.clone("plan", "git@github.com:octocat/secret-plan.git")
        self.clone("a/b/c/ledger", "git@github.com:deep/ledger.git")
        self.clone("a/b/c/d/older", "git@github.com:deeper/older-one.git")
        self.clone("Library/archive", "git@github.com:away/archive.git")
        for text in ("the app", "billings", "toolbox", "octocat", "by someone", "prebilling", "older-one", "archive"):
            self.assert_passed(f"gh issue create --title x --body '{text}'")
        for text in (
            "Acme",
            "acme-infra",
            "_billing_",
            "社内のbillingを見る",
            "someone/memo-box",
            "memo-box",
            "unreadable",
            "ledger",
            "secret-plan",
        ):
            self.assert_asked(f"gh issue create --title x --body '{text}'")
        self.write("billing.md", "see billing\n")
        done = self.run_hook("gh issue create --title x --body-file billing.md")
        self.assertIn("ファイル ….md", done.stdout)

    def test_content_that_cannot_be_read_is_asked(self):
        self.publish()
        self.write("body.md", "hello\n")
        self.assert_asked(
            'gh pr create --title x --body "$BODY"',
            'gh pr create --title x --body "$(python3 generate.py)"',
            "gh pr create --title x --body-file missing.md",
            'gh pr create --title x --body-file "$F"',
            "gh pr create --title x --body-file - < body.md",
            "python3 generate.py > body.md && gh pr create --title x --body-file body.md",
            'gh pr create --title x --body "$(cat <<EOF\n$X\nEOF\n)"',
            "gh pr create --title x --body-file - <<EOF\n$(cat a)\nEOF",
            'gh pr create --title x -db"$BODY"',
            "gh issue list | xargs -I{} gh issue comment 1 --body {}",
            "cat body.md | gh gist create",
            "gh gist create < body.md",
            'gh gist create "$F"',
            'gh release upload v1 "$F"',
            'gh label create "$NAME"',
            'curl https://api.github.com/repos/octocat/tool/issues --data-raw "$BODY"',
            'git commit -qam"$M" && git push',
            'git commit -qam x --trailer "See: $T" && git push',
            "gh repo edit --visibility public",
            "gh api -X PATCH repos/acme/app -F private=false",
            "gh api -X PATCH repos/acme/app --input open.json",
            "git subtree push --prefix=a origin b",
            'git commit -qam "$M" && git push',
            says=self.UNCHECKED,
        )
        self.assert_passed(
            'gh pr comment "$N" --body x',
            "gh pr comment 1 --body 'use xargs'",
            'gh pr create --title x --body y --head "$B"',
            'gh api "repos/octocat/tool/issues/$N/comments" -f body=x',
            'curl -H "Authorization: $T" "https://api.github.com/repos/octocat/tool/issues/$N" -d x',
        )
        with (self.repo / "large.md").open("wb") as f:
            f.truncate(20_000_001)
        self.assert_asked("gh pr create --title x --body-file large.md", says=self.UNCHECKED)
        (self.repo / "large.md").unlink()
        self.env["GH_DOWN"] = "1"
        self.assert_asked("gh issue create --title x --body acme", says=self.UNCHECKED)
        del self.env["GH_DOWN"]
        self.clone("empty", "git@github.com:octocat/tool.git")
        self.assert_asked("git -C ../empty push", says="push するコミットを読めない")
        self.git("config", "core.bare", "true")
        self.assert_asked("git commit -qam x && git push", says=self.UNCHECKED)

    def test_writes_to_private_repositories_pass(self):
        self.git("remote", "add", "origin", "https://github.com/acme/app.git")
        self.write("m.graphql", "mutation { x } # acme")
        self.commit("a.md", "acme\n")
        self.assert_passed(
            "git push",
            "git push origin HEAD:x",
            "gh pr create --title x --body acme",
            "gh api repos/{owner}/{repo}/issues/1/comments -f body=acme",
            "gh repo create notes --private",
            "gh api graphql -f query='mutation($i: ID!) { x }' -f i=I_privateissue",
            "gh api graphql -f query='query($n: Int!) { x }' -F n=$N",
            "cd . && git push",
        )
        self.assert_asked(
            "gh issue comment 1 -R octocat/tool --body acme",
            "gh pr create --draft -Roctocat/tool --title x --body acme",
            "gh release create v1 --latest --repo=octocat/tool --notes acme",
            "gh issue comment https://github.com/octocat/tool/issues/1 --body acme",
            "gh api repos/octocat/tool/issues/1/comments -f body=acme",
            "git push https://github.com/octocat/tool.git",
            "gh gist create README.md --desc acme",
            "gh repo create octocat/new --public --source . --push --description acme",
            "gh issue comment 1 -R octocat/gone --body acme",
            'gh issue comment 1 -R "$REPO" --body acme',
            "git push git@example.com:a/b.git",
            'bash -c "gh issue comment 1 -R octocat/tool --body acme"',
            "git clone https://github.com/octocat/tool w && cd w && gh issue create --title x --body acme",
            "gh pr revert 1 -R octocat/tool --body acme",
            "curl -X POST https://api.github.com/repos/octocat/tool/issues -d acme",
            'gh api graphql -f query="$(cat m.graphql)"',
            "gh api graphql -F query=@m.graphql",
            'gh api graphql -f query=\'mutation { addComment(input: {subjectId: "I_publicissue", body: "acme"}) { x } }\'',
        )
        self.assert_asked(
            'cd "$D" && git push',
            'git -C "$D" push',
            "git remote set-url origin https://github.com/octocat/tool && git push",
            "gh api graphql -f query='mutation($i: ID!) { x }' -f i=$ID",
            says=self.UNCHECKED,
        )

    def test_commands_that_send_nothing_pass(self):
        self.publish()
        self.commit("a.md", "acme\n")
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
        self.assert_asked("gh pr merge 1 --body acme", "gh issue close 1 -c acme", "gh issue close 1 --comment=acme")

    def test_graphql_query_read_from_a_file_is_judged_by_its_content(self):
        self.publish()
        self.write("q.graphql", 'query($owner: String!) { repository(owner: $owner, name: "app") { id } }\n')
        self.write("m.graphql", "mutation { x }\n")
        self.assert_passed(
            'gh api graphql -F owner=acme -f query="$(cat q.graphql)"',
            'gh api graphql -F owner=acme -f query="$(< q.graphql)"',
            "gh api graphql -F owner=acme -F query=@q.graphql",
            'gh api graphql -f query="$(cat <<\'EOF\'\nquery { repository(owner: "acme", name: "app") { id } }\nEOF\n)"',
        )
        self.assert_asked(
            'gh api graphql -F owner=acme -f query="$(cat m.graphql)"',
            "gh api graphql -F owner=acme -F query=@m.graphql",
            # 同じコマンドで書き換えるファイルは、フックの時点の中身で決めない。
            'echo "mutation { x }" > q.graphql; gh api graphql -F owner=acme -f query="$(cat q.graphql)"',
            'F=q.graphql; echo "mutation { x }" > "$F"; gh api graphql -F owner=acme -F query=@"$F"',
            'gh api graphql -F owner=acme -f query="$(cat gone.graphql)"',
            "gh api graphql -F owner=acme -F query=@-",
            'gh api graphql -F owner=acme -f query="$(cat q$N.graphql)"',
            'gh api graphql -F owner=acme -f query="$(cat <<EOF\n$Q\nEOF\n)"',
            says="公開されうる場所",
        )

    def test_every_remote_is_a_possible_target(self):
        self.git("remote", "add", "origin", "https://github.com/acme/app.git")
        self.git("remote", "add", "upstream", "https://github.com/octocat/tool.git")
        self.commit("a.md", "acme\n")
        self.assert_asked("gh issue comment 1 --body acme")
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
        command = "gh issue comment 1 --body acme"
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
