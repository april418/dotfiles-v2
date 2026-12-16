"""Codex の config.toml を書き換える turn_off_telemetry.py を、一時ファイルで確かめる。"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None

SCRIPT = Path(__file__).resolve().parent.parent / "ansible/roles/codex/files/turn_off_telemetry.py"


@unittest.skipIf(tomllib is None, "tomllib は Python 3.11 から")
class TurnOffTelemetryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.toml"

    def run_script(self, *options):
        command = [sys.executable, str(SCRIPT), *options, str(self.path), "analytics", "feedback"]
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout

    def test_turns_off_every_form(self):
        forms = {
            "無し": "",
            "ほかの節だけ": 'model = "x"\n\n[tui]\nenabled = true',
            "節": "[analytics]\nenabled = true\n\n[feedback]\nenabled = true\n",
            "enabled の無い節": "[analytics]\n# enabled = true turns it on\n\n[feedback]\n",
            "字下げ": "  [analytics]\n  enabled = true\n",
            "引用符つき": '["analytics"]\n"enabled" = true\n',
            "ドットつきのキー": "analytics.enabled = true\n",
            "インライン": "feedback = { enabled = true }\n",
            "文字列の中の節": 'note = """\n[analytics]\nenabled = true\n"""\n',
            "行頭が角括弧の配列": "[feedback]\nitems = [\n[1],\n]\n",
            "別の節の同じ名前": "[features]\nfeedback = true\n\n[profiles.work]\nanalytics.enabled = true\n",
            "CRLF": "[analytics]\r\nenabled = true\r\n",
        }
        for name, before in forms.items():
            with self.subTest(name):
                self.path.write_bytes(before.encode())
                self.run_script()
                expected = tomllib.loads(before)
                for section in ("analytics", "feedback"):
                    expected.setdefault(section, {})["enabled"] = False
                after = self.path.read_bytes().decode()
                self.assertEqual(tomllib.loads(after), expected)
                self.assertEqual(before.count("#"), after.count("#"))
                self.assertEqual("\r\n" in before, "\r\n" in after)
                self.assertEqual(self.run_script(), "")

    def test_leaves_what_it_cannot_edit(self):
        for before in ("[analytics\n", "analytics = 1\nfeedback.enabled = false\n"):
            with self.subTest(before):
                self.path.write_text(before)
                self.assertIn("skipped: analytics: ", self.run_script())
                self.assertEqual(self.path.read_text(), before)

    def test_check_does_not_write(self):
        self.assertEqual(self.run_script("--check"), "changed: analytics\nchanged: feedback\n")
        self.assertFalse(self.path.exists())

    def test_keeps_link_mode_and_previous_content(self):
        target = self.path.with_name("real.toml")
        target.write_text("[analytics]\nenabled = true\n")
        target.chmod(0o640)
        self.path.symlink_to(target)
        self.run_script()
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertEqual([p.read_text() for p in target.parent.glob("real.toml.*~")], ["[analytics]\nenabled = true\n"])


if __name__ == "__main__":
    unittest.main()
