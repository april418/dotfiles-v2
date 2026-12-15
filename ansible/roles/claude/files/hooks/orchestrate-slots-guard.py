"""始めた作業の残りを点検させ、担当の外の作業と、返事の無い勧めの繰り返しを取り下げさせる。

差し込む文は additionalContext で渡す。担当（自分で作った PR と Issue、着手の目印を付けた Issue、ユーザーが名指しした
もの）は session_scope.py が会話記録から拾う。見るものは 5 つある。

- 空いた枠（Stop）: /orchestrate を呼んだセッションで、走っている subagent が MIN_RUNNING 本を下回り、担当の Issue に、
  返事や依存を待たずに動かせるものが走っている数より多く残っていれば、それを名指しして「空きを埋める」を確かめさせる。
  枠が空いているだけでは差し込まない。何を出すかを書かずに埋めるよう促すと、頼まれていない作業を探し始める。
  同じ状態では 1 回しか差し込まない。状態が変わったとみなすのは、走っている subagent の顔ぶれが変わったときと、
  出せる作業が増えうることが起きたとき（マージかクローズを流した、AskUserQuestion で聞いた、着手の目印を付けた、
  ユーザーが着手や続行を促した、/orchestrate が呼び直された）である
- 担当の外の勧め（Stop）: 最終応答が、担当の外の PR や Issue の着手・マージ・クローズを勧めていれば、取り下げさせる
- 繰り返し（Stop）: 最終応答が、断られた勧めか、MAX_PROPOSED 回書いても返事の無い勧めを、また並べていれば外させる
- 開いたままの自分の PR（Stop）: まだ 1 度も挙げていない PR を並べる。最終応答が自分の PR より先に新しい着手を
  勧めていれば、並べて書き直させる。繰り返しに当たるものは並べない
- 残りを尋ねる発言（UserPromptSubmit と PostToolBatch）: 自分の PR、着手した Issue、台帳の場所を渡し、広い検索より先に
  読ませる。作業の途中に届いた発言は会話記録の queued_command の行でしか分からないので、ツールのバッチの後にも見る。
  行が書かれるのがバッチの後になることがあり、そのときは次のバッチか Stop で渡す

/orchestrate を呼んだかは会話記録で決める。台帳は同じ cwd のほかのセッションにも見えるので根拠にしない。
skill の frontmatter の hooks に登録すると、/resume で外れる。
"""

import json
import os
import re
import sys

sys.dont_write_bytecode = True

import session_scope as ss

# orchestrate の「並列の条件」の、同時に走らせる本数の下限。
MIN_RUNNING = 3
# 返事の無い同じ勧めを、最終応答に書いてよい回数。
MAX_PROPOSED = 2
EVENTS = {"Stop", "PostToolBatch", "UserPromptSubmit"}
# background_tasks に載っていても、もう走っていないとみなす status。
ENDED = {"completed", "failed", "killed", "stopped", "cancelled", "canceled"}
# 最終応答で新しい作業を勧めるか聞くときの言い方。「着手しました」「着手の目印」のような報告は、同じ文が問いか
# 勧めのときだけ数える。
NEW_START = re.compile(
    r"着手[^。\n]*?(?:[？?]|ですか|ますか|ましょう|いいか|するか|作るか|進めるか|なら|おすすめ)|次の候補(?!は(?:無|な|あり?ま))"
)
# 並べる数。多いと、残りを名指しする一覧が差し込む文を埋める。
MAX_LISTED = 10

