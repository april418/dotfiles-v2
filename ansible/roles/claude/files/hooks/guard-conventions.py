#!/usr/bin/env python3
# 実行権限は、配置するときに Ansible が付ける。
# ruff: noqa: EXE001
"""決まった作業の規則に反する Bash のコマンドを、動く前に止める PreToolUse フック。

止めるのは次の 5 つで、exit 2 で止め、理由と直し方を stderr でモデルに渡す。

- corepack の呼び出しと、corepack がキャッシュした実行ファイルの直接の起動
- ブランチにマージコミットを作りうる追従: --rebase の無い gh pr update-branch と git pull、git -C <dir> merge
- pnpm の overrides を package.json に足すコミットと、package.json 側が残ったまま pnpm-workspace.yaml に足すコミット
- 公開するリポジトリへの push と gh の書き込みのうち、手元の一覧にある語を含むもの
- 上限の無い override と、バージョン付きのセレクタの override を足すコミット。正しいこともあるので、セッションで 1 回だけ止めて
  確かめることを渡し、同じコミットの打ち直しは通す

overrides をファイルの編集ではなくコミットで見るのは、sed や npm pkg set での書き換えも拾うためである。

語の一覧は公開リポジトリに置けないので、${XDG_CONFIG_HOME:-~/.config}/claude-guards/private-terms.json から読む。
形は {"repos": ["octocat/*"], "terms": ["acme-corp"]} で、ファイルが無ければ語の検査だけをしない。

このスクリプトの不具合でツールを止めないよう、失敗したら通す。
"""

import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True

GUARDED = re.compile(r"corepack|\b(?:merge|pull|commit|push|gh)\b")
GIT_TIMEOUT = 15
MAX_FILE = 10_000_000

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
# 同じコマンドの中の push が送るコミットを変えるもの
MOVES_HEAD = {"commit", "cherry-pick", "revert", "rebase", "am", "switch", "checkout", "reset", "pull", "tag"}
PUSH_VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
COMMIT_VALUE_OPTS = {
    *("-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message", "-t", "--template"),
    *("--author", "--date", "--fixup", "--squash", "--trailer", "--cleanup", "--pathspec-from-file"),
}
GH_GROUPS = {"pr", "issue", "release", "gist", "repo", "label", "discussion", "workflow", "variable"}
GH_WRITES = {
    *("create", "new", "edit", "comment", "review", "close", "reopen", "merge", "upload", "rename", "develop"),
    *("run", "set"),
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
PRIVATE = (
    "止めた: {repo} に書き込む内容に、手元の一覧（{config}）の語がある。\n{found}\n"
    "固有の名前を使わない一般的な書き方に直す。push するコミットにあるなら、そのコミットを作り直す。書き込む内容ではなく、"
    "ほかのコマンドやパスにあるだけなら、コマンドを分けるか、別の場所のファイルを渡す。"
)
SPLIT_PUSH = "止めた: {repo} への push は、送るコミットの中身を先に確かめる。push だけを別のコマンドに分ける。"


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


# ---- 公開するリポジトリの語 ----


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "claude-guards", "private-terms.json")


