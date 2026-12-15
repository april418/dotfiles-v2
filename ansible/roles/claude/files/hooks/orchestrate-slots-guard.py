"""/orchestrate を呼んだセッションが並列の枠を空けたままターンを終えるとき、枠を埋めたかを点検させる。

Stop で走り、走っている subagent が MIN_RUNNING 本を下回っていれば、orchestrate skill の「空きを埋める」を
確かめる一文を additionalContext で差し込んでターンを続けさせる。出せる作業が残っているかはこのスクリプトには
分からないので、決めるのはモデルに任せ、同じ状態では 1 回しか差し込まない。状態が変わったとみなすのは、
走っている subagent の顔ぶれが変わったときと、出せる作業が増えうることが起きたとき（PR のマージか Issue の
クローズを流した、AskUserQuestion で聞いた、ユーザーが着手や続行を促した、/orchestrate が呼び直された）である。
ユーザーの発言をすべて数えると、質問に答えただけのターンも続けさせるので、促す語のあるものだけを数える。

/orchestrate を呼んだかは会話記録で決める。台帳は同じ cwd のほかのセッションにも見えるので根拠にしない。
skill の frontmatter の hooks に登録すると、/resume で外れる。
"""

import json
import os
import re
import stat
import sys
import tempfile

# orchestrate の「並列の条件」の、同時に走らせる本数の下限。
MIN_RUNNING = 3
# Linux の /tmp はほかのユーザーと共有なので、uid を名前に入れ、自分だけが読み書きできるようにする。
STATE_DIR = os.path.join(tempfile.gettempdir(), f"claude-orchestrate-slots-guard-{os.getuid()}")
# background_tasks に載っていても、もう走っていないとみなす status。
ENDED = {"completed", "failed", "killed", "stopped", "cancelled", "canceled"}
COMMAND = re.compile(r"^\s*(?:<command-message>[^<]*</command-message>\s*)?<command-name>/?orchestrate</command-name>")
PROGRESS = re.compile(r"\bgh\s+(?:(?:-R|--repo)[\s=]\S+\s+)?(?:pr\s+merge|issue\s+close)\b")
GO_AHEAD = re.compile("着手|取りかか|進め|続け|再開")

CHECK = (
    "/orchestrate を呼んだセッションで、走っている subagent は {running} 本（下限は {minimum} 本）。ターンを終える前に、"
    "orchestrate skill の progress.md の「空きを埋める」の 1.〜6. を順に当てる。中身が会話に無ければ Read で読み直す。"
    "出せる作業は、走っているものの報告や時刻を待たずに今出す。着手の確認を聞くことになったら、1 件ずつに分けずに、"
    "「確認待ちにまとめる」の聞き方でまとめて聞く。ユーザーの質問に答えたターンと Auto Mode では、AskUserQuestion を"
    "呼ばずに最終応答の問いにする。この点検は承認ではないので、着手の確認を得ていない作業は出さない。"
    "ユーザーが orchestrate をやめるか止めるよう言っていれば、点検せずに終える。"
    "最終応答には、直前の応答でユーザーに伝えた答えと問いを省かずに入れ、枠を空けて終えるなら理由を 1 行で書く。"
)


def private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    # 同じ名前をほかのユーザーが先に作っていたら、その中には書かない。
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError(f"{path} が自分のディレクトリではない")
    return path


def state_path(session_id):
    return os.path.join(private_dir(STATE_DIR), re.sub(r"[^A-Za-z0-9-]", "_", session_id) + ".json")


def load_state(session_id):
    """offset は会話記録を読み終えた位置、calls は /orchestrate の回数、progress は出せる作業が増えうることが
    起きた回数、checked は最後に点検させた状態。"""
    state = {"offset": 0, "calls": 0, "progress": 0, "checked": None}
    try:
        with open(state_path(session_id), encoding="utf-8") as f:
            saved = json.load(f)
    except (FileNotFoundError, ValueError):
        return state
    if isinstance(saved, dict):
        state.update({k: saved[k] for k in state if k in saved})
    return state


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


