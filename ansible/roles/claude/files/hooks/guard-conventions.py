#!/usr/bin/env python3
# 実行権限は、配置するときに Ansible が付ける。
# ruff: noqa: EXE001
"""決まった作業の規則に反する Bash のコマンドを、動く前に止める PreToolUse フック。

次の 4 つは exit 2 で止め、理由と直し方を stderr でモデルに渡す。

- corepack の呼び出しと、corepack がキャッシュした実行ファイルの直接の起動
- ブランチにマージコミットを作りうる追従: --rebase の無い gh pr update-branch と git pull、git -C <dir> merge
- pnpm の overrides を package.json に足すコミットと、package.json 側が残ったまま pnpm-workspace.yaml に足すコミット
- 上限の無い override と、バージョン付きのセレクタの override を足すコミット。正しいこともあるので、セッションで 1 回だけ止めて
  確かめることを渡し、同じコミットの打ち直しは通す

公開でないリポジトリに触れたセッションから、公開リポジトリへ push か gh で書き込むときは、ユーザーの確認に回す。書く内容が社内の
情報かは機械では決まらないので、出どころと行き先だけで決める。公開かどうかは GitHub に聞く。社内の名前の一覧は、公開リポジトリに
置けず、手元に置いても漏れるので持たない。

overrides をファイルの編集ではなくコミットで見るのは、sed や npm pkg set での書き換えも拾うためである。

このスクリプトの不具合でツールを止めないよう、失敗したら通す。公開リポジトリへの書き込みだけは、確かめられなければ確認に回す。
"""

import functools
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

GUARDED = re.compile(r"corepack|api\.github\.com|\b(?:merge|pull|commit|push|gh)\b")
GIT_TIMEOUT = 15
GH_TIMEOUT = 10
GH_BATCH = 100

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
# (コマンド, サブコマンド) の後ろの語をパッケージの実行ファイルとして動かすもの
RUNNERS = {("npx", None), ("bunx", None), ("pnpx", None), ("npm", "exec"), ("npm", "x")} | {
    (pm, sub) for pm in ("pnpm", "yarn") for sub in ("dlx", "exec")
}
PUSH_VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
COMMIT_VALUE_OPTS = {
    *("-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message", "-t", "--template"),
    *("--author", "--date", "--fixup", "--squash", "--trailer", "--cleanup", "--pathspec-from-file"),
}
GH_GROUPS = {"pr", "issue", "release", "gist", "repo", "label", "discussion", "workflow", "variable"}
GH_WRITES = {
    *(
        "create",
        "new",
        "edit",
        "comment",
        "review",
        "close",
        "reopen",
        "merge",
        "revert",
        "upload",
        "rename",
        "develop",
    ),
    *("run", "set"),
}
# 本文を付けなければ、新しい内容を送らないもの
GH_STATE_ONLY = {"merge", "close", "reopen"}
GH_TEXT = re.compile(r"-[bcFt]|--(?:body|body-file|comment|subject)(?:=|$)")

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
CONFIRM = (
    "{why} {where}に書き込む内容に、社内の情報や私的な情報が無いかを見てから許可する。"
    "push するコミットは `git log -p HEAD --not --remotes` で見られる。"
)
TOUCHED = "このセッションは、公開でないリポジトリか、公開かどうかが分からないリポジトリに触れている。"
UNCHECKED = "このセッションが公開でないリポジトリに触れたかを確かめられなかった。"
NO_PROMPT = (
    "止めた: {why} {where}への書き込みにはユーザーの確認が要るが、Codex のフックは確認を出せない。"
    "書き込む内容とコマンドを示し、ユーザーに自分で流してもらう。"
)

