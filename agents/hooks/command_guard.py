"""Bash のコマンドを見て止める PreToolUse フックの、共通の部品。

guard-banned-commands.py・guard-pnpm-overrides.py・guard-publish.py が import する。それぞれが run に、見るコマンドの
正規表現と、止める理由を返す関数を渡す。
"""

import json
import os
import re
import subprocess
import sys

GIT_TIMEOUT = 15

# 後ろの語をコマンドとして動かすものと、値を次の語に取るオプション
WRAPPERS = {
    "sudo": {"-u", "-g"},
    "env": {"-u", "-C"},
    "nohup": set(),
    "nice": {"-n"},
    "exec": {"-a"},
    "command": set(),
    "time": set(),
    "timeout": {"-s", "-k"},
    "xargs": {"-I", "-n", "-P", "-L"},
    "nvm exec": set(),
    "mise exec": set(),
    "mise x": set(),
}


def git(args, cwd):
    """git の標準出力。失敗したら None。打ち切りは例外のまま上げ、確かめられなかったことを画面に出す。"""
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, errors="replace", timeout=GIT_TIMEOUT, check=False
    )
    return done.stdout if done.returncode == 0 else None


def commands(ss, text, cwd):
    """動くコマンドの (単語のリスト, 動くディレクトリ)。sudo などの前置きは外し、bash -c と eval の中も読む。"""
    for words, where in ss.Lexer(text, cwd).expanded():
        words = unwrap(ss, words)
        name = os.path.basename(words[0]) if words else ""
        if name in ss.shell.SHELLS | {"eval"}:
            script = " ".join(words[1:]) if name == "eval" else ss.shell.shell_script(words[1:])
            yield from commands(ss, script or "", where)
        if words:
            yield words, where


def unwrap(ss, words):
    k, wrapper = 0, None
    while k < len(words):
        w = words[k]
        if w == "command" and words[k + 1 : k + 2] in (["-v"], ["-V"]):
            return []
        name = os.path.basename(w)
        pair = " ".join([name, *words[k + 1 : k + 2]])
        if pair in WRAPPERS:
            wrapper = pair
            k += 2
        elif name in WRAPPERS:
            wrapper = name
            k += 1
        elif ss.shell.ASSIGNMENT.match(w) or w in ss.shell.CD_PREFIXES:
            k += 1
        elif wrapper and w in WRAPPERS[wrapper]:
            k += 2
        # timeout の秒数、nvm exec の 22、mise exec の node@22
        elif wrapper and re.match(r"-|v?\d[\d.]*[smhd]?$|[\w-]+@[\w.]+$", w):
            k += 1
        else:
            break
    return words[k:]


def git_call(ss, words):
    """(グローバルオプション, サブコマンド, 残りの引数)。git でなければ None。"""
    if os.path.basename(words[0]) != "git":
        return None
    k = 1
    while k < len(words) and words[k].startswith("-"):
        k += 2 if words[k] in ss.shell.GIT_VALUE_OPTS else 1
    # 実行時まで決まらない値を渡すと、git が別の場所を見る。
    opts = [] if any(ss.UNKNOWN in w for w in words[1:k]) else words[1:k]
    return opts, (words[k : k + 1] or [""])[0], words[k + 1 :]


def positionals(args, value_opts):
    found, k = [], 0
    while k < len(args):
        if args[k] == "--":
            return found + args[k + 1 :]
        # -qm のように、値を取る 1 文字のオプションを最後にまとめた形も、次の語を値に取る。
        if args[k] in value_opts or (re.match(r"-[A-Za-z]{2,}$", args[k]) and f"-{args[k][-1]}" in value_opts):
            k += 1
        elif not args[k].startswith("-"):
            found.append(args[k])
        k += 1
    return found


def run(guarded, check):
    """標準入力のツール呼び出しを check(ss, payload, command) に渡す。返った理由は stderr に出し、exit 2 で止める。

    不具合でツールを止めないよう、check が失敗したら exit 1 で通し、ユーザーにだけ知らせる。
    """
    try:
        payload = json.load(sys.stdin)
        command = str((payload.get("tool_input") or {}).get("command") or "")
        if payload.get("tool_name") != "Bash" or not guarded.search(command):
            return
        # 読み込みに時間がかかるので、見るコマンドのときだけ読む。
        import session_scope as ss

        reason = check(ss, payload, command)
    except Exception as e:  # noqa: BLE001
        # 例外の文面には、パスやリポジトリの名前が入りうる。
        at = e.__traceback__
        while at.tb_next:
            at = at.tb_next
        where = f"{os.path.basename(at.tb_frame.f_code.co_filename)}:{at.tb_lineno}"
        print(f"{os.path.basename(sys.argv[0])} が失敗した（{type(e).__name__} {where}）", file=sys.stderr)
        sys.exit(1)
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(2)
