#!/usr/bin/env python3
# 実行権限は、配置するときに Ansible が付ける。
# ruff: noqa: EXE001
"""pnpm の overrides を効かない場所や確かめていない形で足すコミットを、動く前に止める PreToolUse フック。

- package.json に足すコミットと、package.json 側が残ったまま pnpm-workspace.yaml に足すコミット
- 上限の無い override と、バージョン付きのセレクタの override を足すコミット。正しいこともあるので、セッションで 1 回だけ止めて
  確かめることを渡し、同じコミットの打ち直しは通す

ファイルの編集ではなくコミットで見るのは、sed や npm pkg set での書き換えも拾うためである。
"""

import hashlib
import json
import os
import re
import sys

# 共通の部品を読む前に止めないと、~/.claude/hooks に __pycache__ ができる。
sys.dont_write_bytecode = True

from command_guard import commands, git, git_call, positionals, run

GUARDED = re.compile(r"\bcommit\b")
COMMIT_VALUE_OPTS = {
    *("-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message", "-t", "--template"),
    *("--author", "--date", "--fixup", "--squash", "--trailer", "--cleanup", "--pathspec-from-file"),
}

IN_PACKAGE = (
    "止めた: {path} の pnpm.overrides に {keys} を書いている。pnpm 11 以降はここを読まない。"
    "pnpm.overrides の全部を pnpm-workspace.yaml の overrides へ移し、package.json からは消す。"
)
IN_BOTH = (
    "止めた: {path} に pnpm.overrides が残ったまま、pnpm-workspace.yaml の overrides に {keys} を足している。"
    "pnpm 10 は package.json 側だけを使うので、足した分が効かない。package.json の分も全部 pnpm-workspace.yaml へ移す。"
)
CHECK_OVERRIDE = (
    "止めた（1 回だけ）: 足した override を確かめる。\n{notes}\n"
    "意図どおりなら、同じコミットを打ち直せば通る。違えば直してからコミットする。"
)
UNBOUNDED = (
    "- {key}: {value} には上限が無く、次のメジャーまで上がりうる。跨がせないなら `>=4.1.0 <5` のように上限を付ける"
)
SELECTOR = (
    "- {key} のセレクタは、解決されたバージョンではなく、依存元が宣言したレンジに当たる。当たる宣言があることを "
    "`pnpm why` で確かめる"
)
SIBLING = "。同じパッケージの override {others} が既にあり、その値を直すほうが正しいこともある"


def package_json(text):
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def package_overrides(data):
    pnpm = data.get("pnpm")
    found = pnpm.get("overrides") if isinstance(pnpm, dict) else None
    return found if isinstance(found, dict) else {}


def declared_manager(data):
    """package.json が宣言する <名前>@<バージョン>。"""
    engines = data.get("devEngines")
    engine = engines.get("packageManager") if isinstance(engines, dict) else None
    if isinstance(engine, list):
        engine = next((e for e in engine if isinstance(e, dict) and e.get("name") == "pnpm"), None)
    declared = data.get("packageManager")
    if not declared and isinstance(engine, dict):
        declared = f"{engine.get('name')}@{engine.get('version', '')}"
    return str(declared or "")


def reads_workspace(declared):
    """pnpm-workspace.yaml の overrides を読む pnpm のプロジェクトか。10.5 より前は package.json しか読まない。"""
    if not declared:
        return True
    name, _, version = declared.partition("@")
    numbers = [int(n) for n in re.findall(r"\d+", version)[:2]]
    return name == "pnpm" and (not numbers or numbers + [99] >= [10, 5])


def workspace_overrides(text):
    """pnpm-workspace.yaml の overrides。標準ライブラリに YAML の読み手が無いので、1 行 1 項目の形だけを読む。"""
    found, inside = {}, False
    for line in (text or "").splitlines():
        if re.match(r"\S", line) and not line.startswith("#"):
            inside = bool(re.match(r"""(['"]?)overrides\1\s*:\s*(?:#.*)?$""", line))
        elif inside:
            m = re.match(r"""\s+(?:'([^']+)'|"([^"]+)"|([^\s'"#][^:]*))\s*:\s+(?:'([^']*)'|"([^"]*)"|([^#]*))""", line)
            if m:
                found[m.group(1) or m.group(2) or m.group(3)] = (m.group(4) or m.group(5) or m.group(6) or "").strip()
    return found


def unbounded(value):
    if re.match(r"-$|\$|[a-z+]+:", value):
        return False
    parts = [p.strip() for p in value.split("||")]
    return any(p in ("", "*", "x", "latest") or (p.startswith(">") and "<" not in p) for p in parts)


