"""Codex の config.toml で、渡した節の enabled を false にする。

変えた節は `changed: <節>`、変えられなかった節は `skipped: <節>: <理由>` の行を標準出力に出す。既に false の節は何も出さない。
tomllib を使うので Python 3.11 以降で動かす。
"""

from __future__ import annotations

import argparse
import copy
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

import tomllib


def candidates(text, section, data):
    """enabled = false にした中身の候補。どれが正しいかは、TOML として読んで決める。"""
    newline = "\r\n" if "\r\n" in text else "\n"
    if section not in data:
        head = text if not text or text.endswith("\n") else text + newline
        yield f"{head}{newline if head.strip() else ''}[{section}]{newline}enabled = false{newline}"
    elif "enabled" in data[section]:
        for m in re.finditer(r"(enabled[\"']?[ \t]*=[ \t]*)true\b", text):
            yield f"{text[: m.start()]}{m.group(1)}false{text[m.end() :]}"
    else:
        for m in re.finditer(rf"^[ \t]*\[[ \t]*[\"']?{re.escape(section)}[\"']?[ \t]*\][^\n]*\n", text, re.MULTILINE):
            yield f"{text[: m.end()]}enabled = false{newline}{text[m.end() :]}"


def parse(text):
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None


def turn_off(text, section):
    """(新しい中身, 変えられなかった理由) を返す。"""
    data = parse(text)
    if data is None:
        return text, "config.toml is not valid TOML"
    current = data.get(section, {})
    if not isinstance(current, dict):
        return text, "not a table"
    if current.get("enabled") is False:
        return text, None
    expected = copy.deepcopy(data)
    expected.setdefault(section, {})["enabled"] = False
    # 節の書き方は字下げ・引用符・インラインなど幾つもある。書き方を見分けずに、読んだ結果がその値だけ変わる候補を採る。
    for candidate in candidates(text, section, data):
        if parse(candidate) == expected:
            return candidate, None
    return text, "written in a form this script cannot edit"


def write(path, text):
    """リンクなら先のファイルを、元の権限のまま置き換える。前の内容は Ansible の backup と同じ形の名前で残す。"""
    target = path.resolve()
    mode = 0o600
    if target.exists():
        mode = target.stat().st_mode & 0o777
        shutil.copy2(target, f"{target}.{os.getpid()}.{time.strftime('%Y-%m-%d@%H:%M:%S')}~")
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=f"{target.name}.")
    with os.fdopen(fd, "wb") as f:
        f.write(text.encode())
    os.chmod(temporary, mode)
    os.replace(temporary, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="書かずに、変わる節だけを出す")
    parser.add_argument("path", type=Path)
    parser.add_argument("sections", nargs="+")
    args = parser.parse_args()

    # 改行コードを保つため、bytes で読み書きする。
    before = text = args.path.read_bytes().decode() if args.path.exists() else ""
    for section in args.sections:
        after, reason = turn_off(text, section)
        if reason:
            print(f"skipped: {section}: {reason}")
        elif after != text:
            print(f"changed: {section}")
        text = after
    if text != before and not args.check:
        write(args.path, text)


if __name__ == "__main__":
    main()