CHECK = (
    "/orchestrate を呼んだセッションで、走っている subagent は {running} 本（下限は {minimum} 本）。このセッションの担当に、"
    "返事を待たずに動かせるものが {count} 件ある: {items}。orchestrate skill の progress.md の「空きを埋める」のとおり、"
    "この中から出せるものを今出す。着手の確認を得ていないものは出さずに聞き、もう聞いてあれば答えを待つ。中身が会話に無ければ Read で読み直す。依存、ファイルの重なり、確認待ちで出せなければ、"
    "理由を 1 行で書いて終える。ここに無い作業（バックログ、依存の先、ほかのセッションや人の PR と Issue）は、探さず、"
    "調べず、勧めない。この点検は承認ではない。"
    "ユーザーが orchestrate をやめるか止めるよう言っていれば、点検せずに終える。"
)
OUTSIDE = (
    "最終応答が、このセッションの担当にも、ユーザーの発言にも無い {refs} を勧めているか、その承認を求めている。"
    "頼まれていない作業なので、勧めを取り下げたことを 1 行で伝え、以後は調べも勧めもしない。自分の作業がその先を待つなら、"
    "待っていることだけを書く。"
)
REPEATED = (
    "最終応答が、断られたか、何度か書いても返事の無い勧めをまた並べている: {refs}。これを外して書き直し、次の応答からも"
    "並べない。ユーザーが対象を挙げるか、残りや状況を聞くか、再開を促したときにだけ、もう一度挙げる。"
)
OPEN_PRS = (
    "このセッションで作った PR のうち、開いたままのものが {count} 本ある: {prs}。始めた作業を終わらせるのが先なので、"
    "最終応答では、この PR ごとの今の状態と次の一手（マージの承認の問い、直し、待つ理由と期限のどれか）を、新しい着手の"
    "提案や問いより前に書く。前の応答で聞いて答えの無い PR と、ユーザーが待つか断ると決めた PR は、聞き直さずに、"
    "名前と「未回答」「保留」「断られた」のどれかだけを 1 行で書く。期限を書かずに待つよう勧めていた PR だけは、待つと"
    "何が変わるかを確かめ、今マージするかを聞き直す。この一覧そのものは、マージの承認でも却下でもない。"
)
REPLY = (
    "最終応答には、このターンで聞かれたことへの答えと結果、このターンで新しく出た問いを残す。前の応答で聞いた問いと"
    "返事待ちの一覧は、ここで書くよう求めたもののほかは、ユーザーが残りや状況を聞いていない限り、写さない。"
)
ASKED = (
    "ユーザーの発言が、始めた作業の残りや状況を尋ねるものなら、このセッションの担当の話として受け取り、リポジトリや org を"
    "広く検索する前に、自分の記録で答える。下の PR と Issue の一覧と、{ledgers}の確認待ち・未回答・残りと、そこにある "
    "Issue の状況のコメントを読み、分かった残りを先に伝える。記録に無いものを探すのはその後にする。尋ねるものでなければ、"
    "発言のとおりに進める。"
)
NO_PRS = "このセッションで作った PR に、開いたままのものは無い。"
CLAIMED = "着手の目印を付けたまま開いている Issue: {items}。"


def new_state():
    # checked は最後に点検させた状態、raised は差し込む文か最終応答で 1 度は挙げた PR、answered は応じ終えた途中の
    # 発言の位置、turn は最後に見た発言の番号、proposed は「動詞 対象」ごとの、ユーザーが挙げてから最終応答に書いた回数
    return {"checked": None, "raised": [], "answered": None, "proposed": {}, "turn": None}


def pr_url(ref):
    return ss.ref_url(ref).replace("/issues/", "/pull/")


def unfinished(prs, seen):
    """最後に見たときに終わっていなかった PR。"""
    return [ref for ref in prs if seen.get(ref) not in ("MERGED", "CLOSED")]


def open_prs(session_id, scope, hidden=(), claimed=()):
    """開いたままの自分の PR のうち新しい MAX_LISTED 本と注記の組、全部の本数、一緒に聞いた claimed の今の状態。

    状態を読めなかった PR は、前に閉じていたと分かったもののほかは、落とさずに注記を付ける。
    """
    before = ss.last_seen(session_id)
    infos = ss.refresh(session_id, [*scope["prs"], *claimed], comments=claimed)
    notes = {}
    for ref in scope["prs"]:
        state = infos[ref]["state"] if ref in infos else ""
        if ref in hidden or state in ("MERGED", "CLOSED", "MISSING") or (not state and before.get(ref) == "CLOSED"):
            continue
        notes[ref] = {"DRAFT": "（下書き）", "OPEN": ""}.get(state, "（状態を確かめられなかった）")
    return dict(list(notes.items())[-MAX_LISTED:]), len(notes), infos


def describe(prs, count):
    if not prs:
        return ""
    listed = "、".join(pr_url(ref) + note for ref, note in prs.items())
    more = f"、ほか {count - len(prs)} 本" if count > len(prs) else ""
    unread = any("確かめ" in note for note in prs.values())
    return OPEN_PRS.format(count=count, prs=listed + more) + (
        "状態を確かめられなかった PR は、`gh pr view` で見てから書く。" if unread else ""
    )


def unnamed(text, prs):
    """text が名指ししていない PR。「repo#番号」「#番号」「PR 番号」、URL のどれでも名指しとみなす。"""
    missing = []
    for ref in prs:
        path, number = ref.rsplit("#", 1)
        repo = re.escape(path.split("/")[1])
        # \w は日本語の文字にも当たるので、「残りの#2」を落とさないよう英数字だけを並べる。
        name = rf"(?<![A-Za-z0-9_.-])(?:{repo}#|(?:PR ?)?#|PR ?){number}(?!\d)|/{repo}/pull/{number}(?!\d)"
        if not re.search(name, text):
            missing.append(ref)
    return missing


