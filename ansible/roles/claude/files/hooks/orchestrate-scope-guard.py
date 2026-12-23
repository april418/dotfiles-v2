"""担当の外の PR と Issue への書き込みと、そのマージや着手を勧める問いを止める PreToolUse フック。

担当は session_scope.py が会話記録から拾う。止めるのは次の 4 つで、exit 2 で止め、理由を stderr でモデルに渡す。

- 書き込み: gh pr・gh issue・gh api で、担当にもユーザーの発言にも無い PR と Issue を書き換える。対象を変数や
  ブランチ名で書いていて番号が決まらないものも、番号で書き直させる
- ユーザーが止めたもののマージとクローズ: 自分で作ったものでも止める
- 問い（AskUserQuestion と wrap_up）: 担当の外のものの着手・マージ・クローズを勧める。wrap_up では、断られた問いと、
  頼まれていない作業について 2 つの発言をまたいで聞いても答えの無かった問いを、もう一度聞くのも止める。始めた作業と
  頼まれた作業の問いは、別の話で流れただけのことがあるので、回数では止めない。AskUserQuestion は答えが返るまで
  待つので、繰り返しにならない
- 広い検索: org やユーザーの全体の PR と Issue を検索する前に、担当の一覧を 1 回渡す。一覧を見てから同じ検索を打ち直せば通る

1 つ目から 3 つ目は /orchestrate を呼んだセッションでだけ働く。ほかのセッションは、番号を言わずに「この PR をマージして」
と頼まれて始まることが多く、会話記録からは対象が決まらない。

settings.json では、ファイルがあるときだけ python3 で呼ぶ。python3 はファイルが無いと exit 2 で終わり、すべての Bash が止まる。

抜け方は、ユーザーが対象を番号か URL で挙げることである。このスクリプトの不具合でツールを止めないよう、失敗したら通す。
"""

import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True

import session_scope as ss

GUARDED = re.compile(r"\bgh\b")
WIDE = re.compile(
    r"^--(?:owner|author|assignee|involves|mentions|commenter|review-requested|reviewed-by)$"
    r"|\b(?:org|user|author|assignee|involves|review-requested)(?::|%3A)"
)
# 1 つのリポジトリに絞った検索
NARROW = re.compile(r"^(?:--repo|-R)$|\brepo(?::|%3A)")

ESCAPE = (
    "ユーザーが頼んだ作業なら、ユーザーが番号か URL で挙げた後に打ち直す。頼まれていなければ、調べも勧めもせずに、"
    "自分の担当に戻る。担当の一覧は `python3 ~/.claude/hooks/session_scope.py` で出る。"
)
OUTSIDE = (
    "止めた: {refs} は、このセッションの担当（自分で作った PR と Issue、着手の目印を付けた Issue）にも、ユーザーの発言にも"
    "無い。自分の作業の依存の先や、同じ GitHub ユーザーの名義のものは、担当ではない。"
) + ESCAPE
REFUSED = (
    "止めた: {refs} には、ユーザーが止めたと読める発言がある。マージも閉じもしない。読み違いなら、ユーザーが番号か URL で"
    "頼み直した後に打ち直す。"
)
UNRESOLVED = (
    "止めた: 書き換える PR か Issue の番号が、コマンドの文字からは決まらない。対象を `<番号> --repo <OWNER/REPO>` か URL で、"
    "変数やブランチ名を使わずに書いて打ち直す。対象が複数なら 1 つずつ並べる。"
)
OUTSIDE_ASK = (
    "止めた: {refs} の{verb}を勧めている。このセッションの担当にも、ユーザーの発言にも無い作業なので、問いから外す。"
    "自分の作業がその先を待つなら、待っていることだけを書く。聞けるのは、ユーザーが番号か URL で挙げるか、着手なら"
    "バックログを進めるよう言った後である。"
)
REPEATED = (
    "止めた: {refs} の{verb}は、前に断られたか、頼まれていない作業で、繰り返し聞いて答えが無い。聞き直さずに、問いから外す。"
    "ユーザーが対象を挙げるか、残りや状況を聞くか、再開を促したときにだけ、もう一度挙げる。"
)
WIDE_SEARCH = (
    "止めた: org やユーザーの全体の PR と Issue を検索する前に、このセッションの担当を見る。ユーザーが残りや状況を聞いているなら、この一覧と"
    "自分の Issue の状況のコメントで答える。それで足りず、広い検索が要ると分かったときだけ、同じコマンドを打ち直す。\n{listing}"
)


def check_writes(calls, scope):
    writes = [c for c in calls if ss.is_write(c)]
    found = []
    ss.load_parents([r for c in writes for r in ss.complete(scope, c["refs"], c["cwd"], mine=False)])
    for call in writes:
        closing = (call["group"] in ("pr", "issue") and call["sub"] in ("merge", "close")) or call.get("merge")
        refused = [r for r in ss.complete(scope, call["refs"], call["cwd"], mine=False) if ss.known(r, scope["banned"])]
        if closing and refused:
            return REFUSED.format(refs="、".join(refused))
        outside = ss.outside(scope, call["refs"], call["cwd"], writing=True)
        found += [r for r in outside if not ss.guessed(scope, r, closing)]
    if found:
        return OUTSIDE.format(refs="、".join(dict.fromkeys(found)))
    # 同じコマンドの中で作ったものの番号は、変数で受けるしかない。
    made = any(c["sub"] in ("create", "new") for c in calls)
    return UNRESOLVED if any(c["unknown"] for c in writes) and not made else None


