#!/usr/bin/env python3
# 実行権限は、配置するときに Ansible が付ける。
# ruff: noqa: EXE001
"""使わないと決めたコマンドを、動く前に止めて直し方を渡す PreToolUse フック。

- corepack の呼び出しと、corepack がキャッシュした実行ファイルの直接の起動
- ブランチにマージコミットを作りうる追従: --rebase の無い gh pr update-branch と git pull、git -C <dir> merge
"""

import os
import re
import sys

# 共通の部品を読む前に止めないと、~/.claude/hooks に __pycache__ ができる。
sys.dont_write_bytecode = True

from command_guard import commands, git_call, run

GUARDED = re.compile(r"corepack|update-branch|updatePullRequestBranch|\b(?:merge|pull)\b")

# (コマンド, サブコマンド) の後ろの語をパッケージの実行ファイルとして動かすもの
RUNNERS = {("npx", None), ("bunx", None), ("pnpx", None), ("npm", "exec"), ("npm", "x")} | {
    (pm, sub) for pm in ("pnpm", "yarn") for sub in ("dlx", "exec")
}

COREPACK = (
    "止めた: corepack を使わない。必要なバージョンは、nvm で選んだ Node.js に `npm install -g <pm>@<バージョン>` で入れる。"
    "バージョンは package.json の packageManager に合わせる。corepack のシムが残っていて EEXIST で失敗するなら、先に"
    "`corepack disable` で外す。"
)
UPDATE_BRANCH = (
    "止めた: gh pr update-branch は既定で base をマージし、PR のブランチにマージコミットを作る。`--rebase` を付ける。"
    "リモートのブランチを書き換える操作なので、先にユーザーの承認を得る。"
)
UPDATE_BRANCH_API = (
    "止めた: この API は base をマージし、PR のブランチにマージコミットを作る。`gh pr update-branch <番号> --rebase` を使う。"
    "リモートのブランチを書き換える操作なので、先にユーザーの承認を得る。"
)
PULL = "止めた: git pull は、書き方と設定によってマージコミットを作る。`--rebase` か `--ff-only` を付ける。"
MERGE = "止めた: git merge を使わない。ブランチの統合は `git rebase <base>` で行う。"


def uses_corepack(words):
    name = os.path.basename(words[0])
    args = [w for w in words[1:] if not w.startswith("-")]
    if name == "corepack":
        return args[:1] != ["disable"]
    if "/corepack/" in words[0]:
        return True
    if name == "node":
        return bool(args) and "/corepack/" in args[0]
    if (name, None) in RUNNERS:
        target = args[:1]
    else:
        target = args[1:2] if args and (name, args[0]) in RUNNERS else []
    return bool(target) and target[0].split("@")[0] == "corepack"


def allows_merge(args):
    """マージコミットを作りうる git pull か。既定の動きは設定で変わるので、書かれたオプションだけで決める。"""
    if {"--help", "-h", "--ff-only"} & set(args):
        return False
    rebase = False
    for a in args:
        if a in ("--rebase", "-r") or a.startswith("--rebase="):
            rebase = a not in ("--rebase=false", "--rebase=no")
        elif a == "--no-rebase":
            rebase = False
    return not rebase


def check_merge(sub, args):
    if sub == "merge" and not {"--abort", "--quit", "--ff-only"} & set(args):
        return MERGE
    return PULL if sub == "pull" and allows_merge(args) else None


def check_update_branch(args):
    if "--help" in args or "-h" in args:
        return None
    words = [a for a in args if not a.startswith("-")]
    if "pr" in words and words[words.index("pr") + 1 :][:1] == ["update-branch"]:
        rebase = any(a == "--rebase" or a == "--rebase=true" for a in args)
        return None if rebase else UPDATE_BRANCH
    if "api" in words:
        text = " ".join(args)
        if re.search(r"pulls/[^/\s]+/update-branch\b", text):
            return UPDATE_BRANCH_API
        if "updatePullRequestBranch" in text and "REBASE" not in text:
            return UPDATE_BRANCH_API
    return None


def check(ss, payload, command):
    cwd = payload.get("cwd") or "."
    for words, _ in commands(ss, command, cwd):
        if uses_corepack(words):
            return COREPACK
        call = git_call(ss, words)
        reason = check_merge(call[1], call[2]) if call else None
        if reason:
            return reason
    return next((r for r in (check_update_branch(args) for args, _ in ss.gh_commands(command, cwd)) if r), None)


if __name__ == "__main__":
    run(GUARDED, check)