def selected(key):
    """セレクタが指すパッケージの名前。a>b@1 は b を指す。>=1 の > は区切りではない。"""
    return re.match(r"@?[^@]*", target(key)).group(0)


def target(key):
    return re.split(r">(?=[^\s=\d<>])", key)[-1]


def changed(new, old):
    return {k: v for k, v in new.items() if old.get(k) != v}


def committed_paths(ss, opts, args, added, cwd):
    """コミットに入るパスの (作業ツリーの中身で入るもの, index の中身で入るもの)。リポジトリのルートから書く。

    added は同じコマンドの git add の引数の並び。まだ動いていないので、足されるパスは作業ツリーから探す。
    """

    def names(*command):
        return {p for p in (git([*opts, *command], cwd) or "").split("\0") if p}

    def specs(values):
        return [":/"] if any(ss.UNKNOWN in v for v in values) else values

    def tree(paths):
        return names("diff", "--name-only", "-z", "HEAD", "--", *paths)

    only = specs(positionals(args, COMMIT_VALUE_OPTS))
    found = set()
    for values in added:
        paths = specs(positionals(values, {"--chmod", "--pathspec-from-file"})) or [":/"]
        found |= tree(paths)
        found |= names("ls-files", "-z", "--others", "--exclude-standard", "--full-name", "--", *paths)
    if any(re.match(r"--all$|-[A-Za-z]*a", a) for a in args):
        found |= tree([":/"])
    if only:
        found |= tree(only)
        # パスを書いたコミットには、ほかのステージ済みの変更は入らない。
        if not {"-i", "--include"} & set(args):
            return found & (tree(only) | names("ls-files", "-z", "--others", "--full-name", "--", *only)), set()
    return found, names("diff", "--name-only", "-z", "--cached") - found


def check_overrides(ss, opts, args, added_here, cwd):
    """(止める理由, 確かめることの並び)。"""
    top = (git([*opts, "rev-parse", "--show-toplevel"], cwd) or "").strip()
    if not top:
        return None, []
    from_tree, from_index = committed_paths(ss, opts, args, added_here, cwd)
    names = ("package.json", "pnpm-workspace.yaml")
    folders = {os.path.dirname(p) for p in from_tree | from_index if os.path.basename(p) in names}

    def after(path):
        if path not in from_tree:
            return git(["show", f":{path}" if path in from_index else f"HEAD:{path}"], top)
        try:
            with open(os.path.join(top, path), encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    notes = []
    for folder in sorted(folders):
        package, workspace = (os.path.join(folder, n) for n in names)
        data = package_json(after(package))
        # 子のパッケージに宣言が無ければ、リポジトリのルートの宣言が効く。
        if not reads_workspace(declared_manager(data) or declared_manager(package_json(after("package.json")))):
            continue
        in_package = package_overrides(data)
        added = changed(in_package, package_overrides(package_json(git(["show", f"HEAD:{package}"], top))))
        if added:
            return IN_PACKAGE.format(path=package, keys="、".join(added)), []
        before = workspace_overrides(git(["show", f"HEAD:{workspace}"], top))
        added = changed(workspace_overrides(after(workspace)), before)
        if added and in_package:
            return IN_BOTH.format(path=package, keys="、".join(added)), []
        for key, value in added.items():
            if unbounded(value):
                notes.append(UNBOUNDED.format(key=key, value=value))
            others = [k for k in before if k != key and selected(k) == selected(key)]
            if key not in before and "@" in target(key)[1:]:
                sibling = SIBLING.format(others="、".join(others)) if others else ""
                notes.append(SELECTOR.format(key=key) + sibling)
    return None, notes


def first_time(ss, session_id, notes):
    digest = hashlib.sha256("\n".join(notes).encode()).hexdigest()
    state = ss.load_json(session_id, "pnpm-overrides", {"overrides": []})
    if digest in state["overrides"]:
        return False
    state["overrides"].append(digest)
    ss.save_json(session_id, "pnpm-overrides", state)
    return True


def check(ss, payload, command):
    notes, added = [], []
    for words, where in commands(ss, command, payload.get("cwd") or "."):
        opts, sub, args = git_call(ss, words) or ([], "", [])
        if sub == "add":
            added.append(args)
        elif sub == "commit" and "--dry-run" not in args:
            reason, more = check_overrides(ss, opts, args, added, where)
            if reason:
                return reason
            notes += more
    if notes and payload.get("session_id") and first_time(ss, payload["session_id"], notes):
        return CHECK_OVERRIDE.format(notes="\n".join(notes))
    return None


if __name__ == "__main__":
    run(GUARDED, check)
