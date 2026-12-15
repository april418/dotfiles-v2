"""始めた作業の残り（自分の PR と、空いた並列の枠）を、会話記録から拾ってモデルに点検させる。

差し込む文は additionalContext で渡す。見るものは 3 つある。

- 空いた枠（Stop）: /orchestrate を呼んだセッションで、走っている subagent が MIN_RUNNING 本を下回っていれば、
  orchestrate skill の「空きを埋める」を確かめさせる。出せる作業が残っているかはこのスクリプトには分からないので、
  決めるのはモデルに任せ、同じ状態では 1 回しか差し込まない。状態が変わったとみなすのは、走っている subagent の
  顔ぶれが変わったときと、出せる作業が増えうることが起きたとき（PR のマージか Issue のクローズを流した、
  AskUserQuestion で聞いた、ユーザーが着手や続行を促した、/orchestrate が呼び直された）である。ユーザーの発言を
  すべて数えると、質問に答えただけのターンも続けさせるので、促す語のあるものだけを数える
- 開いたままの自分の PR（Stop）: /orchestrate を呼んだセッションで、枠の点検の先頭に名指しで並べる。枠の状態が
  同じでも、最終応答が自分の PR より先に新しい着手を勧めているか、まだ 1 度も挙げていない PR を名指ししていなければ、
  並べて書き直させる
- 残りを尋ねる発言（UserPromptSubmit と PostToolBatch）: 自分の PR と台帳の場所を渡し、広い検索より先に読ませる。
  作業の途中に届いた発言は会話記録の queued_command の行でしか分からないので、ツールのバッチの後にも見る。行が
  書かれるのがバッチの後になることがあり、そのときは次のバッチか Stop で渡す

/orchestrate を呼んだかは会話記録で決める。台帳は同じ cwd のほかのセッションにも見えるので根拠にしない。
skill の frontmatter の hooks に登録すると、/resume で外れる。
"""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile

# orchestrate の「並列の条件」の、同時に走らせる本数の下限。
MIN_RUNNING = 3
EVENTS = {"Stop", "PostToolBatch", "UserPromptSubmit"}
# Linux の /tmp はほかのユーザーと共有なので、uid を名前に入れ、自分だけが読み書きできるようにする。
STATE_DIR = os.path.join(tempfile.gettempdir(), f"claude-orchestrate-slots-guard-{os.getuid()}")
# background_tasks に載っていても、もう走っていないとみなす status。
ENDED = {"completed", "failed", "killed", "stopped", "cancelled", "canceled"}
COMMAND = re.compile(r"^\s*(?:<command-message>[^<]*</command-message>\s*)?<command-name>/?orchestrate</command-name>")
PROGRESS = re.compile(r"\bgh\s+(?:(?:-R|--repo)[\s=]\S+\s+)?(?:pr\s+merge|issue\s+close)\b")
GO_AHEAD = re.compile("着手|取りかか|進め|続け|再開")
CREATE_PR = re.compile(r"\bgh\s+(?:(?:-R|--repo)[\s=]\S+\s+)?pr\s+(?:create|new)\b")
# gh pr create は作った PR の URL だけを行の終わりに出す。案内や JSON の中の URL は行の途中にある。
CREATED_URL = re.compile(r"(?:^|\s)(https://github\.com/[\w.-]+/[\w.-]+/pull/\d+)\s*$", re.MULTILINE)
# 最終応答で新しい作業を勧めるか聞くときの言い方。「着手しました」「着手の目印」のような報告は、同じ文が問いか
# 勧めのときだけ数える。
NEW_START = re.compile(
    r"着手[^。\n]*?(?:[？?]|ですか|ますか|ましょう|いいか|するか|作るか|進めるか|なら|おすすめ)|次の候補(?!は(?:無|な|あり?ま))"
)
# ユーザーが始めた作業の残りを尋ねるときの言い方。
LEFTOVERS = re.compile(
    "途中|残って|残してな|残り[はをのあ]|残件|放置|中途半端|どうなっ[たて]|やり残|やりかけ|終わって(?:い)?ない|忘れて(?:な|る|い)|未マージ"
)
# 貼り付けと通知はタグで囲まれ、ほかのセッションの発言はタグか PEER の書き出しで届く。
TAGGED = re.compile(r"<([a-z][\w-]*)\b[^>]*>.*?</\1\b[^>]*>", re.DOTALL)
PEER = "Another Claude session sent a message"
# 並べる PR の数。多いと、残りを名指しする一覧が差し込む文を埋める。
MAX_LISTED = 10
# フックの timeout（10 秒）の中で、会話記録を読む時間を残す。
GH_TIMEOUT = 5