def load_config():
    try:
        with open(config_path(), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    # 英数字に挟まれたものは別の語とみなす。b.js が lib.js に当たると、関係の無い push が止まる。
    return data["repos"], [
        (t, re.compile(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", re.IGNORECASE)) for t in data["terms"] if t
    ]


def repo_name(url):
    """URL の末尾の owner/repo。"""
    parts = re.split(r"[/:]", re.sub(r"(?:\.git)?/*$", "", (url or "").strip()))
    return "/".join(parts[-2:]) if len(parts) > 1 else ""


def is_public(repo, patterns):
    return any(fnmatch.fnmatchcase(repo.lower(), p.lower()) for p in patterns)


def hits(text, terms):
    return [term for term, pattern in terms if pattern.search(text)]


def private(repo, found):
    return PRIVATE.format(repo=repo, config=config_path(), found="\n".join(f"- {w}: {'、'.join(t)}" for w, t in found))


def added_text(diff):
    """差分のうち、足した行と、足したか改名したファイルの名前。消した行と元の名前は公開済みなので見ない。"""
    kept, header = [], False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            header = True
        elif line.startswith("@@"):
            header = False
        elif line.startswith("+") and not header:
            kept.append(line)
        elif re.match(r":\d+ \d+ \S+ \S+ [ARC]", line):
            kept.append(line.split("\t")[-1])
    return "\n".join(kept)


def check_push(ss, opts, args, moved, cwd, config):
    patterns, terms = config
    if "--dry-run" in args or "-n" in args or "--delete" in args or "-d" in args:
        return None
    remote, *specs = positionals(args, PUSH_VALUE_OPTS) or [""]
    branch = (git([*opts, "branch", "--show-current"], cwd) or "").strip()
    if not remote or ss.UNKNOWN in remote:
        keys = (f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote")
        remote = next((v.strip() for v in (git([*opts, "config", "--get", k], cwd) for k in keys) if v), "origin")
    repo = repo_name(git([*opts, "remote", "get-url", "--push", remote], cwd) or remote)
    if not is_public(repo, patterns):
        return None
    if moved:
        return SPLIT_PUSH.format(repo=repo)
    sources, names = [], []
    for spec in specs or ["HEAD"]:
        source, _, dest = spec.lstrip("+").partition(":")
        if ss.UNKNOWN in spec:
            source, dest = "HEAD", ""
        if source and git([*opts, "rev-parse", "--verify", "--quiet", f"{source}^{{commit}}"], cwd):
            sources.append(source)
            names.append(dest or (branch if source == "HEAD" else source))
    if "--all" in args or "--branches" in args or "--mirror" in args:
        sources.append("--branches")
    if {"--tags", "--follow-tags", "--mirror"} & set(args):
        sources.append("--tags")
    if not sources:
        return None
    found = [(f"ブランチ名 {n}", hits(n, terms)) for n in names]
    revs = [*sources, "--not", f"--remotes={remote}"]
    shown = "%x00%h%x00作者とコミッター%x00%an %ae %cn %ce%x00%h%x00メッセージ%x00%B%x00%h%x00差分%x00"
    # -m が無いと、マージコミットの中で足した行が出ない。
    diff = ("-p", "--raw", "-m", "-U0", "--no-color", "--no-ext-diff")
    log = git([*opts, "-c", "core.quotePath=false", "log", *diff, f"--format={shown}", *revs], cwd)
    if log is None:
        raise RuntimeError(f"{repo} へ送るコミットを読めない")
    pieces = log.split("\0")[1:]
    for sha, kind, text in zip(pieces[::3], pieces[1::3], pieces[2::3]):
        if kind == "差分":
            text = added_text(text)
        found.append((f"{sha} の{kind}", hits(text, terms)))
    found = [f for f in dict.fromkeys((w, tuple(t)) for w, t in found) if f[1]]
    return private(repo, found[:20]) if found else None


def gh_target(ss, args, cwd):
    """書き込む先の owner/repo。書き込みでなければ None、自分の gist と新しいリポジトリは空文字列。"""
    call = ss.gh_call(args, cwd)
    group, sub, words = call["group"], call["sub"], call["words"]
    path = words[0].lstrip("/") if group == "api" else ""
    if group == "api":
        # ファイルから読む query は、書き込みかが決まらないので書き込みとみなす。
        reads = path == "graphql" and not re.search(r"\bmutation\b|=@|--input", " ".join(args))
        if sub == "GET" or reads:
            return None
        if path.startswith(("gists", "user/repos")):
            return ""
    elif group not in GH_GROUPS or sub not in GH_WRITES or (group == "repo" and "--private" in args):
        return None
    elif group == "gist":
        return ""
    url = next((w for w in words if re.match(r"https?://", w) and not path), "")
    m = re.match(r"https?://[^/]+/([^/]+/[^/]+)", url) or re.match(r"(?:https://[^/]+/)?repos/([^/{]+/[^/{]+)", path)
    if m:
        return repo_name(m.group(1))
    if group == "repo":
        repo = next((w for w in words if "/" in w), None)
        if sub in ("create", "new") and not repo:
            return ""
    else:
        repo = next((v for o, v in call["options"] if o in ("-R", "--repo")), None)
        repo = repo or next((args[k + 1] for k, a in enumerate(args[:-1]) if a in ("-R", "--repo")), None)
    if not repo or ss.UNKNOWN in repo:
        repo = git(["remote", "get-url", "origin"], cwd)
    return repo_name(repo) or None


def mentioned_files(command, parsed, cwd):
    """コマンドに書かれたファイル。--body-file、--body "$(cat <ファイル>)"、< <ファイル> の中身を見るために読む。"""
    named = [(w, where) for words, where in parsed for w in words[1:]]
    # リダイレクトの先は、単語に分けた結果に残らない。
    places = {cwd, *(where for _, where in parsed)}
    named += [(w, p) for w in re.findall(r"""<\s*["']?([^\s<>&()"'|;]+)""", command) for p in places]
    for w, where in named:
        path = os.path.join(where, os.path.expanduser(re.sub(r"^(?:-[^=]*=)?(?:[\w\[\]]+=)?@?", "", w)))
        if "\0" not in path and os.path.isfile(path) and os.path.getsize(path) <= MAX_FILE:
            with open(path, encoding="utf-8", errors="replace") as f:
                yield w, f.read()


def check_gh(ss, command, parsed, cwd, config):
    patterns, terms = config
    for args, where in ss.gh_commands(command, cwd):
        repo = gh_target(ss, args, where)
        if repo is None or (repo and not is_public(repo, patterns)):
            continue
        if args[:1] == ["repo"] and "--push" in args:
            return SPLIT_PUSH.format(repo=repo or "新しいリポジトリ")
        found = [("コマンド", hits(command, terms))]
        found += [(name, hits(text, terms)) for name, text in mentioned_files(command, parsed, cwd)]
        found = [f for f in found if f[1]]
        if found:
            return private(repo or "自分の gist か新しいリポジトリ", found)
    return None


# ---- 入口 ----


def check(payload):
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if payload.get("tool_name") != "Bash" or not GUARDED.search(command):
        return None
    import session_scope as ss

    cwd = payload.get("cwd") or "."
    parsed = list(commands(ss, command, cwd))
    notes, pushes, added, moved = [], [], [], False
    for words, where in parsed:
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
        elif sub == "push":
            pushes.append((opts, args, moved, where))
        if reason:
            return reason
        moved = moved or sub in MOVES_HEAD
    for args, _ in ss.gh_commands(command, cwd):
        reason = check_update_branch(args)
        if reason:
            return reason
    # 一覧は手で書くので壊れうる。ほかの検査を済ませてから読む。
    config = load_config()
    reason = None
    if config:
        reasons = (check_push(ss, *push, config) for push in pushes)
        reason = next((r for r in reasons if r), None) or check_gh(ss, command, parsed, cwd, config)
    if not reason and notes and payload.get("session_id") and first_time(ss, payload["session_id"], notes):
        return CHECK_OVERRIDE.format(notes="\n".join(notes))
    return reason


def main():
    try:
        reason = check(json.load(sys.stdin))
    except Exception as e:  # noqa: BLE001
        # exit 1 はツールを止めず、ユーザーにだけ知らせる。
        print(f"guard-conventions が失敗した（{type(e).__name__}: {str(e)[:200]}）", file=sys.stderr)
        sys.exit(1)
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
