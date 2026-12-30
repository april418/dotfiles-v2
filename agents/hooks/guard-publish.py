#!/usr/bin/env python3
# 実行権限は、配置するときに Ansible が付ける。
# ruff: noqa: EXE001
"""公開リポジトリへ push か gh で書き込む内容に、公開でないリポジトリの名前があれば、ユーザーの確認に回す PreToolUse フック。

名前は、手元のクローンの remote から動くたびに拾い、公開かどうかを GitHub に聞いて分ける。一覧にして持つと、公開リポジトリには
置けず、手元に置いても漏れる。行き先・内容・名前のどれかを確かめられなければ、確認に回す。

push するコミットのメールアドレスも見る。公開側の履歴にまだ無いものがあれば確認に回す。
"""

import glob
import json
import os
import re
import subprocess
import sys
from typing import NamedTuple

# 共通の部品を読む前に止めないと、~/.claude/hooks に __pycache__ ができる。
sys.dont_write_bytecode = True

from command_guard import commands, git, git_call, positionals, run

GITHUB_API = re.compile(r"(?:api|uploads)\.github\.com")
GUARDED = re.compile(GITHUB_API.pattern + r"|\b(?:push|gh)\b")
GH_TIMEOUT = 10
GH_BATCH = 100

PUSH_VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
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
GH_TEXT = re.compile(r"-[A-Za-z]*[bcFt]|--(?:body|body-file|comment|subject)(?:=|$)")
# リポジトリの中身を丸ごと公開するもの
OPENS = re.compile(r"\b(?:private=false|visibility=public)\b|--visibility[= ]public\b")

# 文面を送るコマンドのオプション。どれにも無いオプションの値が動かす前に決まらなければ、確認に回す。
OPTIONS = {
    "gh": {
        # 値がファイルのパスになるもの
        "files": {"-F", "--body-file", "--notes-file", "--input", "--attach"},
        # 値の @ の後ろがファイルのパスになるもの
        "fields": set(),
        # 値が必ず文面で、- で始まってもオプションではないもの
        "texts": {"-b", "--body", "-t", "--title", "-n", "--notes", "--subject", "--description"},
        # 値が決まらなくても、文面にはならないもの
        "known": {
            *("-R", "--repo", "-H", "--head", "-B", "--base", "--match-head-commit", "--target", "--commit", "--ref"),
            *("-q", "--jq", "--json", "-X", "--method"),
        },
        # 1 文字のオプションの前にまとめて書ける、値を取らないもの
        "flags": "dsmracwefp",
    },
    "curl": {
        "files": {"-T", "--upload-file"},
        "fields": {"-d", "--data", "--data-ascii", "--data-binary", "--data-urlencode", "--json", "-F", "--form"},
        "texts": {"--data-raw"},
        "known": {"-H", "--header", "-u", "--user", "-o", "--output", "-w", "--write-out"},
        "flags": "sSLfiIkgvN",
    },
    "git": {
        "files": {"-F", "--file"},
        "fields": set(),
        "texts": {"-m", "--message"},
        "known": set(),
        "flags": "aqsvne",
    },
}
OPTIONS["api"] = {
    **OPTIONS["gh"],
    "files": OPTIONS["gh"]["files"] - {"-F"},
    "fields": {"-F", "--field"},
    "texts": {"-f", "--raw-field"},
    "flags": "i",
}
OPTIONS["gist"] = {**OPTIONS["gh"], "files": set(), "flags": "pw"}
# 位置引数が番号・パス・ワークフローの名前で、文面にならないもの
NUMBERED = {"pr", "issue", "api", "workflow"}
CURL_WRITES = re.compile(r"-[A-Za-z]*[XdFT]|--(?:request|data|json|form|upload-file)")
MAX_FILE = 20_000_000

# 手元のクローンを探す深さ（ホームディレクトリから数える）と、見ないディレクトリ
SEARCH_DEPTH = 4
NOT_SEARCHED = {"Library", "Applications", "Music", "Movies", "Pictures", "node_modules"}
REMOTE_URL = re.compile(r"^\s*url\s*=\s*(\S+)", re.MULTILINE)
# これより短いリポジトリ名は、ふつうの語と重なりやすいので owner/repo の形だけを探す。
MIN_NAME = 6
MAX_PLACES = 3