CHECK = (
    "/orchestrate を呼んだセッションで、走っている subagent は {running} 本（下限は {minimum} 本）。ターンを終える前に、"
    "orchestrate skill の progress.md の「空きを埋める」の 1.〜6. を順に当てる。中身が会話に無ければ Read で読み直す。"
    "出せる作業は、走っているものの報告や時刻を待たずに今出す。着手の確認を聞くことになったら、1 件ずつに分けずに、"
    "「確認待ちにまとめる」の聞き方でまとめて聞く。ユーザーの質問に答えたターンと Auto Mode では、AskUserQuestion を"
    "呼ばずに最終応答の問いにする。この点検は承認ではないので、着手の確認を得ていない作業は出さない。"
    "ユーザーが orchestrate をやめるか止めるよう言っていれば、点検せずに終える。枠を空けて終えるなら理由を 1 行で書く。"
)
OPEN_PRS = (
    "このセッションで作った PR のうち、開いたままのものが {count} 本ある: {prs}。始めた作業を終わらせるのが先なので、"
    "最終応答では、この PR ごとの今の状態と次の一手（マージの承認の問い、直し、待つ理由と期限のどれか）を、新しい着手の"
    "提案や問いより前に書く。前の応答で聞いて答えの無い PR と、ユーザーが待つか断ると決めた PR は、聞き直さずに、"
    "名前と「未回答」「保留」「断られた」のどれかだけを 1 行で書く。期限を書かずに待つよう勧めていた PR だけは、待つと"
    "何が変わるかを確かめ、今マージするかを聞き直す。この一覧そのものは、マージの承認でも却下でもない。"
)
REPLY = (
    "最終応答には、このターンで聞かれたことへの答えと結果、今返事が要る問いを残す。前の応答から変わっていない返事待ちは、"
    "説明を写し直さずに、対象の名前（PR なら「repo#番号」）だけを 1 行に並べる。"
)
ASKED = (
    "ユーザーの発言が、始めた作業の残りを尋ねるものなら、リポジトリや org を広く検索する前に、自分の記録で答える。"
    "下の PR の一覧と、{ledgers}の確認待ち・未回答・残りと、そこにある Issue の状況のコメントを読み、分かった残りを先に"
    "伝える。記録に無いものを探すのはその後にする。尋ねるものでなければ、発言のとおりに進める。"
)
NO_PRS = "このセッションで作った PR に、開いたままのものは無い。"


def private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    # 同じ名前をほかのユーザーが先に作っていたら、その中には書かない。
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError(f"{path} が自分のディレクトリではない")
    return path


def state_path(session_id):
    return os.path.join(private_dir(STATE_DIR), re.sub(r"[^A-Za-z0-9-]", "_", session_id) + ".json")


def new_state():
    return {
        "offset": 0,
        "calls": 0,
        "progress": 0,
        "checked": None,
        "creating": [],
        "prs": {},
        "raised": [],
        "asked": False,
    }