# ツールの引数のうち、触れた場所が入る項目
PATH_KEYS = ("file_path", "path", "notebook_path", "cwd")
PATH = re.compile(
    r"""(?<![\w.~/:-])(?:~|\$HOME|\$\{HOME\})?/[^\s"'`*?$;|&<>(){}\[\],:=]*|(?<![\w./-])\.\.(?:/[^\s"'`*?$;|&<>()]*)?"""
)
CWD = re.compile(rb'"cwd":"((?:[^"\\]|\\.)*)"')
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GITHUB = re.compile(r"(?:https?://(?:[^/@\s]+@)?|ssh://git@|git@)github\.com[:/]([^/\s]+/[^/\s?#]+)")
# ほかのプロジェクトの会話記録・メモリ・状態ファイル。名前は、作業ディレクトリの英数字以外を - にしたもの
RECORDS = re.compile(r"/\.claude/(?:projects|session-state)(?:/([^/]*))?")
# github.com/<名前>/... のうち、持ち主ではないもの
NOT_OWNERS = {
    *("orgs", "apps", "advisories", "marketplace", "topics", "settings", "sponsors", "features", "users", "search"),
    *("collections", "notifications", "login", "about", "pricing", "enterprise", "security", "customer-stories"),
    *("readme", "trending", "explore", "issues", "pulls", "codespaces", "stars", "site", "contact", "repos"),
}
API_REPO = re.compile(
    r"https?://(?:api\.github\.com/repos|raw\.githubusercontent\.com|codeload\.github\.com)/([^/]+/[^/?#]+)"
    r"|(?:https?://api\.github\.com)?/?repos/([^/]+/[^/?#]+)"
)
NODE_ID = re.compile(r"(?<![\w-])(?:[A-Z][A-Za-z]{0,9}_[\w-]{8,}|MD[A-Za-z0-9+/]{10,}={0,2})(?![\w-])")
NODES = (
    "query=query($ids: [ID!]!) { nodes(ids: $ids) { ... on Repository { nameWithOwner } "
    "... on RepositoryNode { repository { nameWithOwner } } "
    "... on PullRequestReviewThread { repository { nameWithOwner } } } }"
)
# 文章を値に取るオプション。中のパスと URL は、触れたことにならない。
TEXT_OPTS = {"-m", "--message", "-b", "--body", "-t", "--title", "-c", "--comment", "-n", "--notes"}
HEREDOC = re.compile(r"^([^\n]*)<<-?[ \t]*([\"']?)(\w+)\2([^\n]*)\n.*?^[ \t]*\3[ \t]*$", re.MULTILINE | re.DOTALL)
INTERPRETER = re.compile(r"\b(?:python[\d.]*|node|ruby|perl|(?:ba|z|da)?sh|while|xargs)\b")


def git(args, cwd):
    """git の標準出力。失敗したら None。打ち切りは例外のまま上げ、確かめられなかったことを画面に出す。"""
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, errors="replace", timeout=GIT_TIMEOUT, check=False
    )
    return done.stdout if done.returncode == 0 else None


# ---- コマンドの読み方 ----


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


# ---- マージコミット ----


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


# ---- pnpm の overrides ----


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
    state = ss.load_json(session_id, "conventions", {"overrides": []})
    if digest in state["overrides"]:
        return False
    state["overrides"].append(digest)
    ss.save_json(session_id, "conventions", state)
    return True


# ---- 公開するリポジトリへの書き込み ----


def github_repo(url):
    """GitHub の URL の owner/repo。GitHub でなければ空文字列。"""
    m = GITHUB.match((url or "").strip())
    repo = re.sub(r"\.git$", "", m.group(1)).lower() if m else ""
    return "" if repo.split("/")[0] in NOT_OWNERS else repo