def ledgers(payload):
    """判断ログと台帳のファイルのうち、あるもの。cwd は途中で変わりうるので、会話記録のディレクトリの名前でも探す。"""
    cwd = payload.get("cwd") or ""
    keys = [re.sub(r"[^A-Za-z0-9]", "-", cwd), os.path.basename(os.path.dirname(payload.get("transcript_path") or ""))]
    paths = [os.path.expanduser(f"~/.claude/session-state/{key}.md") for key in dict.fromkeys(keys) if key]
    return [path for path in [*paths, os.path.join(cwd, ".orchestrate-ledger.md")] if os.path.isfile(path)]


def answer_leftovers(payload, scope):
    """残りを尋ねる発言に応じて差し込む文の並びと、開いたままの PR。"""
    session_id = payload["session_id"]
    paths = "、".join(ledgers(payload))
    where = f"判断ログと台帳（{paths}）のうちこのセッション（{session_id}）の節" if paths else "会話の中の記録"
    held = [ref for ref, on in scope["claimed"].items() if on]
    prs, count, infos = open_prs(session_id, scope, claimed=held)
    items = []
    for ref in held:
        if ref not in infos or infos[ref]["state"] == "OPEN":
            note = ss.progress_note(session_id, infos[ref]) if ref in infos else "状態を確かめられなかった"
            items.append(f"{ref}（{note}）" if note else ref)
    parts = [ASKED.format(ledgers=where), describe(prs, count) or NO_PRS]
    return parts + ([CLAIMED.format(items="、".join(items[-MAX_LISTED:]))] if items else []), prs


def running_subagents(tasks):
    """走っている subagent の id。"""
    return sorted(
        str(t.get("id")) for t in tasks if t.get("type") == "subagent" and str(t.get("status")).lower() not in ENDED
    )


def idle_slots(payload, state, scope):
    """前の点検から状態が変わって枠が空いているときの走っている subagent（ほかは None）と、ユーザーへの知らせの組。"""
    tasks = payload.get("background_tasks")
    if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
        notice = None
        if state["checked"] != "unknown":
            notice = "orchestrate-slots-guard が background_tasks を読めず、並列の枠を点検していない"
        state["checked"] = "unknown"
        return None, notice
    running = running_subagents(tasks)
    now = [running, scope["progress"], scope["calls"]]
    # 点検で続けたターンを、もう一度は続けさせない。枠が埋まっているときも含めて今の状態を記録し、
    # ここから subagent が終わって前と同じ顔ぶれに戻っても、変わったとみなせるようにする。
    idle = now != state["checked"] and not payload.get("stop_hook_active") and len(running) < MIN_RUNNING
    state["checked"] = now
    return (running if idle else None), None


def stale_proposals(found, state, scope, cwd, heard):
    """前に断られたか、MAX_PROPOSED 回書いて返事の無い勧めの対象。書いた回数も進める。"""
    stale = []
    keys = dict.fromkeys(f"{verb} {ref}" for verb, refs in found for ref in ss.complete(scope, refs, cwd))
    # 同じ対象を「repo#番号」と URL の両方で書いた行は、1 つに数える。
    keys = [
        k for k in keys if "/" in k or not any(o != k and o.split()[0] == k.split()[0] and _same(o, k) for o in keys)
    ]
    for key in keys:
        ref = key.split(" ", 1)[1]
        named = heard and (ss.known(ref, scope["latest"]) or scope["resume"])
        times = state["proposed"].get(key, 0)
        declined = any(d.split()[0] == key.split()[0] and _same(d, key) for d in scope["declined"])
        if not named and (declined or times >= MAX_PROPOSED):
            stale.append(ref)
        state["proposed"][key] = times + 1
    return list(dict.fromkeys(stale))


def _same(a, b):
    return ss.same(a.split(" ", 1)[1], b.split(" ", 1)[1])