def load_state(session_id):
    """offset は会話記録を読み終えた位置、calls は /orchestrate の回数、progress は出せる作業が増えうることが
    起きた回数、checked は最後に点検させた状態、creating は結果を待っている gh pr create の tool_use の id、
    prs はこのセッションで作った PR の URL と最後に見た状態、raised は差し込む文か最終応答で 1 度は挙げた PR、asked は残りを尋ねる途中の発言にまだ応じていないか。"""
    state = new_state()
    try:
        with open(state_path(session_id), encoding="utf-8") as f:
            saved = json.load(f)
    except (FileNotFoundError, ValueError):
        return state
    # 項目の足りない状態は、前の形のスクリプトが書いたもの。続きから読むと、それまでに作った PR を拾えない。
    return saved if isinstance(saved, dict) and saved.keys() == state.keys() else state


def save_state(session_id, state):
    path = state_path(session_id)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".state-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def is_call(entry):
    """ユーザーが /orchestrate を打った行か。貼り付けた会話記録の中の同じ文字列は数えない。"""
    content = (entry.get("message") or {}).get("content")
    return entry.get("type") == "user" and isinstance(content, str) and bool(COMMAND.match(content))


def text_of(content):
    if isinstance(content, list):
        return "\n".join(str(c.get("text")) for c in content if isinstance(c, dict) and c.get("type") == "text")
    return content if isinstance(content, str) else ""


def human_text(entry):
    """ターンの始めにユーザーが打った発言。subagent の報告と通知も type は user なので、origin で分ける。"""
    if entry.get("type") != "user" or (entry.get("origin") or {}).get("kind") != "human" or is_call(entry):
        return ""
    return text_of((entry.get("message") or {}).get("content"))


def queued_text(entry):
    """作業の途中に届いたユーザーの発言。"""
    attachment = entry.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
        return ""
    return text_of(attachment.get("prompt")) if (attachment.get("origin") or {}).get("kind") == "human" else ""


def asks_leftovers(text):
    return not text.lstrip().startswith(PEER) and bool(LEFTOVERS.search(TAGGED.sub(" ", text)))


def read_tools(entry, state):
    """ツールの呼び出しと結果から、出せる作業が増えうることの数と、作った PR を state に足す。"""
    content = (entry.get("message") or {}).get("content")
    if not isinstance(content, list):
        return
    for c in content:
        if not isinstance(c, dict):
            continue
        if entry.get("type") == "assistant" and c.get("type") == "tool_use":
            command = str((c.get("input") or {}).get("command") or "") if c.get("name") == "Bash" else ""
            state["progress"] += c.get("name") == "AskUserQuestion" or bool(PROGRESS.search(command))
            if CREATE_PR.search(command):
                state["creating"].append(c.get("id"))
        elif (
            entry.get("type") == "user" and c.get("type") == "tool_result" and c.get("tool_use_id") in state["creating"]
        ):
            state["creating"].remove(c["tool_use_id"])
            # 長い結果は、会話に見せた分が途中で切れる。全文は toolUseResult の stdout にある。
            full = entry.get("toolUseResult")
            output = [text_of(c.get("content")), str(full.get("stdout") or "") if isinstance(full, dict) else ""]
            for url in CREATED_URL.findall("\n".join(output)):
                state["prs"].setdefault(url, None)


def scan(path, state):
    """会話記録の続きを読み、state を進める。

    会話記録は 100 MB を超えることがあり、毎回頭から読むと遅いので、前に読み終えた位置から読む。
    """
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size < state["offset"]:
            # 短くなったなら書き直されているので、頭から数え直す。作った PR は、残った行に無くても開いたままでありうる。
            state.update({**new_state(), **{k: state[k] for k in ("checked", "prs", "raised")}})
        f.seek(state["offset"])
        for raw in f:
            # 書きかけの行は次に読む。
            if not raw.endswith(b"\n"):
                break
            state["offset"] += len(raw)
            if (
                b'"human"' not in raw
                and b"orchestrate</command-name>" not in raw
                and b'"tool_use"' not in raw
                and not any(str(i).encode() in raw for i in state["creating"])
            ):
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain"):
                continue
            state["calls"] += is_call(entry)
            state["progress"] += bool(GO_AHEAD.search(human_text(entry)))
            if human_text(entry):
                # 前のターンの途中に届いた問いは、もう応じ終えている。
                state["asked"] = False
            state["asked"] = state["asked"] or asks_leftovers(queued_text(entry))
            read_tools(entry, state)