def graphql(args):
    """gh api graphql の data。GitHub に聞けなければ例外を上げる。"""
    done = subprocess.run(
        ["gh", "api", "graphql", "--hostname", "github.com", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT,
        check=False,
    )
    # 読めないものが混ざると終了コードは 1 だが、ほかの分は data に入る。
    return json.loads(done.stdout)["data"]


def visibility(repos):
    """{owner/repo: PUBLIC・PRIVATE・INTERNAL}。無いか読めないリポジトリは入れない。GitHub に聞けなければ例外を上げる。"""
    found = {}
    repos = sorted(r for r in set(repos) if REPO.fullmatch(r))
    for start in range(0, len(repos), GH_BATCH):
        batch = repos[start : start + GH_BATCH]
        fields = []
        for i, repo in enumerate(batch):
            owner, name = repo.split("/")
            fields.append(f'r{i}: repository(owner: "{owner}", name: "{name}") {{ visibility }}')
        data = graphql(["-f", "query=query { " + " ".join(fields) + " }"])
        found.update({r: data[f"r{i}"]["visibility"] for i, r in enumerate(batch) if data.get(f"r{i}")})
    return found


def is_scratch(path):
    """一時ディレクトリか Claude Code の scratchpad の中か。"""
    return path.startswith(os.path.realpath(tempfile.gettempdir()) + os.sep) or bool(
        re.match(r"(?:/private)?/tmp/claude-\d+/", path)
    )


@functools.cache
def repo_folder(path):
    """path を含むリポジトリのルート。消えたパスは、残っている親から探す。"""
    while path != os.path.dirname(path):
        if os.path.exists(os.path.join(path, ".git")):
            return path
        path = os.path.dirname(path)
    return None


def folders_at(path):
    """path に触れたときに中身が見えるリポジトリのルート。~/src のような置き場なら、直下のリポジトリを並べる。"""
    path = os.path.realpath(path)
    folder = repo_folder(path)
    if folder:
        return {folder}
    home = os.path.realpath(os.path.expanduser("~"))
    if not path.startswith(home + os.sep) or not os.path.isdir(path):
        return set()
    try:
        with os.scandir(path) as entries:
            return {e.path for e in entries if os.path.exists(os.path.join(e.path, ".git"))}
    except OSError:
        # ~/.Trash のように一覧できない場所は、中身も見えていない。
        return set()


@functools.cache
def origin(folder):
    url = git(["remote", "get-url", "origin"], folder)
    if url is None:
        first = (git(["remote"], folder) or "").split()[:1]
        url = git(["remote", "get-url", *first], folder) if first else None
    return github_repo(url)


def written_text_removed(ss, command, cwd):
    """コマンドから、ヒアドキュメントで書く文章とコミットや PR の文面を除いたもの。スクリプトとして動くものは残す。"""

    def keep(m):
        return m.group(0) if INTERPRETER.search(m.group(1) + m.group(4)) else m.group(1) + m.group(4)

    text = HEREDOC.sub(keep, command)
    for words, _ in commands(ss, command, cwd):
        if os.path.basename(words[0]) in ("git", "gh"):
            for option, value in zip(words, words[1:]):
                if option in TEXT_OPTS:
                    text = text.replace(value, "")
    return text


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def project_of(slug):
    return re.sub(r"--claude-worktrees-.*|\.md$", "", slug)


class Touched:
    """セッションが触れた場所とリポジトリ。unknown は、対象のリポジトリが実行時まで決まらないものがあったこと。"""

    def __init__(self, ss):
        self.ss = ss
        self.projects, self.paths, self.repos, self.unknown = set(), set(), set(), False

    def add_cwd(self, cwd):
        self.projects.add(digest(project_of(re.sub(r"[^A-Za-z0-9]", "-", cwd))))
        self.paths.add(cwd)

    def add_path(self, path, cwd):
        path = re.sub(r"^(?:~|\$HOME|\$\{HOME\})(?=/|$)", lambda _: os.path.expanduser("~"), path)
        if "\0" not in path:
            self.paths.add(os.path.normpath(os.path.join(cwd, path)))

    def add_repo(self, repo):
        if self.ss.UNKNOWN in repo:
            self.unknown = True
        elif REPO.fullmatch(repo) and repo.split("/")[0].lower() not in NOT_OWNERS:
            self.repos.add(re.sub(r"\.git$", "", repo).lower())

    def add_command(self, command, cwd):
        for m in PATH.finditer(written_text_removed(self.ss, command, cwd)):
            self.add_path(m.group(0), cwd)
        if "github" in command:
            for words, _ in commands(self.ss, command, cwd):
                # 本文に書いた URL は、触れたことにならない。
                if os.path.basename(words[0]) in ("git", "curl", "wget"):
                    for w in words[1:]:
                        m = API_REPO.match(w)
                        self.add_repo(m.group(1) or m.group(2) if m else github_repo(w))
        for args, where in self.ss.gh_commands(command, cwd):
            self.add_gh(args, where)

    def add_gh(self, args, cwd):
        call = self.ss.gh_call(args, cwd)
        # これから作るリポジトリは、まだ無いので聞いても分からない。
        if call["group"] == "repo":
            if call["sub"] in ("create", "new"):
                return
            named = [w for w in call["words"][:1] if "/" in w]
        else:
            named = [w for w in call["words"] if re.match(r"https?://|/?repos/", w)]
        named += [args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-R", "--repo")]
        named += [m.group(1) for m in (re.match(r"(?:--repo=|-R)(.+)", a) for a in args) if m]
        for name in named:
            m = API_REPO.match(name)
            found = (m.group(1) or m.group(2)) if m else github_repo(name)
            self.add_repo(found or ("" if name.startswith("http") else "/".join(name.split("/")[-2:])))
        if call["words"][:1] == ["graphql"]:
            text = " ".join(args)
            self.unknown = self.unknown or self.ss.UNKNOWN in "".join(queries(call))
            value = r"""\s*[:=]\s*\\?"?([\w.\0-]+)"""
            owners = re.findall(r"\bowner" + value, text)
            names = re.findall(r"\b(?:name|repo)" + value, text)
            for owner in owners:
                for name in names:
                    self.add_repo(f"{owner}/{name}")

    def add_call(self, given, cwd):
        for key in PATH_KEYS:
            if isinstance(given.get(key), str):
                self.add_path(given[key], cwd)
        if isinstance(given.get("url"), str):
            m = API_REPO.match(given["url"])
            self.add_repo(m.group(1) or m.group(2) if m else github_repo(given["url"]))
        # Glob と Grep の、絶対パスで書いた検索の範囲
        m = PATH.match(str(given.get("pattern") or ""))
        if m:
            self.add_path(m.group(0), cwd)
        if isinstance(given.get("owner"), str) and isinstance(given.get("repo"), str):
            self.add_repo(f"{given['owner']}/{given['repo']}")
        if isinstance(given.get("command"), str):
            self.add_command(given["command"], cwd)

    def add_transcript(self, path, offset):
        """会話記録を offset から読み、読み終えた位置を返す。結果の本文は、名前が出てくるだけのことが多いので見ない。"""
        with open(path, "rb") as f:
            if f.seek(0, os.SEEK_END) < offset:
                offset = 0
            f.seek(offset)
            cwd = "/"
            for raw in f:
                # 書きかけの行は次に読む。
                if not raw.endswith(b"\n"):
                    break
                offset += len(raw)
                for found in CWD.findall(raw):
                    cwd = json.loads(b'"' + found + b'"')
                    self.add_cwd(cwd)
                if b'"tool_use"' not in raw:
                    continue
                try:
                    content = json.loads(raw)["message"]["content"]
                except (ValueError, KeyError, TypeError):
                    continue
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block["input"], dict):
                        self.add_call(block["input"], cwd)
        return offset

    def reads_other_records(self):
        found = (RECORDS.search(p) for p in self.paths)
        return any(m and digest(project_of(m.group(1) or "")) not in self.projects for m in found)


def judge(touched, state, *, records=True):
    """touched に公開と確かめられないものがあるかを、state に書く。"""
    state["private"] = touched.unknown or (records and touched.reads_other_records())
    for folder in {f for p in touched.paths for f in folders_at(p)} if not state["private"] else ():
        repo = origin(folder)
        if repo:
            touched.repos.add(repo)
        elif not is_scratch(folder):
            state["private"] = True
    if not state["private"]:
        asked = touched.repos - set(state["public"])
        seen = visibility(asked)
        state["private"] = any(seen.get(r) != "PUBLIC" for r in asked)
        state["public"] += [r for r in asked if seen.get(r) == "PUBLIC"]
        state["projects"] = sorted(touched.projects)


def touched_private(ss, payload, command):
    """このセッションが、公開と確かめられないリポジトリに触れたか。会話記録は前に読み終えた位置の続きから読む。"""
    session, cwd = str(payload.get("session_id") or ""), payload.get("cwd") or "."
    # 公開でないリポジトリの名前は残さない。パスはハッシュにし、触れたと分かったら、その事実だけを残す。
    state = ss.load_json(session, "touched", {"offsets": {}, "public": [], "projects": [], "private": False})
    if state["private"]:
        return True
    touched = Touched(ss)
    touched.projects.update(state["projects"])
    touched.add_cwd(cwd)
    touched.add_command(command, cwd)
    # 会話記録は数百 MB になるので、今いる場所とこのコマンドだけで決まるなら読まない。記録のパスがほかの
    # プロジェクトのものかは、前にいた場所を読むまで決まらない。
    judge(touched, state, records=is_codex(payload))
    if not state["private"] and not is_codex(payload):
        main = ss.main_transcript(payload["transcript_path"])
        for path in [main, *glob.glob(glob.escape(main[: -len(".jsonl")]) + "/subagents/**/*.jsonl", recursive=True)]:
            key = digest(path)
            state["offsets"][key] = touched.add_transcript(path, state["offsets"].get(key, 0))
        judge(touched, state)
    if state["private"]:
        state = {"offsets": {}, "public": [], "projects": [], "private": True}
    ss.save_json(session, "touched", state)
    return state["private"]


def is_settled(ss, command, cwd):
    """どのリポジトリで動くかが、動かす前に決まるコマンドか。"""
    for words, where in commands(ss, command, cwd):
        name = os.path.basename(words[0])
        if name in ("cd", "pushd", "popd"):
            folder = next((w for w in words[1:] if not w.startswith("-")), None)
            if folder is None and name == "cd" and len(words) == 1:
                continue
            if not folder or ss.UNKNOWN in folder:
                return False
            if not os.path.isdir(os.path.join(where, os.path.expanduser(folder))):
                return False
        call = git_call(ss, words)
        if call and (
            (call[1] == "remote" and {"add", "set-url", "rename"} & set(call[2][:1]))
            or (call[1] == "config" and re.search(r"\b(?:remote|url|push)", " ".join(call[2])))
        ):
            return False
    return True


def remote_repos(cwd, settled):
    """作業ディレクトリのリポジトリ。fork では gh が upstream を選ぶことがあるので、remote を全部並べる。"""
    names = (git(["remote"], cwd) or "").split() if settled else []
    return [github_repo(git(["remote", "get-url", n], cwd)) for n in names] or [""]


def push_targets(ss, opts, args, cwd, settled):
    """push する先の owner/repo の並び。GitHub でないか決まらないものは空文字列で、外に送らなければ空の並び。"""
    if {"--dry-run", "-n", "--delete", "-d"} & set(args):
        return []
    remote = next((a.split("=", 1)[1] for a in args if a.startswith("--repo=")), "")
    remote = (positionals(args, PUSH_VALUE_OPTS) or [remote])[0]
    if not remote:
        branch = (git([*opts, "branch", "--show-current"], cwd) or "").strip()
        keys = (f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote")
        remote = next((v.strip() for v in (git([*opts, "config", "--get", k], cwd) for k in keys) if v), "origin")
    if ss.UNKNOWN in remote or (not settled and not github_repo(remote)):
        return [""]
    urls = (git([*opts, "remote", "get-url", "--push", "--all", remote], cwd) or remote).split()
    return [github_repo(u) for u in urls if not u.startswith(("/", ".", "~", "file:"))]


def queries(call):
    return [v.partition("=")[2] for _, v in call["options"] if v.startswith("query=")]


def mutation_targets(ss, call):
    """mutation が書き換えるもののリポジトリ。対象は ID で決まるので、GitHub に聞く。"""
    given = " ".join(v for _, v in call["options"])
    ids = sorted(set(NODE_ID.findall(given)))[:GH_BATCH]
    if not ids or ss.UNKNOWN in given or "=@" in given:
        return [""]
    nodes = graphql([*("-f", NODES), *(a for i in ids for a in ("-f", f"ids[]={i}"))])["nodes"]
    return [((n or {}).get("repository") or n or {}).get("nameWithOwner", "").lower() for n in nodes]


def gh_targets(ss, args, cwd, settled):
    """書き込む先の owner/repo の並び。gist・新しいリポジトリ・決まらないものは空文字列で、書き込みでなければ空の並び。"""
    call = ss.gh_call(args, cwd)
    group, sub, words = call["group"], call["sub"], call["words"]
    path = words[0].lstrip("/") if group == "api" else ""
    text = " ".join(args)
    if {"--help", "-h"} & set(args):
        return []
    if path == "graphql":
        query = " ".join(queries(call))
        # 中身の決まらない query は、書き込みかが決まらないので書き込みとみなす。
        unread = not query or ss.UNKNOWN in query or query.startswith("@") or "--input" in text
        return mutation_targets(ss, call) if unread or re.search(r"\bmutation\b", query) else []
    if group == "api":
        if sub == "GET":
            return []
        opens = re.search(r"\b(?:private=false|visibility=public)\b", text)
        if opens or path.startswith(("gists", "user/repos", "orgs/")):
            return [""]
    elif group not in GH_GROUPS or sub not in GH_WRITES:
        return []
    elif sub in GH_STATE_ONLY:
        if not any(GH_TEXT.match(a) for a in args):
            return []
    elif group == "gist":
        return [""]
    elif group == "repo" and sub in ("create", "new"):
        return [] if {"--private", "--internal"} & set(args) else [""]
    elif group == "repo" and re.search(r"--visibility[= ]public\b", text):
        return [""]
    url = next((w for w in words if re.match(r"https?://", w) and not path), "")
    m = re.match(r"https?://[^/]+/([^/]+/[^/]+)", url) or re.match(r"(?:https://[^/]+/)?repos/([^/{]+/[^/{]+)", path)
    if m:
        repo = m.group(1)
    elif group == "repo":
        repo = next((w for w in words if "/" in w), None)
    else:
        repo = next((v for o, v in call["options"] if o in ("-R", "--repo")), None)
        repo = repo or next((args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-R", "--repo")), None)
    if not repo:
        return remote_repos(cwd, settled)
    repo = "/".join(re.sub(r"\.git$", "", repo).split("/")[-2:]).lower()
    return [repo if REPO.fullmatch(repo) else ""]


def find_targets(ss, command, cwd):
    settled = is_settled(ss, command, cwd)
    found = []
    for words, where in commands(ss, command, cwd):
        call = git_call(ss, words)
        if call and call[1] == "push":
            found += push_targets(ss, call[0], call[2], where, settled)
            continue
        subtree = call and call[1] == "subtree" and "push" in call[2]
        curl = os.path.basename(words[0]) == "curl" and any("api.github.com" in w for w in words)
        if subtree or (curl and any(re.match(r"-[XdF]|--(?:request|data|json|form)", w) for w in words)):
            found.append("")
    for args, where in ss.gh_commands(command, cwd):
        found += gh_targets(ss, args, where, settled)
    return list(dict.fromkeys(found))


def is_codex(payload):
    return "turn_id" in payload


def check_publish(ss, payload, command):
    """公開リポジトリへの書き込みで、ユーザーに確かめてもらうこと。要らなければ None。"""
    seen = {}
    try:
        targets = find_targets(ss, command, payload.get("cwd") or ".")
        if not targets:
            return None
        seen = visibility(t for t in targets if t)
    except Exception:  # noqa: BLE001
        # 読めない push と gh は書き込みとみなし、聞けなかった書き込み先は公開とみなす。
        targets = [""] if re.search(r"\b(?:push|gh)\b", command) else []
    targets = [t for t in targets if seen.get(t) not in ("PRIVATE", "INTERNAL")]
    if not targets:
        return None
    why = TOUCHED
    try:
        if not touched_private(ss, payload, command):
            return None
    except Exception:  # noqa: BLE001
        why = UNCHECKED
    known = [t for t in targets if seen.get(t)]
    where = f"公開リポジトリ {'、'.join(known)} " if known else "公開されうる場所"
    return (NO_PROMPT if is_codex(payload) else CONFIRM).format(why=why, where=where)


# ---- 入口 ----


def check_rules(ss, payload, command):
    """作業の規則に反していれば、その理由。"""
    cwd = payload.get("cwd") or "."
    notes, added = [], []
    for words, where in commands(ss, command, cwd):
        if uses_corepack(words):
            return COREPACK
        call = git_call(ss, words)
        if not call:
            continue
        opts, sub, args = call
        reason = check_merge(sub, args)
        if sub == "add":
            added.append(args)
        elif sub == "commit" and "--dry-run" not in args and not reason:
            reason, more = check_overrides(ss, opts, args, added, where)
            notes += more
        if reason:
            return reason
    for args, _ in ss.gh_commands(command, cwd):
        reason = check_update_branch(args)
        if reason:
            return reason
    if notes and payload.get("session_id") and first_time(ss, payload["session_id"], notes):
        return CHECK_OVERRIDE.format(notes="\n".join(notes))
    return None


def check(payload):
    """(理由, ユーザーの確認に回すか, 起きた例外)。止めないなら理由は None。"""
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if payload.get("tool_name") != "Bash" or not GUARDED.search(command):
        return None, False, None
    import session_scope as ss

    reason = failed = None
    try:
        reason = check_rules(ss, payload, command)
    except Exception as e:  # noqa: BLE001
        failed = e
    if reason:
        return reason, False, None
    confirm = check_publish(ss, payload, command)
    return confirm, bool(confirm) and not is_codex(payload), failed


def main():
    try:
        reason, ask, failed = check(json.load(sys.stdin))
    except Exception as e:  # noqa: BLE001
        reason, ask, failed = None, False, e
    if ask:
        decision = {"hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": reason}
        print(json.dumps({"hookSpecificOutput": decision}, ensure_ascii=False))
    elif reason:
        print(reason, file=sys.stderr)
        sys.exit(2)
    elif failed:
        # exit 1 はツールを止めず、ユーザーにだけ知らせる。例外の文面には、パスやリポジトリの名前が入りうる。
        line = failed.__traceback__
        while line and line.tb_next:
            line = line.tb_next
        at = f"{os.path.basename(line.tb_frame.f_code.co_filename)}:{line.tb_lineno}" if line else ""
        print(f"guard-conventions が失敗した（{type(failed).__name__} {at}）", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
