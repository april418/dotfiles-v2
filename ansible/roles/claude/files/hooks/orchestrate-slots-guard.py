"""始めた作業の残りを点検させ、担当の外の作業と、返事の無い勧めの繰り返しを取り下げさせる。

差し込む文は additionalContext で渡す。担当（自分で作った PR と Issue、着手の目印を付けた Issue、ユーザーが名指しした
もの）は session_scope.py が会話記録から拾う。見るものは 6 つある。

- 空いた枠（Stop）: /orchestrate を呼んだセッションで、走っている subagent が MIN_RUNNING 本を下回り、担当の Issue に、
  返事や依存を待たずに動かせるものが走っている数より多く残っていれば、それを名指しして「空きを埋める」を確かめさせる。
  枠が空いているだけでは差し込まない。何を出すかを書かずに埋めるよう促すと、頼まれていない作業を探し始める。
  同じ状態では 1 回しか差し込まない。状態が変わったとみなすのは、走っている subagent の顔ぶれが変わったときと、
  出せる作業が増えうることが起きたとき（マージかクローズを流した、AskUserQuestion で聞いた、着手の目印を付けた、
  ユーザーが着手や続行を促した、/orchestrate が呼び直された）である
- 問いの無い返事待ち（Stop）: 最終応答が、ユーザーの返事を待っていると書くだけで、答える問いを出していなければ、次の問いを
  書かせる。ユーザーの発言 1 つにつき、subagent が走っているあいだに 1 回、走り終えてから 1 回までにする。ユーザーの
  質問に答えたターンでは書かせない
- 担当の外の勧め（Stop）: 最終応答が、担当の外の PR や Issue の着手・マージ・クローズを勧めていれば、取り下げさせる
- 繰り返し（Stop）: 最終応答が、断られた勧めか、返事の無い勧めをまた並べていれば外させる。始めた作業と頼まれた作業の問いは、
  同じ発言のあいだに書いた分だけを数える
- 開いたままの自分の PR（Stop）: まだ 1 度も挙げていない PR を並べる。最終応答が自分の PR より先に新しい着手を
  勧めていれば、並べて書き直させる。繰り返しに当たるものは並べない
- 残りを尋ねる発言（UserPromptSubmit と PostToolBatch）: 自分の PR、着手した Issue、台帳の場所を渡し、広い検索より先に
  読ませる。作業の途中に届いた発言は会話記録の queued_command の行でしか分からないので、ツールのバッチの後にも見る。
  行が書かれるのがバッチの後になることがあり、そのときは次のバッチか Stop で渡す

/orchestrate を呼んだかは会話記録で決める。台帳は同じ cwd のほかのセッションにも見えるので根拠にしない。
skill の frontmatter の hooks に登録すると、/resume で外れる。
"""

import functools
import json
import os
import re
import sys

sys.dont_write_bytecode = True

import session_scope as ss

# orchestrate の「並列の条件」の、同時に走らせる本数の下限。
MIN_RUNNING = 3
# 返事の無い同じ勧めを、最終応答に書いてよい回数。数える範囲は written_enough が決める。
MAX_PROPOSED = 2
EVENTS = {"Stop", "PostToolBatch", "UserPromptSubmit"}
# background_tasks に載っていても、もう走っていないとみなす status。
ENDED = {"completed", "failed", "killed", "stopped", "cancelled", "canceled"}
# 最終応答で新しい作業を勧めるか聞くときの言い方。「着手しました」「着手の目印」のような報告は、同じ文が問いか
# 勧めのときだけ数える。
NEW_START = re.compile(
    r"着手[^。\n]*?(?:[？?]|ですか|ますか|ましょう|いいか|するか|作るか|進めるか|なら|おすすめ)|次の候補(?!は(?:無|な|あり?ま))"
)
# 最終応答がユーザーの返事を待っていると書くときの言い方。「確認役の結果待ち」や CI の待ちは数えない。
WAITS = re.compile(
    r"(?:答え|返事|返答|回答|承認|判断)(?:待ち|を待[ちっつ]|をもら(?:うまで|ってから|えれば|えたら)|が要[りる]|が[出来]るまで"
    r"|[はをもが]?(?:まだ)?もらって(?:い)?(?:ない|ません))|未回答|(?<!役の)(?<!担当の)確認待ち(?!の一覧)"
)
# 返事待ちが残っていないと書くときの言い方。
NO_WAITS = re.compile(
    r"(?:待ち|未回答)(?:の\S{1,4}?)?(?:は|も)?\s*(?:もう|特に|今は)?\s*(?:無[いし]|な(?:い|し|かった)|あり?ませ|0 ?件)"
)
# 最終応答がユーザーに答えを求めているときの言い方。「！？」は驚きに使う。
ASKS = re.compile(
    r"(?<![！!])[？?]|(?:です|ます|ましょう)か(?=[。（\s]|$)|(?:教え|返し|選ん|答え|決め|書い)[てで]くださ"
)
# 並べる数。多いと、残りを名指しする一覧が差し込む文を埋める。
MAX_LISTED = 10