def refresh_prs(prs):
    """マージされていない PR の状態を GitHub に 1 回で聞いて prs に書き、状態を読めなかった URL を返す。

    ユーザーやほかのセッションもマージし、自分のマージもループの変数で打つことがあるので、会話記録のコマンドからは
    決めない。閉じた PR は開き直せるので聞き直す。
    """
    urls = [url for url, state in prs.items() if state != "MERGED"]
    if not urls:
        return []
    fields = []
    for i, url in enumerate(urls):
        owner, repo, _, number = url.split("/")[3:]
        fields.append(
            f'p{i}: repository(owner: "{owner}", name: "{repo}") {{ pullRequest(number: {number}) {{ state isDraft }} }}'
        )
    try:
        result = subprocess.run(
            ["gh", "api", "graphql", "--hostname", "github.com", "-f", "query=query { " + " ".join(fields) + " }"],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT,
        )
        # 読めないリポジトリが混ざると終了コードは 1 だが、ほかの PR の分は data に入る。
        data = json.loads(result.stdout).get("data") or {}
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        data = {}
    unread = []
    for i, url in enumerate(urls):
        pr = (data.get(f"p{i}") or {}).get("pullRequest")
        if pr:
            prs[url] = "DRAFT" if pr["state"] == "OPEN" and pr["isDraft"] else pr["state"]
        else:
            unread.append(url)
    return unread


def unfinished(prs):
    """最後に見たときに終わっていなかった PR の URL。"""
    return [url for url, state in prs.items() if state not in ("MERGED", "CLOSED")]


def open_prs(state):
    """開いたままの自分の PR のうち新しい MAX_LISTED 本の URL と注記の組と、全部の本数。状態を読めなかったものは、
    前に閉じていたと分かったもののほかは、落とさずに注記を付ける。"""
    unread = refresh_prs(state["prs"])
    notes = {}
    for url, status in state["prs"].items():
        if url in unread and status != "CLOSED":
            notes[url] = "（状態を確かめられなかった）"
        elif status in ("OPEN", "DRAFT"):
            notes[url] = "（下書き）" if status == "DRAFT" else ""
    return dict(list(notes.items())[-MAX_LISTED:]), len(notes)


def describe(prs, count):
    if not prs:
        return ""
    listed = "、".join(url + note for url, note in prs.items())
    more = f"、ほか {count - len(prs)} 本" if count > len(prs) else ""
    unread = any("確かめ" in note for note in prs.values())
    return OPEN_PRS.format(count=count, prs=listed + more) + (
        "状態を確かめられなかった PR は、`gh pr view` で見てから書く。" if unread else ""
    )


def unnamed(text, prs):
    """text が名指ししていない PR。「repo#番号」「#番号」「PR 番号」、URL のどれでも名指しとみなす。"""
    missing = []
    for url in prs:
        _, repo, _, number = url.split("/")[3:]
        repo = re.escape(repo)
        # \w は日本語の文字にも当たるので、「残りの#2」を落とさないよう英数字だけを並べる。
        name = rf"(?<![A-Za-z0-9_.-])(?:{repo}#|(?:PR ?)?#|PR ?){number}(?!\d)|/{repo}/pull/{number}(?!\d)"
        if not re.search(name, text):
            missing.append(url)
    return missing


def ledgers(payload):
    """判断ログと台帳のファイルのうち、あるもの。cwd は途中で変わりうるので、会話記録のディレクトリの名前でも探す。"""
    cwd = payload.get("cwd") or ""
    keys = [re.sub(r"[^A-Za-z0-9]", "-", cwd), os.path.basename(os.path.dirname(payload.get("transcript_path") or ""))]
    paths = [os.path.expanduser(f"~/.claude/session-state/{key}.md") for key in dict.fromkeys(keys) if key]
    return [path for path in [*paths, os.path.join(cwd, ".orchestrate-ledger.md")] if os.path.isfile(path)]


