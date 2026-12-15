"""会話の要約の後に、このセッションで呼んだ skill の名前を知らせ、本文が欠けたものを使う前に呼び直させる。

要約の後に Claude Code が戻す skill の本文は、長いと途中で切れ、数が多いと丸ごと外れる。Claude Code にも、欠けた
skill を名指しして呼び直させる案内がある（会話記録の invoked_skills の skillsToReload）が、出ないことがある。出ないと、
外れた skill があったことにモデルは気づけない。

SessionStart の時点で、どの本文がどこまで戻ったかが会話記録に書かれている保証は無い。このスクリプトは名前だけを
渡し、欠けているかは戻った本文を見られるモデルに任せる。すべてを呼び直させると、要約で空けた分がまた埋まるので、
欠けた skill を次に使うときに限る。

拾うのは成功した Skill ツールの呼び出しだけである。ユーザーが打った /<名前> には、モデルから呼び直せないもの
（disable-model-invocation の skill）が混ざるので拾わない。subagent で走る skill（context: fork）も、本文がメインの会話に
入らず、呼び直すと作業がもう一度走るので拾わない。
"""

import json
import sys

# 新しく呼んだ順に載せる数。一覧が長いと、今の作業に要るものが埋もれる。
MAX_NAMES = 20

REMINDER = (
    "会話の要約の後に戻る skill の本文は、途中で切れるか、丸ごと外れることがある。このセッションで Skill ツールから"
    "呼んだ skill は、新しい順に次のとおり: {names}。"
    "この中の skill が扱う操作をするときは、その前に、上に戻っている本文を確かめる。本文が無いか、"
    "「skill content truncated for compaction」の印で終わっていれば、Read ではなく Skill ツールで呼び直してから続ける。"
    "全文が戻っているものと、この後の作業で使わないものは呼び直さない。"
    "呼び直すのは手順の本文を戻すためで、戻った本文に付いている「再実行しない」という注意には当たらない。"
    "前に呼んだときの引数の依頼や、済んだ手順はやり直さない。"
)


def blocks(entry):
    content = (entry.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def is_forked(result):
    """subagent で走った skill の結果か。"""
    content = result.get("content")
    if isinstance(content, list):
        content = next((c.get("text") for c in content if isinstance(c, dict) and c.get("type") == "text"), "")
    # 後ろに続く subagent の報告の中の同じ語は見ない。
    return isinstance(content, str) and "(forked execution" in content.split("\n", 1)[0]


def used_skills(path):
    """成功した Skill の呼び出しの名前を、最後に呼んだ順の新しい側から返す。"""
    pending, last = {}, {}
    with open(path, "rb") as f:
        for n, raw in enumerate(f):
            # 会話記録は 100 MB を超えることがあるので、関わる行だけを JSON として読む。
            if b'"Skill"' not in raw and not (pending and b'"tool_result"' in raw):
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(entry, dict) or entry.get("isSidechain"):
                continue
            for b in blocks(entry):
                if b.get("type") == "tool_use" and b.get("name") == "Skill":
                    name = (b.get("input") or {}).get("skill")
                    if isinstance(name, str) and name:
                        pending[b.get("id")] = name.lstrip("/")
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                    name = pending.pop(b["tool_use_id"])
                    if not b.get("is_error") and not is_forked(b):
                        last[name] = n
    return sorted(last, key=last.get, reverse=True)


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return
    # subagent で走ると transcript_path がメインの会話記録を指しうるので、メインの skill を知らせないよう外す。
    if payload.get("source") != "compact" or payload.get("agent_id"):
        return
    try:
        names = used_skills(payload.get("transcript_path") or "")
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        # 黙ると、案内が出なくなったことに気づけない。
        print(json.dumps({"systemMessage": f"remind-used-skills が失敗した（{type(e).__name__}: {str(e)[:200]}）"}))
        return
    if names:
        context = REMINDER.format(names="、".join(names[:MAX_NAMES]))
        output = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