def check_stop(payload, state, scope):
    """ターンの終わりに差し込む文と、ユーザーへの知らせの組。"""
    session_id, calls, cwd = payload["session_id"], scope["calls"], payload.get("cwd") or "."
    idle, notice = idle_slots(payload, state, scope) if calls else (None, None)
    reply = payload.get("last_assistant_message") or ""
    found = ss.reply_proposals(reply) if calls else []
    # ユーザーが対象を挙げるか、残りを聞くか、再開を促したら、次の 1 回だけ聞き直してよい。その後は、subagent の報告で
    # 始まるターンの分も数える。
    heard = scope["turn"] != state["turn"]
    state["turn"] = scope["turn"]
    if heard:
        kept = {} if scope["resume"] else state["proposed"]
        state["proposed"] = {k: n for k, n in kept.items() if not ss.known(k.split(" ", 1)[1], scope["latest"])}
    stale = stale_proposals(found, state, scope, cwd, heard)
    if payload.get("stop_hook_active"):
        return None, notice
    asked = scope["asked_at"] is not None and scope["asked_at"] != state["answered"]
    state["answered"] = scope["asked_at"]
    foreign = list(dict.fromkeys(r for _, refs in ss.outside_proposals(scope, found, cwd) for r in refs))
    # 着手の確認を聞いて答えを待っているものは、まだ出せない。
    waiting = [k.split(" ", 1)[1] for k in state["proposed"] if k.startswith(("着手 ", "作業 ", "返事 "))]
    waiting += ss.complete(scope, [r for verb, refs in scope["offered"] if verb in ("着手", "作業") for r in refs], cwd)
    candidates = ss.movable_candidates(scope, waiting) if idle is not None and not scope["paused"] else []
    start = NEW_START.search(reply) if calls else None
    pending = unfinished(scope["prs"], ss.last_seen(session_id)) if calls else []
    fresh = [ref for ref in pending if ref not in state["raised"]]
    parts = [OUTSIDE.format(refs="、".join(foreign))] if foreign else []
    repeated = [r for r in stale if not ss.known(r, foreign)]
    parts += [REPEATED.format(refs="、".join(repeated))] if repeated else []
    if asked:
        more, prs = answer_leftovers(payload, scope)
        if unnamed(reply, prs):
            parts += more
            start = None
    if candidates or start or fresh:
        # 何度も挙げて返事の無い PR は、新しい着手より先でも、もう並べさせない。
        hidden = [r for r in scope["prs"] if ss.known(r, stale)]
        prs, count, infos = open_prs(session_id, scope, hidden, candidates)
        before = unnamed(reply[: start.start()], prs) if start else []
        new = [ref for ref in unnamed(reply, prs) if ref not in state["raised"]]
        if (before or new) and ASKED[:10] not in "".join(parts):
            parts.append(describe(prs, count))
        items = ss.movable(session_id, scope, infos, candidates) if candidates else {}
        # 走っている subagent は、それぞれ担当の 1 件を進めているとみなす。
        if len(items) > len(idle or []):
            listed = "、".join(f"{ref}（{note}）" for ref, note in list(items.items())[:MAX_LISTED])
            parts.append(CHECK.format(running=len(idle), minimum=MIN_RUNNING, count=len(items), items=listed))
    # 一覧に入りきらない PR も入れる。残すと、ターンの終わりごとに GitHub に聞く。
    state["raised"] = unfinished(scope["prs"], ss.last_seen(session_id)) if calls else []
    return "\n".join([*parts, REPLY]) if parts else None, notice


def check(payload):
    """差し込む文と、ユーザーへの知らせの組。"""
    event, session_id = payload["hook_event_name"], payload["session_id"]
    try:
        scope = ss.read_scope(session_id, payload.get("transcript_path") or "")
    except FileNotFoundError:
        return None, None
    state = ss.load_json(session_id, "slots", new_state())
    context = notice = None
    if event == "Stop":
        context, notice = check_stop(payload, state, scope)
    else:
        asked = scope["asked_at"] is not None and scope["asked_at"] != state["answered"]
        state["answered"] = scope["asked_at"]
        if event == "UserPromptSubmit":
            asked = ss.asks_leftovers(payload.get("prompt") or "")
        # このセッションの作業の記録が無ければ、渡すものが無い。
        if asked and (scope["calls"] or scope["prs"]):
            context = "\n".join(answer_leftovers(payload, scope)[0])
    ss.save_json(session_id, "slots", state)
    return context, notice


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    # 並列の枠とユーザーへの応答を持つのはメインだけなので、subagent では見ない。
    event = payload.get("hook_event_name")
    if payload.get("agent_id") or event not in EVENTS or not payload.get("session_id"):
        return
    output = {}
    try:
        context, notice = check(payload)
    except Exception as e:  # noqa: BLE001
        # 黙ると壊れたことに気づけない。ターンは止めない。バッチごとに同じ知らせが出ないよう、PostToolBatch では黙り、
        # Stop で知らせる。
        failed = f"orchestrate-slots-guard が失敗した（{type(e).__name__}: {str(e)[:200]}）"
        context, notice = None, None if event == "PostToolBatch" else failed
    if context:
        output["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": context}
    if notice:
        output["systemMessage"] = notice
    if output:
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
