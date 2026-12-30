"""何も調べていないのに「確かめました」と書き出した応答本文を見つけ、訂正させる一文を additionalContext で差し込む。

当たるのは、確かめたと述べる書き出し（head_claim）が、ユーザーの発言より後に調べた結果が 1 つも無いうちに
出たときである。結果が 1 つでもあれば見ない。その結果が述べたことの裏付けになるかは、このスクリプトには分からない。

登録するイベントは 2 つある。どちらも文が画面に出た後に走るので、出るのを止めるのではなく訂正させる。

- PostToolBatch: ツールの前に書いた一文を見て、次の本文で訂正させる
- Stop: 最終応答（last_assistant_message）を見て、書き直させる。会話記録の書き出しが遅れて最後のバッチに
  間に合わなかった一文も、ここで見る
"""

import hashlib
import json
import os
import re
import stat
import sys
import tempfile

# バッチごとに走るので、会話記録は末尾だけを読む。発言がこれより前なら、間に結果があるとみなして見ない。
TAIL_BYTES = 2 * 1024 * 1024
# 訂正させた文の記録を残す数。
SEEN_LIMIT = 100
# Linux の /tmp はほかのユーザーと共有なので、uid を名前に入れ、自分だけが読み書きできるようにする。
STATE_DIR = os.path.join(tempfile.gettempdir(), f"claude-claim-evidence-guard-{os.getuid()}")

# 結果が返っても、何かを調べたことにはならないツール。デスクトップアプリでは update_plan と wrap_up がほぼ毎ターン走る。
NOT_EVIDENCE_TOOLS = {
    "AskUserQuestion",
    "SendMessage",
    "TaskCreate",
    "TaskUpdate",
    "TodoWrite",
    "ToolSearch",
    "mcp__ccd_session__mark_chapter",
    "mcp__ccd_turn__update_plan",
    "mcp__ccd_turn__wrap_up",
}
# 発言に添えられて中身が会話に入るもの。ツールを使わなくても確かめられる。
EVIDENCE_ATTACHMENTS = {"file", "directory", "pdf_reference", "compact_file_reference"}

