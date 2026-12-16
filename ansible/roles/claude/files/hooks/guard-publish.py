#!/usr/bin/env python3
# 実行権限は、配置するときに Ansible が付ける。
# ruff: noqa: EXE001
"""公開でないリポジトリに触れたセッションから、公開リポジトリへ push か gh で書き込む前に、ユーザーの確認に回す PreToolUse フック。

書く内容が社内の情報かは機械では決まらないので、出どころと行き先だけで決める。公開かどうかは GitHub に聞く。社内の名前の一覧は、
公開リポジトリに置けず、手元に置いても漏れるので持たない。行き先も出どころも、確かめられなければ確認に回す。

push するコミットのメールアドレスは、セッションが触れた場所によらず見る。公開側の履歴にまだ無いものがあれば確認に回す。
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

# 共通の部品を読む前に止めないと、~/.claude/hooks に __pycache__ ができる。
sys.dont_write_bytecode = True

from command_guard import commands, git, git_call, positionals, run

GUARDED = re.compile(r"api\.github\.com|\b(?:push|gh)\b")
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
GH_TEXT = re.compile(r"-[bcFt]|--(?:body|body-file|comment|subject)(?:=|$)")

CONFIRM = (
    "{why} {where}に書き込む内容に、社内の情報や私的な情報が無いかを見てから許可する。"
    "push するコミットは `git log -p HEAD --not --remotes` で見られる。"
)
TOUCHED = "このセッションは、公開でないリポジトリか、公開かどうかが分からないリポジトリに触れている。"
UNCHECKED = "このセッションが公開でないリポジトリに触れたかを確かめられなかった。"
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
EVERY_REVISION = ["HEAD", "--branches", "--tags", "--remotes"]
# GitHub が公開用に割り当てるアドレス
NOREPLY = re.compile(r"(?:.+@users\.noreply\.|noreply@)github\.com")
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


def addresses_to_confirm(ss, command, cwd, seen):
    """公開されうる場所へ push するコミットの、公開側の履歴に無いメールアドレス。確かめられなければ例外を上げる。"""
    settled = is_settled(ss, command, cwd)
    calls = [(call, where) for words, where in commands(ss, command, cwd) if (call := git_call(ss, words))]
    pushes = []
    for (opts, sub, args), where in calls:
        if sub == "push":
            targets = push_targets(ss, opts, args, where, settled)
            if any(seen.get(t) not in ("PRIVATE", "INTERNAL") for t in targets):
                remote = push_remote(opts, args, where)
                pushes.append((opts, pushed_revisions(opts, args, remote, where), remote, where))
    for args, where in ss.gh_commands(command, cwd):
        call = ss.gh_call(args, where)
        creates = call["group"] == "repo" and call["sub"] in ("create", "new") and "--push" in args
        if creates and not {"--private", "--internal"} & set(args):
            source = [b for a, b in zip(args, args[1:]) if a in ("-s", "--source")]
            source += [a.split("=", 1)[1] for a in args if a.startswith("--source=")]
            pushes.append(([], ["HEAD"], "", os.path.join(where, os.path.expanduser((source or ["."])[0]))))
    pushes = [p for p in pushes if p[1]]
    if not pushes:
        return []
    # 動くディレクトリか、コミットに入るアドレスが、実行するまで決まらない。
    if not settled or SETS_ADDRESS.search(command):
        raise ValueError("unsettled")
    made = made_addresses(calls)
    moves = [(opts, args) for (opts, sub, args), _ in calls if sub in MOVES]
    found = set()
    for opts, revisions, remote, where in pushes:
        if moves:
            named = [a for _, args in moves for a in args if not a.startswith("-") and is_commit(opts, a, where)]
            revisions = [*EVERY_REVISION, *named]
        public = public_refs(opts, remote, where, seen)
        new = {a for a in made | addresses_in(opts, [*revisions, "--not", *public], where) if not NOREPLY.fullmatch(a)}
        # 公開側の履歴は長いので、新しいコミットがあるときだけ、1 回で読む。
        found |= new - addresses_in(opts, public, where) if new and public else new
    return sorted(found)


def is_codex(payload):
    return "turn_id" in payload


def check(ss, payload, command):
    """Claude Code ではユーザーの確認を求め、None を返す。確認を出せない Codex では、止める理由を返す。"""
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
    why = []
    try:
        if touched_private(ss, payload, command):
            why.append(TOUCHED)
    except Exception:  # noqa: BLE001
        why.append(UNCHECKED)
    try:
        addresses = addresses_to_confirm(ss, command, payload.get("cwd") or ".", seen)
        if addresses:
            more = f" ほか {len(addresses) - 3} 件" if len(addresses) > 3 else ""
            why.append(NEW_ADDRESS.format(addresses="、".join(addresses[:3]) + more))
    except Exception:  # noqa: BLE001
        why.append(UNCHECKED_ADDRESS)
    if not why:
        return None
    why = " ".join(why)
    known = [t for t in targets if seen.get(t)]
    where = f"公開リポジトリ {'、'.join(known)} " if known else "公開されうる場所"
    if is_codex(payload):
        return NO_PROMPT.format(why=why, where=where)
    decision = {"hookEventName": "PreToolUse", "permissionDecision": "ask"}
    decision["permissionDecisionReason"] = CONFIRM.format(why=why, where=where)
    print(json.dumps({"hookSpecificOutput": decision}, ensure_ascii=False))
    return None


if __name__ == "__main__":
    run(GUARDED, check)