def is_go_ahead(entry):
    """ユーザーが着手や続行を促した発言か。subagent の報告と通知も type は user なので、origin で分ける。"""
    if entry.get("type") != "user" or (entry.get("origin") or {}).get("kind") != "human":
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(str(c.get("text")) for c in content if isinstance(c, dict) and c.get("type") == "text")
    return isinstance(content, str) and not is_call(entry) and bool(GO_AHEAD.search(content))


def count_progress(entry):
    """assistant の行のうち、出せる作業が増えうるツールの呼び出しの数。"""
    content = (entry.get("message") or {}).get("content")
    if entry.get("type") != "assistant" or not isinstance(content, list):
        return 0
    count = 0
    for c in content:
        if not isinstance(c, dict) or c.get("type") != "tool_use":
            continue
        command = str((c.get("input") or {}).get("command") or "") if c.get("name") == "Bash" else ""
        count += c.get("name") == "AskUserQuestion" or bool(PROGRESS.search(command))
    return count


def scan(path, state):
    """会話記録の続きを読み、state の offset・calls・progress を進める。

    会話記録は 100 MB を超えることがあり、Stop のたびに頭から読むと遅いので、前に読み終えた位置から読む。
    """
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size < state["offset"]:
            # 短くなったなら書き直されているので、頭から数え直す。
            state.update(offset=0, calls=0, progress=0)
        f.seek(state["offset"])
        for raw in f:
            # 書きかけの行は次の Stop で読む。
            if not raw.endswith(b"\n"):
                break
            state["offset"] += len(raw)
            if b'"human"' not in raw and b"orchestrate</command-name>" not in raw and b'"tool_use"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain"):
                continue
            state["calls"] += is_call(entry)
            state["progress"] += count_progress(entry) + is_go_ahead(entry)


def running_subagents(tasks):
    """走っている subagent の id。"""
    return sorted(
        str(t.get("id")) for t in tasks if t.get("type") == "subagent" and str(t.get("status")).lower() not in ENDED
    )


def check(payload):
    """差し込む文と、ユーザーへの知らせの組。"""
    session_id = payload["session_id"]
    state = load_state(session_id)
    try:
        scan(payload.get("transcript_path") or "", state)
    except FileNotFoundError:
        return None, None
    context = notice = None
    if state["calls"]:
        tasks = payload.get("background_tasks")
        if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
            if state["checked"] != "unknown":
                notice = "orchestrate-slots-guard が background_tasks を読めず、並列の枠を点検していない"
            state["checked"] = "unknown"
        else:
            running = running_subagents(tasks)
            now = [running, state["progress"], state["calls"]]
            if payload.get("stop_hook_active") or len(running) >= MIN_RUNNING:
                # 点検で続けたターンを、もう一度は続けさせない。枠が埋まっているときも含めて今の状態を記録し、
                # ここから subagent が終わって前と同じ顔ぶれに戻っても、変わったとみなせるようにする。
                state["checked"] = now
            elif now != state["checked"]:
                context = CHECK.format(running=len(running), minimum=MIN_RUNNING)
                state["checked"] = now
    save_state(session_id, state)
    return context, notice


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    # 並列の枠を持つのはメインだけなので、subagent では点検しない。
    if payload.get("agent_id") or payload.get("hook_event_name") != "Stop" or not payload.get("session_id"):
        return
    output = {}
    try:
        context, notice = check(payload)
    except Exception as e:  # noqa: BLE001
        # 黙ると壊れたことに気づけない。ターンは止めない。
        context, notice = None, f"orchestrate-slots-guard が失敗した（{type(e).__name__}: {str(e)[:200]}）"
    if context:
        output["hookSpecificOutput"] = {"hookEventName": "Stop", "additionalContext": context}
    if notice:
        output["systemMessage"] = notice
    if output:
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
