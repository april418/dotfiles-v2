"""フック guard-banned-commands.py を確かめる。"""

from __future__ import annotations

import unittest

from guard_hooks import GuardTest


class BannedCommandsTest(GuardTest):
    hook = "guard-banned-commands.py"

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

    def test_other_tools_pass(self):
        self.assertEqual(self.run_hook("corepack enable", tool="Read").returncode, 0)

    def test_failure_is_reported_without_stopping(self):
        done = self.run_hook("git pull", tool_input="git pull")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("guard-banned-commands.py が失敗した", done.stderr)


if __name__ == "__main__":
    unittest.main()