def is_wide(call):
    words = [*call["words"], *(w for option in call["options"] for w in option)]
    if call["group"] == "status":
        return True
    if call["group"] == "search":
        wide = call["sub"] in ("prs", "issues")
    else:
        path = call["words"][0].lstrip("/") if call["group"] == "api" else ""
        if re.match(r"(?:orgs/[^/]+/|user/)?issues\b", path):
            return True
        wide = path.startswith("search/issues") or (path == "graphql" and any("search(" in w for w in words))
    return wide and any(WIDE.search(w) for w in words) and not any(NARROW.search(w) for w in words)


def is_sweep(calls):
    """リポジトリの一覧を回して、それぞれの PR か Issue を並べるコマンドか。"""
    kinds = {(c["group"], c["sub"]) for c in calls}
    return ("repo", "list") in kinds and bool(kinds & {("pr", "list"), ("issue", "list")})


def check_wide(calls, scope, session_id):
    if not (is_sweep(calls) or any(is_wide(c) for c in calls)) or not (scope["calls"] or ss.owned(scope)):
        return None
    state = ss.load_json(session_id, "asks", new_asks())
    if state["searched"] == scope["turn"]:
        return None
    state["searched"] = scope["turn"]
    ss.save_json(session_id, "asks", state)
    return WIDE_SEARCH.format(listing=ss.listing(session_id, scope, mentioned=False))


def new_asks():
    # searched は最後に一覧を渡したときの発言の番号、asked は「動詞 対象」ごとの、聞いたときの発言の番号の並び
    return {"searched": -1, "asked": {}}


def check_asks(tool, given, scope, session_id, cwd):
    asks = ss.questions(tool, given)
    found = [p for question, labels in asks for p in ss.question_proposals(question, labels)]
    for verb, refs in ss.outside_proposals(scope, found, cwd)[:1]:
        return OUTSIDE_ASK.format(refs="、".join(refs), verb=verb)
    if tool == "AskUserQuestion":
        return None
    state = ss.load_json(session_id, "asks", new_asks())
    # 「進める」「直す」は、同じ Issue の別の話でも使うので、繰り返しには数えない。
    found = [(verb, ss.complete(scope, refs, cwd)) for verb, refs in found if verb != "作業"]
    turn = scope["turn"]
    for verb, refs in found:
        keys = [f"{verb} {r}" for r in refs]
        if scope["resume"] or any(ss.known(r, scope["latest"]) for r in refs):
            continue
        declined = all(key in scope["declined"] for key in keys)
        earlier = [{t for t in state["asked"].get(key, []) if t < turn} for key in keys]
        repeated = all(len(turns) >= 2 for turns in earlier)
        if declined or (repeated and not any(ss.requested(scope, r, verb) for r in refs)):
            return REPEATED.format(refs="、".join(refs), verb=verb)
    for verb, refs in found:
        for r in refs:
            # ユーザーが対象を挙げたら、数え直す。
            before = [] if ss.known(r, scope["latest"]) else state["asked"].get(f"{verb} {r}", [])
            state["asked"][f"{verb} {r}"] = sorted({*before, turn})
    ss.save_json(session_id, "asks", state)
    return None


def decide(payload, scope):
    """止める理由。止めないなら None。"""
    tool, given, cwd = payload.get("tool_name"), payload.get("tool_input") or {}, payload.get("cwd") or "."
    if tool != "Bash":
        return check_asks(tool, given, scope, payload["session_id"], cwd) if scope["calls"] else None
    calls = ss.gh_calls(str(given.get("command") or ""), cwd)
    reason = check_writes(calls, scope) if scope["calls"] else None
    return reason or check_wide(calls, scope, payload["session_id"])


def check(payload):
    if payload.get("tool_name") == "Bash" and not GUARDED.search(str((payload.get("tool_input") or {}).get("command"))):
        return None
    transcript = ss.main_transcript(payload.get("transcript_path"))
    if not os.path.isfile(transcript):
        return None
    reason = decide(payload, ss.read_scope(payload["session_id"], transcript))
    if reason and not reason.startswith(WIDE_SEARCH[:30]):
        # 会話記録は遅れて書かれる。直前のコマンドで作ったものや、今届いた発言が載るのを待って、もう一度見る。
        time.sleep(0.3)
        reason = decide(payload, ss.read_scope(payload["session_id"], transcript))
    return reason


def main():
    try:
        payload = json.load(sys.stdin)
        reason = check(payload) if payload.get("session_id") else None
    except Exception as e:  # noqa: BLE001
        # exit 1 はツールを止めず、ユーザーにだけ知らせる。
        print(f"orchestrate-scope-guard が失敗した（{type(e).__name__}: {str(e)[:200]}）", file=sys.stderr)
        sys.exit(1)
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