CONFIRM = (
    "{why} {where}に出してよい内容かを見てから許可する。"
    "push するコミットは `git log -p HEAD --not --remotes` で見られる。"
)
NAMED = "書き込む内容に、公開でないリポジトリか、その持ち主の名前がある（{places}）。"
UNCHECKED = "書き込む内容に公開でないリポジトリの名前があるかを確かめられなかった{reason}。"
NEW_ADDRESS = (
    "push するコミットの author か committer に、公開側の履歴にまだ無いメールアドレスがある（{addresses}）。"
    "公開してよいアドレスかを見る。違えば許可せず、このリポジトリの user.email を直し、push していないコミットに付け直す。"
    "どのコミットかは `git log --all --format=fuller -F --author='<アドレス>'`（committer なら --committer）で見られる。"
)
UNCHECKED_ADDRESS = "push するコミットのメールアドレスを確かめられなかった。"
# コミットを作るもの、push するコミットを変えうるもの、作るコミットのアドレスを変えうるもの
COMMITS = {"commit", "cherry-pick", "merge", "rebase", "revert", "am", "pull"}
MOVES = {"switch", "checkout", "reset", "cherry-pick", "merge", "rebase", "am", "pull", "branch", "tag", "update-ref"}
SETS_ADDRESS = re.compile(
    r"\bGIT_(?:AUTHOR|COMMITTER|CONFIG)|\bEMAIL=|\bconfig\b[^;&|\n]*\b(?:user|author|committer|include)"
)
# 手元の設定によらず同じ形で、増える行だけを出させる。--text が無いと、.gitattributes で -diff にしたファイルの中身が出ない。
DIFF = (
    *("-p", "-U0", "--text", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv", "--submodule=short"),
    *("--src-prefix=a/", "--dst-prefix=b/"),
)
# 同じコマンドの中で、作業ツリーか履歴に手元の別の内容を持ち込むもの
BRINGS = {
    ("stash", "pop"),
    ("stash", "apply"),
    ("restore", "--source"),
    ("restore", "-s"),
    ("add", "-f"),
    ("add", "--force"),
}
LOG = ("log", "--cc", "--no-show-signature", "--format=%x01commit %h%x01%B%x01diff")
EVERY_REVISION = ["HEAD", "--branches", "--tags", "--remotes"]
# GitHub が公開用に割り当てるアドレス
NOREPLY = re.compile(r"(?:.+@users\.noreply\.|noreply@)github\.com")
NO_PROMPT = (
    "止めた: {why} {where}への書き込みにはユーザーの確認が要るが、Codex のフックは確認を出せない。"
    "書き込む内容とコマンドを示し、ユーザーに自分で流してもらう。"
)

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GITHUB = re.compile(r"(?:https?://(?:[^/@\s]+@)?|ssh://git@|git@)github\.com[:/]([^/\s]+/[^/\s?#]+)")
NODE_ID = re.compile(r"(?<![\w-])(?:[A-Z][A-Za-z]{0,9}_[\w-]{8,}|MD[A-Za-z0-9+/]{10,}={0,2})(?![\w-])")
NODES = (
    "query=query($ids: [ID!]!) { nodes(ids: $ids) { ... on Repository { nameWithOwner } "
    "... on RepositoryNode { repository { nameWithOwner } } "
    "... on PullRequestReviewThread { repository { nameWithOwner } } } }"
)
# 終端は行の全体と一致し、<<- のときだけ先頭のタブを許す。
HERE = (
    r"<<(?P<dash>-)?[ \t]*(?P<quote>[\"'\\]?)(?P<end>[^\s\"'\\|;&<>()]+)[\"']?{rest}\n"
    r"(?P<body>.*?)^(?(dash)\t*)(?P=end)$"
)
HEREDOC = re.compile(HERE.format(rest=r"[^\n]*"), re.MULTILINE | re.DOTALL)
# $(cat <<'EOF' ... EOF) と、$(cat ファイル)・$(< ファイル)
READ = re.compile(
    r"\$\(\s*(?:cat\s+" + HERE.format(rest=r"[ \t]*") + r"|(?:cat\s+|<\s*)"
    r"(?P<path>\"[^\"$`]*\"|'[^']*'|[^\s\"'|;&<>()$`]+))\s*\)",
    re.MULTILINE | re.DOTALL,
)
# 終端を引用符で囲まないヒアドキュメントで、シェルが値に置き換えるもの
EXPANDED = re.compile(r"(?<!\\)(?:\$[\w({]|`)")
# READ を置き換える目印。値が決まらない印の NUL で始め、書き込む先を決める処理には決まらないものに見せる。
SOURCE = re.compile("\0\2(\\d+)\2")
QUOTED = r"\"(?:[^\"\\]|\\.)*\"|'[^']*'"
# ヒアドキュメントの始まり。<<< は除く。
OPENER = re.compile(r"(?<!<)<<(?!<)")
# ファイルへのリダイレクト。2> と >& は除く。
REDIRECT = re.compile(rf"(?<![0-9&<>])>[>|]?\s*(?!&)({QUOTED}|[^\s;&|()<>]+)", re.DOTALL)
# JSON・シェル・URL・git のパスで、別の文字を表す書き方。名前の直前にあると、英数字が続いて見える。
ESCAPED = re.compile(r"\\(?:u[0-9a-f]{4}|x[0-9a-f]{2}|[0-7]{3}|[abefnrtv])|%[0-9a-f]{2}")


class Unsure(Exception):
    """書き込む内容が、動かす前に決まらないこと。文面を確認画面に出す。"""


class Write(NamedTuple):
    """書き込むコマンド。targets は書き込む先の owner/repo の並びで、決まらないものは空文字列。settled は、動くリポジトリが決まること。"""

    kind: str
    opts: list
    args: list
    where: str
    targets: list
    settled: bool


def github_repo(url):
    """GitHub の URL の owner/repo。GitHub でなければ空文字列。"""
    m = GITHUB.match((url or "").strip())
    return re.sub(r"\.git$", "", m.group(1)).lower() if m else ""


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


def clones(folder, depth=SEARCH_DEPTH):
    """folder の下にあるクローンのルート。隠しディレクトリは見ない。"""
    try:
        with os.scandir(folder) as entries:
            inside = [e for e in entries if e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for e in inside:
        if e.name == ".git":
            yield folder
        elif depth and not e.name.startswith(".") and e.name not in NOT_SEARCHED:
            yield from clones(e.path, depth - 1)


def cloned_repos(cwd):
    """手元のクローンの remote にある、GitHub の owner/repo。"""
    here = git(["config", "--get-regexp", r"^remote\..*\.url$"], cwd) or ""
    found = {github_repo(line.partition(" ")[2]) for line in here.splitlines()}
    for folder in clones(os.path.expanduser("~")):
        try:
            with open(os.path.join(folder, ".git", "config"), encoding="utf-8", errors="replace") as f:
                found.update(github_repo(url) for url in REMOTE_URL.findall(f.read()))
        except OSError:
            continue
    return {r for r in found if REPO.fullmatch(r)}


def named_places(texts, targets, cwd):
    """texts の (場所, 文面) のうち、公開でないリポジトリか、その持ち主の名前がある場所。targets は公開の書き込み先。"""
    texts = [(place, text.lower()) for place, text in texts]
    texts = [(place, f"{text}\n{ESCAPED.sub(' ', text)}") for place, text in texts]
    repos = cloned_repos(cwd)
    used = {}
    for name in {n for r in repos for n in (r, *r.split("/"))}:
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])")
        # 正規表現は遅いので、文字列として含むものにだけ当てる。
        used[name] = {k for k, (_, text) in enumerate(texts) if name in text and pattern.search(text)}
    near = {r for r in repos if any(used[n] for n in r.split("/"))}
    kinds = visibility(near)
    private = {r for r in near if kinds.get(r) != "PUBLIC"}
    if not private:
        return []
    public = (near - private) | set(targets)
    # 書き込みは自分のアカウントの名前で出るので、自分の名前は隠すものに当たらない。
    me = graphql(["-f", "query=query { viewer { login } }"])["viewer"]["login"].lower()
    names = {r.split("/")[0] for r in private} - {me, *(t.split("/")[0] for t in targets)}
    names |= {n for r in private if len(n := r.split("/")[1]) >= MIN_NAME} - {r.split("/")[1] for r in public}
    names |= private
    hidden = re.compile("|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)), re.IGNORECASE)
    found = sorted({k for n in names for k in used[n]})
    return list(dict.fromkeys(hidden.sub("…", texts[k][0]) for k in found))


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


def push_remote(opts, args, cwd):
    """push する先として git が選ぶ、remote の名前か URL。"""
    remote = next((a.split("=", 1)[1] for a in args if a.startswith("--repo=")), "")
    remote = (positionals(args, PUSH_VALUE_OPTS) or [remote])[0]
    if not remote:
        branch = (git([*opts, "branch", "--show-current"], cwd) or "").strip()
        keys = (f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote")
        remote = next((v.strip() for v in (git([*opts, "config", "--get", k], cwd) for k in keys) if v), "origin")
    return remote


def push_targets(ss, opts, args, cwd, settled):
    """push する先の owner/repo の並び。GitHub でないか決まらないものは空文字列で、外に送らなければ空の並び。"""
    if {"--dry-run", "-n", "--delete", "-d"} & set(args):
        return []
    remote = push_remote(opts, args, cwd)
    if ss.UNKNOWN in remote or (not settled and not github_repo(remote)):
        return [""]
    urls = (git([*opts, "remote", "get-url", "--push", "--all", remote], cwd) or remote).split()
    return [github_repo(u) for u in urls if not u.startswith(("/", ".", "~", "file:"))]


def queries(call):
    return [v.partition("=")[2] for _, v in call["options"] if v.startswith("query=")]


def query_text(value, given, sources, where):
    """query= の値の文面。$(cat …)・$(< …)・@ファイルは中身に置き換える。動かす前に決まらなければ None。

    given は目印に置き換える前のコマンド、sources は inlined が返す目印の中身である。
    """
    if value.startswith("@"):
        # 変数で書いたパスは同じコマンドの代入から解決されていて、変数で書き換える所にはファイル名が出ない。
        literal = re.search(rf"@[\"']?{re.escape(value[1:])}[\"']?(?![^\s;&|)])", without_bodies(given))
        return query_file(value[1:], given, where) if literal else None
    found = []
    for k, piece in enumerate(SOURCE.split(value)):
        kind, source = ("text", piece) if k % 2 == 0 else sources[int(piece)]
        found.append(source if kind == "text" else query_file(source, given, where))
    if None in found or any("\0" in f for f in found):
        return None
    return "".join(found)


def query_file(path, given, where):
    """query を読むファイルの中身。同じコマンドが書き換えうるものと、読めないものは None。"""
    if not path or path == "-" or re.search(r"[\0$`*?]", path):
        return None
    # リダイレクト・tee・cp などで同じコマンドが書くファイルは、フックの時点の中身と違いうる。読む所のほかに名前があれば読まない。
    if without_bodies(given).count(os.path.basename(path)) > 1:
        return None
    full = os.path.join(where, os.path.expanduser(path))
    if not os.path.isfile(full) or os.path.getsize(full) > MAX_FILE:
        return None
    with open(full, encoding="utf-8", errors="replace") as f:
        return f.read()


def mutation_targets(ss, call):
    """mutation が書き換えるもののリポジトリ。対象は ID で決まるので、GitHub に聞く。"""
    given = " ".join(v for _, v in call["options"])
    ids = sorted(set(NODE_ID.findall(given)))[:GH_BATCH]
    if not ids or ss.UNKNOWN in given or "=@" in given:
        return [""]
    nodes = graphql([*("-f", NODES), *(a for i in ids for a in ("-f", f"ids[]={i}"))])["nodes"]
    return [((n or {}).get("repository") or n or {}).get("nameWithOwner", "").lower() for n in nodes]


def gh_targets(ss, args, cwd, settled, given="", sources=()):
    """書き込む先の owner/repo の並び。gist・新しいリポジトリ・決まらないものは空文字列で、書き込みでなければ空の並び。

    given と sources は query_text に渡す。
    """
    call = ss.gh_call(args, cwd)
    group, sub, words = call["group"], call["sub"], call["words"]
    path = words[0].lstrip("/") if group == "api" else ""
    text = " ".join(args)
    # gh repo の -h は、ホームページの URL を取る。
    if "--help" in args or ("-h" in args and group != "repo"):
        return []
    if path == "graphql":
        found = [query_text(q, given, sources, cwd) for q in queries(call)]
        query = " ".join(f for f in found if f)
        # 中身の決まらない query は、書き込みかが決まらないので書き込みとみなす。
        unread = not query.strip() or None in found or "--input" in text
        return mutation_targets(ss, call) if unread or re.search(r"\bmutation\b", query) else []
    if group == "api":
        if sub == "GET":
            return []
        if opens_repo(call, args) or path.startswith(("gists", "user/repos", "orgs/")):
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
    elif opens_repo(call, args):
        return [""]
    url = next((w for w in words if re.match(r"https?://", w) and not path), "")
    m = re.match(r"https?://[^/]+/([^/]+/[^/]+)", url) or re.match(r"(?:https://[^/]+/)?repos/([^/{]+/[^/{]+)", path)
    if m:
        repo = m.group(1)
    elif group == "repo":
        repo = next((w for w in words if "/" in w), None)
    else:
        repo = named_repo(args)
    if not repo:
        return remote_repos(cwd, settled)
    repo = "/".join(re.sub(r"\.git$", "", repo).split("/")[-2:]).lower()
    return [repo if REPO.fullmatch(repo) else ""]


def named_repo(args):
    """-R と --repo の値。値を取らないオプションの直後でも拾うよう、引数を順に見る。"""
    for before, arg in zip(["", *args], args):
        if before in ("-R", "--repo"):
            return arg
        m = re.match(r"(?:-R|--repo=)(.+)", arg)
        if m:
            return m.group(1)
    return None


def opens_repo(call, args):
    """公開でないリポジトリを公開に変えうる呼び出しか。"""
    if call["group"] not in ("api", "repo"):
        return False
    path = (call["words"] or [""])[0].lstrip("/")
    edits = call["sub"] == "PATCH" and re.fullmatch(r"repos/[^/]+/[^/]+", path) and "--input" in " ".join(args)
    return bool(edits or OPENS.search(" ".join(args)))


def find_writes(ss, given, cwd):
    """given は目印に置き換える前のコマンド。"""
    command, sources = inlined(given)
    settled = is_settled(ss, command, cwd)
    found = []
    for words, where in commands(ss, command, cwd):
        call = git_call(ss, words)
        if call and call[1] == "push":
            # git_call は、決まらない -C を捨てる。
            known = settled and ss.UNKNOWN not in "".join(words[: len(words) - len(call[2])])
            targets = push_targets(ss, call[0], call[2], where, known)
            found.append(Write("push", call[0], call[2], where, targets, known))
        elif call and call[1] == "subtree" and "push" in call[2]:
            found.append(Write("subtree", call[0], call[2], where, [""], settled))
        curl = os.path.basename(words[0]) == "curl" and any(GITHUB_API.search(w) for w in words)
        if curl and any(CURL_WRITES.match(w) for w in words):
            found.append(Write("curl", [], words[1:], where, [""], settled))
    for args, where in ss.gh_commands(command, cwd):
        found.append(Write("gh", [], args, where, gh_targets(ss, args, where, settled, given, sources), settled))
    return [w for w in found if w.targets]


def without_bodies(command):
    """ヒアドキュメントの本文を除いたコマンド。"""
    return HEREDOC.sub(lambda m: m.group(0).partition("\n")[0], command)


def without_text(command):
    """ヒアドキュメントの本文を除き、引用符の中を _ にしたコマンド。"""
    return re.sub(QUOTED, "_", without_bodies(command), flags=re.DOTALL)


def writes_only_heredocs(command):
    """コマンドが書くファイルと、gh・git・curl の標準入力が、どれもヒアドキュメントの本文そのものか。"""
    parts = re.split(r"(\|\|?|&&|[;\n])", re.sub(r"\\\n", " ", without_text(command)))
    found, before = False, (False, "")
    for op, part in zip(["", *parts[1::2]], parts[::2]):
        words = [w for w in part.split() if not re.match(r"\w+=", w)]
        head = os.path.basename(words[0]) if words else ""
        here = bool(OPENER.search(part))
        piped = op == "|" and before == (True, "cat")
        if here and head not in ("cat", "tee", "gh", "git", "curl"):
            return False
        if op == "|" and head in ("gh", "git", "curl") and not piped:
            return False
        if (head == "tee" or REDIRECT.search(part.replace("/dev/null", ""))) and not (
            here or (head == "tee" and piped)
        ):
            return False
        found, before = found or here, (here, head)
    return found


class Sent:
    """コマンドが送る文面を集める。文面が決まらないものがあれば Unsure を上げる。"""

    def __init__(self, ss, command):
        self.ss = ss
        self.command, self.sources = inlined(command)
        # 本文は元のコマンドから取る。目印に置き換えた後だと、本文に書いた $(cat ...) の文字が落ちる。
        found = list(HEREDOC.finditer(command))
        self.heredocs = [m.group("body") for m in found]
        if any(not m.group("quote") and EXPANDED.search(m.group("body")) for m in found):
            raise Unsure("ヒアドキュメントの中に、シェルが置き換える値がある")
        rest = re.sub(QUOTED, "_", HEREDOC.sub("", command), flags=re.DOTALL)
        if OPENER.search(rest) or any(OPENER.search(m.group(0).partition("\n")[0][2:]) for m in found):
            raise Unsure("ヒアドキュメントの本文を読み取れない")
        self.only_heredocs = writes_only_heredocs(self.command)
        written = [t.strip("\"'") for t in REDIRECT.findall(without_bodies(self.command))]
        self.written = {os.path.expanduser(t) for t in written}

    def read(self, path, where):
        """送るファイルの中身。同じコマンドのヒアドキュメントで書くファイルは、本文を別に見るので空でよい。"""
        if "\0" in path:
            raise Unsure("送るファイルのパスが決まらない")
        full = os.path.join(where, os.path.expanduser(path))
        made = os.path.expanduser(path) in self.written or any("$" in t for t in self.written)
        if (made or not os.path.isfile(full)) and not self.only_heredocs:
            raise Unsure("標準入力の中身が決まらない" if path == "-" else "送るファイルの中身が決まらない")
        if not os.path.isfile(full):
            return ""
        if os.path.getsize(full) > MAX_FILE:
            raise Unsure("送るファイルが大きい")
        with open(full, encoding="utf-8", errors="replace") as f:
            # UTF-16 でも英数字を拾えるよう、NUL を除く。
            return f.read().replace("\0", "")

    def fill(self, text, where):
        """$(cat ...) の目印を、読む中身に置き換える。"""

        def content(m):
            kind, value = self.sources[int(m.group(1))]
            return value if kind == "text" else self.read(value, where)

        return SOURCE.sub(content, text)

    def arguments(self, args, where, rules, positional=False):
        """引数に書いた文面と、引数で渡したファイルの (場所, 文面)。positional は、位置引数が文面にならないこと。"""
        for before, arg in zip(["", *args], args):
            # -am のようにまとめた形は、最後の 1 文字が値を取る。
            given = [(re.sub(r"^-[A-Za-z]+([A-Za-z])$", r"-\1", before), arg)]
            attached = re.match(rf"(--[\w-]+)=(.*)|-[{rules['flags']}]*([A-Za-z])(.+)", arg, re.DOTALL)
            if attached and given[0][0] not in rules["texts"]:
                long, long_value, short, value = attached.groups()
                given.append((long, long_value) if long else (f"-{short}", value))
            paths = [p for p in (file_in(option, value, rules) for option, value in given) if p is not None]
            for path in paths:
                yield f"ファイル {path}", self.read(self.fill(path, where), where)
            if paths:
                continue
            filled = self.fill(arg, where)
            harmless = any(option in rules["known"] for option, _ in given) or (
                positional
                and (not arg.startswith("-") and (not before.startswith("-") or re.match(r"/?repos/|https?://", arg)))
            )
            if self.ss.UNKNOWN in filled and not harmless:
                raise Unsure("引数の値が決まらない")
            yield "コマンドに書いた文面", filled

    def gh(self, args, where):
        call = self.ss.gh_call(args, where)
        group = call["group"]
        if opens_repo(call, args):
            raise Unsure("リポジトリの中身がすべて公開される")
        if re.search(r"\bxargs\b", without_text(self.command)):
            raise Unsure("xargs が渡す値が決まらない")
        rules = OPTIONS["api" if group in ("api", "workflow") else "gist" if group == "gist" else "gh"]
        yield from self.arguments(args, where, rules, positional=group in NUMBERED)
        files = []
        for arg in args if group in ("gist", "release") else ():
            files += [arg] if arg == "-" else glob.glob(os.path.join(where, os.path.expanduser(arg.partition("#")[0])))
        if group == "gist" and call["sub"] in ("create", "new") and not files:
            files = ["-"]
        for path in files:
            if path == "-" or os.path.isfile(path):
                yield f"ファイル {os.path.basename(path)}", self.read(path, where)

    def pushed(self, opts, args, revisions, where):
        """push で公開されるブランチとタグの名前、コミットの (場所, 文面)。"""
        names = [git([*opts, "branch", "--show-current"], where) or "", *positionals(args, PUSH_VALUE_OPTS)[1:]]
        if {"--all", "--branches", "--tags", "--mirror"} & set(args) or any(
            re.search(r"[*\0]|^\+?:$", n) for n in names
        ):
            names.append(git([*opts, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/tags"], where) or "")
        yield "ブランチかタグの名前", "\n".join(names)
        log = git([*opts, *LOG, *DIFF, *revisions], where)
        if log is None:
            raise Unsure("push するコミットを読めない")
        for entry in log.replace("\0", "").split("\1commit ")[1:]:
            commit, message, diff = entry.split("\1", 2)
            yield f"コミット {commit} のメッセージ", message
            yield from added(f"コミット {commit} の", diff)

    def committed(self, calls):
        """push と同じコマンドの git が作るブランチ・タグ・コミットの (場所, 文面)。"""
        subs = {sub for (_, sub, _), _ in calls}
        if "commit" in subs:
            # echo や printf で書き足す文面は、フックの時点ではまだファイルに無い。動く場所の指定は文面ではない。
            yield "コマンドに書いた文面", re.sub(rf"(?:\bcd|\bpushd|\s-C)\s+(?:{QUOTED}|\S+)", " ", self.command)
        for (opts, sub, args), where in calls:
            if sub in ("am", "apply") or any((sub, a.partition("=")[0]) in BRINGS for a in args):
                raise Unsure(f"git {sub} が持ち込む内容が決まらない")
            if sub in ("commit", "tag"):
                yield from self.arguments(args, where, OPTIONS["git"])
            elif sub in MOVES | COMMITS | {"worktree"}:
                if sub in ("switch", "checkout", "branch", "worktree") and self.ss.UNKNOWN in "".join(args):
                    raise Unsure("ブランチの名前が決まらない")
                yield "ブランチかタグの名前", "\n".join(a for a in args if not a.startswith(("/", "~")))
            if sub == "commit":
                yield from self.uncommitted(opts, where)
            if sub in ("add", "stage") and "commit" in subs:
                yield from self.untracked(opts, args, where)

    def uncommitted(self, opts, where):
        """追跡しているファイルの、まだコミットしていない変更の (場所, 文面)。"""
        diff = git([*opts, "diff", *DIFF, "HEAD"], where)
        if diff is None:
            raise Unsure("コミットする変更を読めない")
        yield from added("これから作るコミットの", diff.replace("\0", ""))

    def untracked(self, opts, args, where):
        """git add が足す、追跡していないファイルの (場所, 文面)。"""
        paths = [a for a in args if not a.startswith("-")]
        if not paths or self.ss.UNKNOWN in "".join(paths):
            paths = [":/"]
        top = (git([*opts, "rev-parse", "--show-toplevel"], where) or "").strip()
        new = git([*opts, "ls-files", "-o", "--exclude-standard", "--full-name", "-z", "--", *paths], where)
        if new is None or not top:
            raise Unsure("コミットするファイルを読めない")
        for path in new.split("\0")[:-1]:
            full, text = os.path.join(top, path), ""
            if os.path.islink(full):
                text = os.readlink(full)
            # 入れ子のリポジトリは、中身がコミットに入らない。
            elif os.path.isfile(full):
                text = self.read(full, top)
            yield f"これから作るコミットの {path}", f"{path}\n{text}"


def file_in(option, value, rules):
    """オプションの値が指すファイルのパス。ファイルでなければ None。"""
    if option in rules["files"]:
        return value
    if option not in rules["fields"]:
        return None
    # --data-urlencode は、名前の直後の @ もファイルの印とみなす。
    m = re.match(r"[^=@]*=?@(.*)" if option == "--data-urlencode" else r"(?:[^=@]*=)?@(.*)", value, re.DOTALL)
    return m.group(1) if m else None


def added(place, diff):
    """diff で増える (場所, 文面)。文面は、足した行と、新しいファイルならそのパス。"""
    path, lines, in_hunk = "", [], False
    for line in [*diff.split("\n"), "diff --"]:
        if line.startswith("diff --"):
            if lines:
                yield f"{place} {path}", "\n".join(lines)
            # マージコミットの見出しは diff --cc <パス> になる。
            path = re.sub(r"diff --(?:git .* \"?b/|\w+ )|\"$", "", line)
            lines, in_hunk = [], False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk:
            lines += [path] if line.startswith("new file mode") else []
        # 文脈の行は出させていないので、消した行のほかは足した行である。git() が CR を改行にした続きには、記号が無い。
        elif not line.startswith(("-", " -")):
            lines.append(line)


def inlined(command):
    """$(cat ...) を目印に置き換えたコマンドと、目印の番号ごとの ("text", 文面) か ("file", パス)。"""
    sources = []

    def mark(m):
        body = m.group("body")
        if body is not None and not m.group("quote") and EXPANDED.search(body):
            return m.group(0)
        sources.append(("file", m.group("path").strip("\"'")) if body is None else ("text", body))
        return f"\0\2{len(sources) - 1}\2"

    return READ.sub(mark, command), sources


def pushed_revisions(opts, args, remote, cwd):
    """push するコミットを git log に渡す形。どれを送るか決まらなければ、手元の全部を返す。"""
    if {"--all", "--branches"} & set(args):
        return ["--branches"]
    sources = [a.lstrip("+").split(":")[0] if a.strip("+:") else "*" for a in positionals(args, PUSH_VALUE_OPTS)[1:]]
    if not sources:
        settings = [git([*opts, "config", "--get-all", f"remote.{remote}.{k}"], cwd) for k in ("push", "mirror")]
        matching = (git([*opts, "config", "--get", "push.default"], cwd) or "").strip() == "matching"
        sources = ["*" if matching or any(settings) else "HEAD"]
    # 空なら、リモートのブランチを消すだけの指定である。
    sources = [s for s in sources if s]
    if "--mirror" in args or not all(is_commit(opts, s, cwd) for s in sources):
        return EVERY_REVISION
    return [*sources, *(["--tags"] if "--tags" in args else [])]


def is_commit(opts, name, cwd):
    return "\0" not in name and bool(
        git([*opts, "rev-parse", "-q", "--verify", "--end-of-options", f"{name}^{{commit}}"], cwd)
    )


def addresses_in(opts, revisions, cwd):
    """revisions のコミットの author と committer のメールアドレス。読めなければ例外を上げる。"""
    out = git([*opts, "log", "--no-show-signature", "--format=%ae%n%ce", *revisions], cwd)
    if out is None:
        raise ValueError("git log")
    return set(out.splitlines()) - {""}


def public_refs(opts, remote, cwd, seen):
    """公開側の履歴とみなす、手元の追跡ブランチを git log に渡す形。"""
    names = (git([*opts, "remote"], cwd) or "").split()
    repos = {n: github_repo(git([*opts, "remote", "get-url", n], cwd)) for n in names}
    kinds = {**seen, **visibility(r for r in repos.values() if r and r not in seen)}
    # fork に upstream のコミットを送るときのように、ほかの公開リポジトリにあるコミットも公開済みに数える。
    return [f"--remotes={n}" for n, r in repos.items() if (kinds.get(r) == "PUBLIC" if r else n == remote)]


def made_addresses(calls):
    """コマンドが作るコミットのメールアドレス。"""
    found = set()
    for (opts, sub, args), where in calls:
        if sub in COMMITS:
            found.update(git([*opts, "var", who], where) or "" for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"))
            found.update(b for a, b in zip(args, args[1:]) if a == "--author")
            found.update(a for a in args if a.startswith("--author="))
    return set(re.findall(r"<([^<>]+)>", " ".join(found)))


def git_calls(ss, command, cwd):
    return [(call, where) for words, where in commands(ss, command, cwd) if (call := git_call(ss, words))]


def find_pushes(ss, command, cwd, writes, seen):
    """writes のうち push するものの (git のオプション, 引数, 新しく公開するコミット, 公開側の履歴, 動くディレクトリ)。

    コミットと履歴は git log に渡す形で返す。決まらなければ例外を上げる。
    """
    pushes = []
    for kind, opts, args, where, _, settled in writes:
        if kind == "push":
            remote = push_remote(opts, args, where)
            pushes.append((opts, args, pushed_revisions(opts, args, remote, where), remote, where, settled))
        elif kind == "gh" and ss.gh_call(args, where)["group"] == "repo" and "--push" in args:
            source = [b for a, b in zip(args, args[1:]) if a in ("-s", "--source")]
            source += [a.split("=", 1)[1] for a in args if a.startswith("--source=")]
            folder = os.path.join(where, os.path.expanduser((source or ["."])[0]))
            pushes.append(([], [], ["HEAD"], "", folder, settled))
    pushes = [p for p in pushes if p[2]]
    if not all(p[-1] for p in pushes):
        raise Unsure("push が動くディレクトリが決まらない")
    moves = [(opts, args) for (opts, sub, args), _ in git_calls(ss, command, cwd) if sub in MOVES]
    found = []
    for opts, args, revisions, remote, where, _ in pushes:
        if moves:
            named = [a for _, words in moves for a in words if not a.startswith("-") and is_commit(opts, a, where)]
            revisions = [*EVERY_REVISION, *named]
        public = public_refs(opts, remote, where, seen)
        found.append((opts, args, [*revisions, "--not", *public], public, where))
    return found


def addresses_to_confirm(ss, command, cwd, pushes):
    """push するコミットの、公開側の履歴に無いメールアドレス。確かめられなければ例外を上げる。"""
    if pushes and SETS_ADDRESS.search(command):
        raise ValueError("unsettled")
    made = made_addresses(git_calls(ss, command, cwd)) if pushes else set()
    found = set()
    for opts, _, revisions, public, where in pushes:
        new = {a for a in made | addresses_in(opts, revisions, where) if not NOREPLY.fullmatch(a)}
        # 公開側の履歴は長いので、新しいコミットがあるときだけ、1 回で読む。
        found |= new - addresses_in(opts, public, where) if new and public else new
    return sorted(found)


def places_to_confirm(ss, command, cwd, writes, pushes, seen):
    """書き込む内容のうち、公開でないリポジトリの名前がある場所。確かめられなければ例外を上げる。"""
    if any(w.kind == "subtree" for w in writes):
        raise Unsure("git subtree が作るコミットが決まらない")
    sent = Sent(ss, command)
    texts = [("ヒアドキュメント", text) for text in sent.heredocs]
    for opts, args, revisions, _, where in pushes:
        texts += sent.pushed(opts, args, revisions, where)
    if pushes:
        texts += sent.committed(git_calls(ss, sent.command, cwd))
    for w in writes:
        if w.kind == "gh":
            texts += sent.gh(w.args, w.where)
        elif w.kind == "curl":
            texts += sent.arguments(w.args, w.where, OPTIONS["curl"], positional=True)
    return named_places(texts, [t for t, kind in seen.items() if kind == "PUBLIC"], cwd)


def several(found):
    """確認画面に並べる形。多ければ残りは数だけにする。"""
    return "、".join(found[:MAX_PLACES]) + (f" ほか {len(found) - MAX_PLACES} 件" if len(found) > MAX_PLACES else "")


def is_codex(payload):
    return "turn_id" in payload


def check(ss, payload, command):
    """Claude Code ではユーザーの確認を求め、None を返す。確認を出せない Codex では、止める理由を返す。"""
    cwd = payload.get("cwd") or "."
    given, command = command, inlined(command)[0]
    seen, writes, pushes = {}, None, None
    try:
        writes = find_writes(ss, given, cwd)
        seen = visibility(t for w in writes for t in w.targets if t)
    except Exception:  # noqa: BLE001
        # 読めない push と gh は書き込みとみなし、聞けなかった書き込み先は公開とみなす。
        if writes is None and not re.search(r"\b(?:push|gh)\b", command):
            return None
    if writes is not None:
        writes = [w for w in writes if any(seen.get(t) not in ("PRIVATE", "INTERNAL") for t in w.targets)]
        if not writes:
            return None
    why = []
    try:
        pushes = find_pushes(ss, command, cwd, writes, seen)
        places = places_to_confirm(ss, given, cwd, writes, pushes, seen)
        if places:
            why.append(NAMED.format(places=several(places)))
    except Unsure as e:
        why.append(UNCHECKED.format(reason=f"（{e}）"))
    except Exception:  # noqa: BLE001
        why.append(UNCHECKED.format(reason=""))
    try:
        addresses = addresses_to_confirm(ss, command, cwd, pushes)
        if addresses:
            why.append(NEW_ADDRESS.format(addresses=several(addresses)))
    except Exception:  # noqa: BLE001
        why.append(UNCHECKED_ADDRESS)
    if not why:
        return None
    why = " ".join(why)
    known = sorted({t for w in writes or [] for t in w.targets if seen.get(t) == "PUBLIC"})
    where = f"公開リポジトリ {'、'.join(known)} " if known else "公開されうる場所"
    if is_codex(payload):
        return NO_PROMPT.format(why=why, where=where)
    decision = {"hookEventName": "PreToolUse", "permissionDecision": "ask"}
    decision["permissionDecisionReason"] = CONFIRM.format(why=why, where=where)
    print(json.dumps({"hookSpecificOutput": decision}, ensure_ascii=False))
    return None


if __name__ == "__main__":
    run(GUARDED, check)
