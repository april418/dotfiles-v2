"""フック guard-pnpm-overrides.py を確かめる。"""

from __future__ import annotations

import unittest

from guard_hooks import GuardTest


class PnpmOverridesTest(GuardTest):
    hook = "guard-pnpm-overrides.py"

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


if __name__ == "__main__":
    unittest.main()