NOT_PROSE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]*`|「[^」]*」|『[^』]*』", re.DOTALL)
SENTENCE = re.compile(r"[^。！!？?\n]*[。！!？?\n]?")
# 言い切って区切れる形だけを拾う。「確かめた事実」「確認済みの内容」「確かめたら」は報告ではない。
CLAIM = re.compile(
    r"(?:確かめ|確認し|確認いたし|確認でき|確認が取れ|検証し|照合し|実測し|調べ)(?:て(?:み|き|おき))?"
    r"(?:(?:ました|たのだ|たんです)(?:けれど|けど|ところ|ので|から|が|よ|ね)*(?=[、。！!♪*\s…ー—（(:：]|$)"
    # 「午前に調べた 〇〇」のように名詞に掛かる形と分けるため、「た」で終わる形は後ろの空白では拾わない。
    r"|た(?:けれど|けど|ところ)?(?=[、。！!…]|$))"
    r"|確認(?:済み|完了)(?:です|なのだ)(?:よ|ね)*(?=[、。！!♪*\s…ー—（(:：]|$)"
)
# 自分が調べたという報告ではない文。ユーザーの返事を受け取った文と、ほかの人が確かめた文は、直前の語で見分ける。
RECEIVED = re.compile(r"(?:回答|返事|返信|指示|承認|発言|連絡)[はをも、\s]*$|(?:マスター|ユーザー|さん)が[^、。]*$")
# 「確かめました、と書いたのは誤りでした」のように、前の文を引いて訂正する文。
RETRACTION = re.compile(r"[、\s]*と(?:書|伝え|報告し|言い?(?:った|いました))")
# 「はい！」「了解です、マスター。」のような前置きの後の文も書き出しとして見る長さ。
LEAD_CHARS = 20

# 前のターンで確かめていたときに、確かめていなかったと書かせると逆向きの誤りになるので、その場合分けを先に置く。
CORRECTION = (
    "前のターンで確かめたことを指していたなら、いつ何を見て確かめたかを先頭に書く。そうでなければ、{claims}と書いた時点では"
    "まだ確かめていなかったと、先頭の 1 文で訂正する。"
)
MID = (
    "直近の応答本文の{claims}は、ユーザーの発言の後に調べた結果がまだ 1 つも無いうちに、確かめたと述べている。"
    "ユーザーには虚偽の報告として届く。次の応答本文で直す。"
    + CORRECTION
    + "その後に書く結果は、何を見て分かったかを添える。"
)
FINAL = (
    "このターンの応答本文の{claims}は、ユーザーの発言の後に調べた結果がまだ 1 つも無いうちに、確かめたと述べている。"
    "ユーザーには虚偽の報告として届き、画面に残る。最終応答を書き直す。"
    + CORRECTION
    + "まだ確かめていないことは、ツールで"
    "確かめられるなら確かめてから結果を書き、確かめられないなら未確認と書く。"
)


def head_claim(text):
    """確かめたと述べる書き出しの文。無ければ None。"""
    text = NOT_PROSE.sub("X", text).strip()
    lead = 0
    for sentence in SENTENCE.findall(text):
        hit = CLAIM.search(sentence)
        if hit and not RECEIVED.search(sentence[: hit.start()]) and not RETRACTION.match(sentence[hit.end() :]):
            return sentence.strip()
        lead += len(sentence)
        if lead > LEAD_CHARS:
            break
    return None


def tail_entries(path):
    """会話記録の末尾の行を、新しい順に返す。"""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().split(b"\n")
    if size > TAIL_BYTES:
        # 途中から読んだので、最初の行は欠けている。
        lines = lines[1:]
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain"):
            yield entry


def blocks_of(entry):
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content or [] if isinstance(b, dict)]


def kind_of(entry):
    """user の行の種類。"prompt"（人の発言）、"evidence"（ツール以外から中身が届いた行）、"results"、"other" のどれか。"""
    blocks = blocks_of(entry)
    if any(b.get("type") == "tool_result" for b in blocks):
        return "results"
    origin = (entry.get("origin") or {}).get("kind")
    # 圧縮の要約には、それより前に確かめたことが入っている。
    if entry.get("isCompactSummary") or origin not in (None, "human"):
        return "evidence"
    if entry.get("isMeta"):
        return "other"
    body = "\n".join(b.get("text") or "" for b in blocks).lstrip()
    if body.startswith("[Request interrupted"):
        return "other"
    if body.startswith("<task-notification"):
        return "evidence"
    return "prompt"


def has_evidence(blocks):
    """発言そのものに、調べた結果になる中身（画像・貼り付け・ユーザーが流したコマンドの出力）があるか。"""
    return any(
        b.get("type") in ("image", "document") or re.search(r"<(?:bash-|pasted)", b.get("text") or "") for b in blocks
    )


def attached_evidence(item):
    """attachment の行が、調べた結果になるものを会話に入れたか。途中で届いた人の発言は、中身があるときだけ数える。"""
    if item.get("type") != "queued_command":
        return item.get("type") in EVIDENCE_ATTACHMENTS
    prompt = item.get("prompt")
    blocks = [{"text": prompt}] if isinstance(prompt, str) else [b for b in prompt or [] if isinstance(b, dict)]
    return (item.get("origin") or {}).get("kind") not in (None, "human") or has_evidence(blocks)


def only_started(block):
    """裏で走り始めた subagent の、報告を含まない結果か。"""
    return "Async agent launched" in json.dumps(block.get("content"), ensure_ascii=False)[:200]


def current_turn(path):
    """直近の人の発言から後の、(発言の uuid, 最初の結果より前の text の並び, 結果があったか)。発言が無ければ None。"""
    entries = []
    for entry in tail_entries(path):
        entries.append(entry)
        if entry.get("type") == "user":
            kind = kind_of(entry)
            if kind == "evidence":
                return None
            if kind == "prompt":
                break
    else:
        return None
    entries.reverse()
    prompt = entries[0]
    if has_evidence(blocks_of(prompt)):
        return prompt.get("uuid"), [], True
    tools = {}
    texts = []
    for entry in entries[1:]:
        kind = entry.get("type")
        if kind == "attachment":
            if attached_evidence(entry.get("attachment") or {}):
                return prompt.get("uuid"), texts, True
        elif kind == "user":
            for b in blocks_of(entry):
                if b.get("type") != "tool_result" or tools.get(b.get("tool_use_id")) in NOT_EVIDENCE_TOOLS:
                    continue
                if not only_started(b):
                    return prompt.get("uuid"), texts, True
        elif kind == "assistant":
            # API のエラーなどを Claude Code が代わりに書いた行は、モデルの応答ではない。
            if (entry.get("message") or {}).get("model") == "<synthetic>":
                continue
            for b in blocks_of(entry):
                if b.get("type") == "tool_use":
                    tools[b.get("id")] = b.get("name")
                elif b.get("type") == "text":
                    texts.append(b.get("text") or "")
                elif str(b.get("type")).endswith("_tool_result"):
                    # サーバー側で走るツールの結果は、assistant の行に入る。
                    return prompt.get("uuid"), texts, True
    return prompt.get("uuid"), texts, False


def first_time(session_id, key):
    """この session_id と key の組で初めて呼ばれたら True。"""
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    st = os.lstat(STATE_DIR)
    # 同じ名前をほかのユーザーが先に作っていたら、その中には書かない。
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError(f"{STATE_DIR} が自分のディレクトリではない")
    path = os.path.join(STATE_DIR, re.sub(r"[^A-Za-z0-9-]", "_", session_id) + ".json")
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    try:
        with open(path, encoding="utf-8") as f:
            seen = json.load(f)
    except (FileNotFoundError, ValueError):
        seen = []
    if not isinstance(seen, list):
        seen = []
    if digest in seen:
        return False
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".seen-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump([*seen, digest][-SEEN_LIMIT:], f)
    os.replace(tmp, path)
    return True


def snippet(claim, limit=60):
    return claim if len(claim) <= limit else claim[:limit] + "…"


def check(payload):
    """差し込む文。当たらなければ None。"""
    final = payload["hook_event_name"] == "Stop"
    # 書き直させた後の最終応答で、もう一度続けさせない。
    if final and payload.get("stop_hook_active"):
        return None
    turn = current_turn(payload["transcript_path"])
    if not turn:
        return None
    prompt, texts, evidence = turn
    if final and not evidence:
        texts = [*texts, payload.get("last_assistant_message") or ""]
    claims = [c for c in map(head_claim, texts) if c and first_time(payload["session_id"], f"{prompt}:{c}")]
    if not claims:
        return None
    return (FINAL if final else MID).format(claims="".join(f"「{snippet(c)}」" for c in claims))


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    # subagent の text はユーザーに見えない。
    if payload.get("agent_id") or payload.get("hook_event_name") not in ("PostToolBatch", "Stop"):
        return
    if not payload.get("session_id") or not os.path.isfile(payload.get("transcript_path") or ""):
        return
    try:
        context = check(payload)
        output = context and {
            "hookSpecificOutput": {"hookEventName": payload["hook_event_name"], "additionalContext": context}
        }
    except Exception as e:  # noqa: BLE001
        # 黙ると壊れたことに気づけないので、セッションに 1 回だけ知らせる。
        try:
            if not first_time(payload["session_id"], "error"):
                return
        except Exception:  # noqa: BLE001
            # 記録を書けないと、知らせるのもバッチごとになるので黙る。
            return
        output = {"systemMessage": f"claim-evidence-guard が失敗した（{type(e).__name__}: {str(e)[:200]}）"}
    if output:
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