def answer_leftovers(payload, prs, count):
    """残りを尋ねる発言に応じて差し込む文。"""
    paths = "、".join(ledgers(payload))
    where = (
        f"判断ログと台帳（{paths}）のうちこのセッション（{payload['session_id']}）の節" if paths else "会話の中の記録"
    )
    return [ASKED.format(ledgers=where), describe(prs, count) or NO_PRS]


def running_subagents(tasks):
    """走っている subagent の id。"""
    return sorted(
        str(t.get("id")) for t in tasks if t.get("type") == "subagent" and str(t.get("status")).lower() not in ENDED
    )


def check_slots(payload, state):
    """枠の点検の文と、ユーザーへの知らせの組。"""
    tasks = payload.get("background_tasks")
    if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
        notice = None
        if state["checked"] != "unknown":
            notice = "orchestrate-slots-guard が background_tasks を読めず、並列の枠を点検していない"
        state["checked"] = "unknown"
        return None, notice
    running = running_subagents(tasks)
    now = [running, state["progress"], state["calls"]]
    if payload.get("stop_hook_active") or len(running) >= MIN_RUNNING:
        # 点検で続けたターンを、もう一度は続けさせない。枠が埋まっているときも含めて今の状態を記録し、
        # ここから subagent が終わって前と同じ顔ぶれに戻っても、変わったとみなせるようにする。
        state["checked"] = now
        return None, None
    if now == state["checked"]:
        return None, None
    state["checked"] = now
    return CHECK.format(running=len(running), minimum=MIN_RUNNING), None


def check_stop(payload, state):
    """ターンの終わりに差し込む文と、ユーザーへの知らせの組。"""
    slots, notice = check_slots(payload, state) if state["calls"] else (None, None)
    if payload.get("stop_hook_active"):
        return None, notice
    asked, state["asked"] = state["asked"], False
    reply = payload.get("last_assistant_message") or ""
    start = NEW_START.search(reply) if state["calls"] else None
    fresh = state["calls"] and any(url not in state["raised"] for url in unfinished(state["prs"]))
    if not (slots or asked or start or fresh):
        return None, notice
    prs, count = open_prs(state)
    missing = unnamed(reply, prs)
    parts = []
    if asked and missing:
        parts = answer_leftovers(payload, prs, count)
    elif (
        slots or (start and unnamed(reply[: start.start()], prs)) or any(url not in state["raised"] for url in missing)
    ):
        # 作ったばかりの PR は、点検で続けたターンの中で作ると枠の状態が変わらず、ここでしか挙がらない。
        parts = [describe(prs, count)] if state["calls"] else []
    # 一覧に入りきらない PR も入れる。残すと、ターンの終わりごとに GitHub に聞く。
    state["raised"] = unfinished(state["prs"])
    parts = [part for part in [*parts, slots] if part]
    return "\n".join([*parts, REPLY]) if parts else None, notice


def check(payload):
    """差し込む文と、ユーザーへの知らせの組。"""
    event = payload["hook_event_name"]
    state = load_state(payload["session_id"])
    try:
        scan(payload.get("transcript_path") or "", state)
    except FileNotFoundError:
        return None, None
    context = notice = None
    if event == "Stop":
        context, notice = check_stop(payload, state)
    else:
        asked = state["asked"] if event == "PostToolBatch" else asks_leftovers(payload.get("prompt") or "")
        state["asked"] = False
        # このセッションの作業の記録が無ければ、渡すものが無い。
        if asked and (state["calls"] or state["prs"]):
            context = "\n".join(answer_leftovers(payload, *open_prs(state)))
    save_state(payload["session_id"], state)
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
