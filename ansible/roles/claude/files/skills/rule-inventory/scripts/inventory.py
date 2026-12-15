"""記憶領域に残ったルールの棚卸しに使う事実を集めて JSON で出す。

  inventory.py list [--cwd <パス>]   集める。記憶のファイルには書き込まない
  inventory.py done                  棚卸しを終えた時刻を記録する

flags は機械で拾える事実で、要らないという判定ではない。残すかは SKILL.md の手順で決める。
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

# MEMORY.md のうち、セッションの開始時に読まれる範囲。 https://code.claude.com/docs/en/memory
INDEX_MAX_LINES = 200
INDEX_MAX_BYTES = 25_000
# reload-claude-md.sh の MAX_PREMISES_CHARS と揃える。超えた分の前提は圧縮の後に戻らない。
MAX_PREMISES_CHARS = 3_500
# 名前の語の重なりがこれ以上なら、同じ話題かもしれない組として並べる。
SIMILAR = 0.6

# hooks/rule-inventory-notice.py の STAMP と揃える。
STAMP = Path(".local/state/rule-inventory/last-done")

LINK = re.compile(r"\]\(([^)\s]+\.md)\)")
# hooks/rule-inventory-notice.py の EXPIRY と揃える。
EXPIRY = re.compile(r"期限[:：]\s*(\d{4}-\d{2}-\d{2}|なし)")
KEPT = re.compile(r"移さない[:：]")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# 会話記録が消えても辿れる根拠。URL、PR と Issue の番号、脆弱性の ID、コミットの SHA（数字だけの語と英単語は除く）。
POINTER = re.compile(
    r"https?://|#\d+\b|\b(?:PR|Issue)\s*\d+|\bGHSA-|\bCVE-\d|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"
)
# セッションの ID は会話記録が消えると辿れないので、先頭の 8 桁を SHA と取り違えないよう外してから探す。
UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")
REASON = re.compile(r"^\W*(?:why\b|理由|なぜ)", re.MULTILINE | re.IGNORECASE)
TYPE_PREFIX = re.compile(r"^(?:user|feedback|project|reference)[_-]")

# save-session-state.sh が置く見出しと印。
PREMISES_HEADING = "## 決まった前提"
PREMISES_END = "<!-- 決まった前提はここまで"
WORKTREE = "--claude-worktrees-"


def encode(path):
    """session-state-path.sh と同じく、英数字以外を - にする。"""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def find_dir(key, base="/", unreadable=None):
    """encode() すると key になる実在のディレクトリを探す。無ければ None。

    一覧できずに調べられなかったディレクトリは unreadable に足す。空でなければ、None は「無い」を意味しない。

    - は区切りにも名前の中の文字にも読めて逆には戻せないので、実在する名前を順に当てる。
    """
    prefix = "-" if base == "/" else encode(base) + "-"
    if not key.startswith(prefix):
        return None
    rest = key[len(prefix) :]
    try:
        names = sorted(e.name for e in os.scandir(base) if e.is_dir())
    except OSError:
        if unreadable is not None:
            unreadable.append(base)
        return None
    for name in names:
        enc = encode(name)
        path = os.path.join(base, name)
        if rest == enc:
            return path
        if rest.startswith(enc + "-"):
            found = find_dir(key, path, unreadable)
            if found:
                return found
    return None


def read(path):
    return path.read_text(encoding="utf-8", errors="replace")


def front_matter(text):
    """先頭の --- の間を、字下げを無視した key: value として読む。"""
    m = re.match(r"---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", text, re.DOTALL)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.strip().partition(":")
        if sep and value.strip():
            meta[key] = value.strip().strip("\"'")
    return meta, text[m.end() :]


def age_days(path, meta, today):
    m = DATE.match(meta.get("modified", ""))
    if m:
        try:
            return (today - datetime.date.fromisoformat(m.group())).days
        except ValueError:
            pass
    return (today - datetime.date.fromtimestamp(path.stat().st_mtime)).days


def index_lines(text):
    """索引の行を、指しているファイル名ごとに返す。"""
    return {name: line for line in text.splitlines() for name in LINK.findall(line)}


def index_facts(path):
    if not path.is_file():
        return {"lines": 0, "bytes": 0, "over_limit": False}, {}
    text = read(path)
    lines, size = len(text.splitlines()), path.stat().st_size
    return (
        {"lines": lines, "bytes": size, "over_limit": lines > INDEX_MAX_LINES or size > INDEX_MAX_BYTES},
        index_lines(text),
    )


def memory_entry(path, line, transcripts, today):
    meta, body = front_matter(read(path))
    flags = []
    expiry = None
    if line is None:
        flags.append("unindexed")
    else:
        m = EXPIRY.search(line)
        expiry = m.group(1) if m else None
        if expiry is None:
            flags.append("no_expiry")
        elif expiry != "なし":
            try:
                if datetime.date.fromisoformat(expiry) < today:
                    flags.append("expired")
            except ValueError:
                flags.append("no_expiry")
    # 事実や資料の場所を書くメモリには理由が要らないので、行動を縛る feedback だけを見る。
    if meta.get("type") == "feedback" and not REASON.search(body):
        flags.append("no_reason")
    session = meta.get("originSessionId")
    transcript = transcripts.get(session)
    if not transcript and not POINTER.search(UUID.sub("", body)):
        flags.append("no_evidence")
    return {
        "file": str(path),
        "description": meta.get("description", ""),
        "type": meta.get("type"),
        "age_days": age_days(path, meta, today),
        "expiry": expiry,
        "keep_here": bool(line and KEPT.search(line)),
        "transcript": transcript,
        "flags": flags,
    }


def topic(path):
    return {w for w in re.split(r"[-_]", TYPE_PREFIX.sub("", Path(path).stem.lower())) if w}


def similar_pairs(entries):
    pairs = []
    for i, a in enumerate(entries):
        for b in entries[i + 1 :]:
            x, y = topic(a["file"]), topic(b["file"])
            if len(x & y) >= 2 and len(x & y) / len(x | y) >= SIMILAR:
                pairs.append([a["file"], b["file"]])
    return pairs


def state_facts(path, today):
    """セッション状態ファイルの大きさ、前提の行数、元のディレクトリの有無。"""
    premises, inside, in_fence = [], False, False
    for line in read(path).splitlines():
        # 節の外のコードブロックに引用された見出しは飛ばす。reload-claude-md.sh と同じ判定。
        if not inside and line.startswith("```"):
            in_fence = not in_fence
        elif not inside and not in_fence and line.rstrip() == PREMISES_HEADING:
            inside = True
            premises.append(line)
        elif inside and (line.startswith((PREMISES_END, "# ", "## "))):
            break
        elif inside:
            premises.append(line)
    rows = [p for p in premises if p.startswith("- ")]
    dates = sorted(m.group() for m in (DATE.search(r) for r in rows) if m)
    unreadable = []
    live = find_dir(path.stem, unreadable=unreadable)
    flags = []
    if live is None:
        flags.append("cwd_unknown" if unreadable else "cwd_gone")
    if len("\n".join(premises).encode("utf-16-le")) // 2 > MAX_PREMISES_CHARS:
        flags.append("premises_over_limit")
    return {
        "file": str(path),
        "cwd": live,
        "worktree": WORKTREE in path.stem,
        "bytes": path.stat().st_size,
        "age_days": (today - datetime.date.fromtimestamp(path.stat().st_mtime)).days,
        "premises": len(rows),
        "oldest_premise": dates[0] if dates else None,
        "flags": flags,
    }


def project_root(cwd):
    """cwd のメモリを持つディレクトリ。worktree とサブディレクトリは、リポジトリの main worktree とメモリを共有する。"""
    start = Path(os.path.abspath(cwd))
    for d in [start, *start.parents]:
        git = d / ".git"
        if git.is_file():
            m = re.match(r"gitdir: (/.+)/\.git/worktrees/", read(git))
            return m.group(1) if m else str(d)
        if git.is_dir():
            return str(d)
    return str(start)


def collect(home, cwd=None, today=None):
    today = today or datetime.date.today()
    claude = home / ".claude"
    errors = []
    transcripts = {p.stem: str(p) for p in (claude / "projects").glob("*/*.jsonl")}

    dirs = sorted(d for d in (claude / "projects").glob("*/memory") if d.is_dir())
    states = sorted((claude / "session-state").glob("*.md"))
    if cwd:
        key = encode(project_root(cwd))
        dirs = [d for d in dirs if d.parent.name == key]
        states = [s for s in states if s.stem == encode(os.path.abspath(cwd))]

    entries, projects = [], []
    for d in dirs:
        try:
            facts, index = index_facts(d / "MEMORY.md")
        except OSError as e:
            errors.append(f"{d}: {e}")
            continue
        files = sorted(p for p in d.rglob("*.md") if p != d / "MEMORY.md")
        if not files and not index:
            continue
        names = {str(p.relative_to(d)) for p in files}
        unreadable = []
        # cwd が None で cwd_unknown でもないプロジェクトのメモリは、そこでセッションを始められないので読まれない。
        projects.append(
            {
                "memory_dir": str(d),
                "cwd": find_dir(d.parent.name, unreadable=unreadable),
                "cwd_unknown": bool(unreadable),
                **facts,
                "dangling": [index[n].strip() for n in sorted(set(index) - names)],
            }
        )
        for p in files:
            try:
                entries.append(memory_entry(p, index.get(str(p.relative_to(d))), transcripts, today))
            except OSError as e:
                errors.append(f"{p}: {e}")

    session_state = []
    for s in states:
        try:
            session_state.append(state_facts(s, today))
        except OSError as e:
            errors.append(f"{s}: {e}")

    agents = []
    if not cwd:
        for d in sorted(p for p in (claude / "agent-memory").glob("*") if p.is_dir()):
            facts, _ = index_facts(d / "MEMORY.md")
            agents.append(
                {"agent": d.name, "files": len([p for p in d.rglob("*.md") if p != d / "MEMORY.md"]), **facts}
            )

    flagged = {}
    for e in [*entries, *session_state]:
        for f in e["flags"]:
            flagged[f] = flagged.get(f, 0) + 1
    return {
        "summary": {
            "memories": len(entries),
            "dangling": sum(len(p["dangling"]) for p in projects),
            "projects_gone": sum(p["cwd"] is None and not p["cwd_unknown"] for p in projects),
            "session_states": len(session_state),
            "premises": sum(s["premises"] for s in session_state),
            "flags": dict(sorted(flagged.items())),
        },
        "projects": projects,
        "memories": sorted(entries, key=lambda e: ("expired" not in e["flags"], -e["age_days"])),
        "similar": similar_pairs(entries),
        "session_state": sorted(session_state, key=lambda s: ("cwd_gone" not in s["flags"], -s["age_days"])),
        "agent_memory": agents,
        "errors": errors,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list")
    p.add_argument("--cwd", help="このディレクトリのプロジェクトだけを見る")
    sub.add_parser("done")
    args = parser.parse_args(argv)
    if args.command == "done":
        stamp = Path.home() / STAMP
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        return 0
    json.dump(collect(Path.home(), args.cwd), sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