CHECK = (
    "/orchestrate を呼んだセッションで、走っている subagent は {running} 本（下限は {minimum} 本）。このセッションの担当に、"
    "返事を待たずに動かせるものが {count} 件ある: {items}。orchestrate skill の progress.md の「空きを埋める」のとおり、"
    "この中から出せるものを今出す。着手の確認を得ていないものは{unconfirmed}。中身が会話に無ければ Read で読み直す。依存かファイルの重なりで"
    "出せないものは、理由を 1 行で書く。ここに無い作業（バックログ、依存の先、ほかのセッションや人の PR と Issue）は、探さず、"
    "調べず、勧めない。この点検は承認ではない。"
    "ユーザーが orchestrate をやめるか止めるよう言っていれば、点検せずに終える。"
)
UNASKED = (
    "最終応答が、ユーザーの返事を待っていると書くだけで、答える問いを出していない。"
    "ユーザーが orchestrate をやめるか止めるよう言っていれば、問いを足さずに終える。"
)
NEXT_ASK = (
    "今出せる作業が無く、ユーザーの返事か承認を待つものが残っているなら、待っている対象を並べるだけで終えずに、progress.md の"
    "「出せる作業が無いとき」のとおり、次に答えてもらう問いを、対象・今の状態・選択肢ごとの結果・推奨と一緒に出す。"
    "前の応答で聞いて答えの無い問いも、ここでは聞き直してよい。断られたものと、ユーザーが保留にしたものは聞かない。"
    "ユーザーとほかの件を話している途中なら、問いは足さずに、返事待ちのことも書かない。"
)
OUTSIDE = (
    "最終応答が、このセッションの担当にも、ユーザーの発言にも無い {refs} を勧めているか、その承認を求めている。"
    "頼まれていない作業なので、勧めを取り下げたことを 1 行で伝え、以後は調べも勧めもしない。自分の作業がその先を待つなら、"
    "待っていることだけを書く。"
)
REPEATED = (
    "最終応答が、断られたか、繰り返し書いても返事の無い勧めをまた並べている: {refs}。これを外して書き直す。断られたものと、"
    "頼まれていないものは、ユーザーが対象を挙げるか、残りや状況を聞くか、再開を促すまで、次の応答からも並べない。"
    "外した後にほかの返事待ちが残るなら、まだ聞いていない問いに替える。"
)
OPEN_PRS = (
    "このセッションで作った PR のうち、開いたままのものが {count} 本ある: {prs}。始めた作業を終わらせるのが先なので、"
    "最終応答では、この PR ごとの今の状態と次の一手（マージの承認の問い、直し、待つ理由と期限のどれか）を、新しい着手の"
    "提案や問いより前に書く。前の応答で聞いて答えの無い PR は、ほかに出せる作業があるあいだは聞き直さずに、"
    "名前と「未回答」だけを 1 行で書く。ユーザーが待つか断ると決めた PR は、名前と「保留」「断られた」のどちらかだけを"
    "書く。期限を書かずに待つよう勧めていた PR だけは、待つと何が変わるかを確かめ、今マージするかを聞き直す。この一覧そのものは、マージの承認でも却下でもない。"
)
REPLY = (
    "この後に書く文が最終応答になる。このターンで聞かれたことへの答えと結果に加えて、このターンで書いた問いも、ここで外すよう"
    "求めたもののほかは、選択肢ごと残す。前の応答で聞いた問いと"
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
    # 発言の位置、turn は最後に見た発言の番号、proposed は「動詞 対象」ごとの、ユーザーが挙げてから最終応答で聞いた記録、
    # noted は待っていると書いただけの記録（どちらも [発言の番号, 何も走っていなかったか] の並び）、counted は前の Stop で
    # 数えたもの、nudged は問いを書かせた [発言の番号, 何も走っていなかったか] の並び
    return {
        "checked": None,
        "raised": [],
        "answered": None,
        "proposed": {},
        "noted": {},
        "turn": None,
        "counted": [],
        "nudged": [],
    }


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


def asks(text):
    """ユーザーに答えを求めている文か。URL の「?」は問いに数えない。"""
    return bool(ASKS.search(re.sub(r"https?://\S+", " ", text)))


def written_enough(times, turn, idle, requested):
    """返事の無い同じ勧めを、もう書かせないか。requested は、始めた作業か頼まれた作業かを返す関数。

    始めた作業と頼まれた作業の問いは、発言をまたいだ回数では止めない。別の話をしていて流れた問いと、答えたくない問いは、
    回数では見分けられない。止めるのは、subagent の報告のたびに同じ発言のあいだに書く分だけにする。走り終えた最後の
    応答では、それまでに書いた分を数えない。問いが無いと、離席から戻ったユーザーに見えない。
    """
    within = [t for t, alone in times if t == turn and (alone or not idle)]
    return len(within if len(times) >= MAX_PROPOSED and requested() else times) >= MAX_PROPOSED


def stale_proposals(reply, found, state, scope, cwd, now):
    """前に断られたか、繰り返し書いても返事の無い勧めの対象。書いたことも記録する。

    now は今のターンのこと。heard は新しい発言があったか、idle は何も走っていないか、nudge は問いを書かせるところか、
    rewritten は差し込んだ文に応じて書き直した応答か。書き直す前にも並んでいた勧めは、もう数えてある。
    """
    stale, counted = [], []
    keys = dict.fromkeys(f"{verb} {ref}" for verb, refs in found for ref in ss.complete(scope, refs, cwd))
    # 同じ対象を「repo#番号」と URL の両方で書いた行は、1 つに数える。
    keys = [
        k for k in keys if "/" in k or not any(o != k and o.split()[0] == k.split()[0] and _same(o, k) for o in keys)
    ]
    # 待っていると書いただけの分を聞いた分と一緒に数えると、まだ聞いていない問いまで止まる。
    kind = "proposed" if asks(reply) else "noted"
    for key in keys:
        verb, ref = key.split(" ", 1)
        named = now["heard"] and (ss.known(ref, scope["latest"]) or scope["resume"])
        times = state["proposed" if now["nudge"] else kind].get(key, [])
        declined = any(d.split()[0] == key.split()[0] and _same(d, key) for d in scope["declined"])
        requested = functools.partial(ss.requested, scope, ref, verb)
        enough = written_enough(times, scope["turn"], now["idle"], requested)
        if not named and (declined or enough):
            stale.append(ref)
        if not (now["rewritten"] and f"{kind} {key}" in state["counted"]):
            state[kind].setdefault(key, []).append([scope["turn"], now["idle"]])
        counted.append(f"{kind} {key}")
    state["counted"] = [*(state["counted"] if now["rewritten"] else []), *counted]
    return list(dict.fromkeys(stale))


def _same(a, b):
    return ss.same(a.split(" ", 1)[1], b.split(" ", 1)[1])


def unasked(payload, state, scope, reply, idle):
    """最終応答が、ユーザーの返事を待っていると書くだけで、答える問いを出していないか。"""
    if not scope["calls"] or scope["paused"] or idle is None or payload.get("stop_hook_active"):
        return False
    told = [scope["turn"], idle] in state["nudged"]
    return bool(WAITS.search(NO_WAITS.sub(" ", reply))) and not asks(reply) and not told


def check_stop(payload, state, scope):
    """ターンの終わりに差し込む文と、ユーザーへの知らせの組。"""
    session_id, calls, cwd = payload["session_id"], scope["calls"], payload.get("cwd") or "."
    slots, notice = idle_slots(payload, state, scope) if calls else (None, None)
    tasks = payload.get("background_tasks")
    idle = not running_subagents(tasks) if isinstance(tasks, list) else None
    reply = payload.get("last_assistant_message") or ""
    found = ss.reply_proposals(reply) if calls else []
    # ユーザーが対象を挙げるか、残りを聞くか、再開を促したら、次の 1 回だけ聞き直してよい。その後は、subagent の報告で
    # 始まるターンの分も数える。
    heard = scope["turn"] != state["turn"]
    state["turn"] = scope["turn"]
    if heard:
        for kind in ("proposed", "noted"):
            kept = {} if scope["resume"] else state[kind]
            state[kind] = {k: n for k, n in kept.items() if not ss.known(k.split(" ", 1)[1], scope["latest"])}
    # ユーザーの質問に答えたターンか。後から subagent の報告で始まるターンは、もう話の途中ではない。
    talking = heard and scope["question"]
    nudge = not talking and unasked(payload, state, scope, reply, idle)
    now = {"heard": heard, "idle": bool(idle), "nudge": nudge, "rewritten": bool(payload.get("stop_hook_active"))}
    stale = stale_proposals(reply, found, state, scope, cwd, now)
    if payload.get("stop_hook_active"):
        return None, notice
    asked = scope["asked_at"] is not None and scope["asked_at"] != state["answered"]
    state["answered"] = scope["asked_at"]
    foreign = list(dict.fromkeys(r for _, refs in ss.outside_proposals(scope, found, cwd) for r in refs))
    # 着手の確認を聞いて答えを待っているものは、まだ出せない。
    written = [*state["proposed"], *state["noted"]]
    waiting = [k.split(" ", 1)[1] for k in written if k.startswith(("着手 ", "作業 ", "返事 "))]
    waiting += ss.complete(scope, [r for verb, refs in scope["offered"] if verb in ("着手", "作業") for r in refs], cwd)
    candidates = ss.movable_candidates(scope, waiting) if slots is not None and not scope["paused"] else []
    start = NEW_START.search(reply) if calls else None
    pending = unfinished(scope["prs"], ss.last_seen(session_id)) if calls else []
    # 質問に答えたターンでは並べず、次のターンの終わりに回す。
    fresh = [ref for ref in pending if ref not in state["raised"] and not talking]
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
        if (before or (new and not talking)) and ASKED[:10] not in "".join(parts):
            parts.append(describe(prs, count))
        items = ss.movable(session_id, scope, infos, candidates) if candidates else {}
        # 走っている subagent は、それぞれ担当の 1 件を進めているとみなす。
        if len(items) > len(slots or []):
            listed = "、".join(f"{ref}（{note}）" for ref, note in list(items.items())[:MAX_LISTED])
            confirm = "出さない" if talking else "出さずに聞く"
            check = {"running": len(slots), "minimum": MIN_RUNNING, "count": len(items), "items": listed}
            parts.append(CHECK.format(**check, unconfirmed=confirm))
            if not talking and not asks(reply):
                parts.append(NEXT_ASK)
    if nudge and NEXT_ASK not in parts:
        parts += [UNASKED, NEXT_ASK]
    if NEXT_ASK in parts:
        state["nudged"] = [*(m for m in state["nudged"] if m[0] == scope["turn"]), [scope["turn"], idle]]
    # 一覧に入りきらない PR も入れる。残すと、ターンの終わりごとに GitHub に聞く。
    raised = unfinished(scope["prs"], ss.last_seen(session_id)) if calls else []
    state["raised"] = [ref for ref in raised if ref in state["raised"]] if talking else raised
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
