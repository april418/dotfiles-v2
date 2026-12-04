#!/usr/bin/env bash
# ==================================================
# compact 後と resume 時にセッション状態をコンテキストへ戻す
# ==================================================
# 要約は「何を話したか」を残すが、案そのものは残して理由だけを落とすため、
# 却下した案を実装し始める事故が起きる。圧縮の外側に置いたセッション状態
# (~/.claude/session-state/<cwd>.md) を compact 直後に戻す。中身は判断
# （採用案・却下案・却下理由）と作業ツリーの状態。
#
# セッションは作業の途中で別のディレクトリ（EnterWorktree で linked worktree など）へ移り、
# 戻ることもある。移る前の判断は前にいた場所の状態ファイルにあり、cwd のキーでは読めないので、
# このセッションが前にいた場所のファイルも、新しくいた順に上限付きで後ろに足す。前にいた場所は
# 会話記録の各行の cwd で取る。会話記録は移った先の projects ディレクトリへ引っ越すので、
# パスからは取れない。
# 状態ファイルのキーそのものは cwd のままにする。worktree で起動したセッションは自分のファイルを
# 読み続け、同じリポジトリの全 worktree が 1 つのファイルで上限を奪い合うこともない。
#   https://qiita.com/hiranuma/items/60cd5dbf642e346f8be7
#
# resume でも戻す。履歴はそのまま読み込まれるが、止まっていた間に同じ cwd の
# ほかのセッションが足した判断は入ってこない。前置きは source で切り替える。
# 要約が行われたと書くと、resume では事実と合わない。
#
# **PostCompact ではこれを実現できない。** あのイベントはログや通知などの
# 副作用専用で、hookSpecificOutput.additionalContext を受け付けない。
# SessionStart は受け付け、matcher に compact を指定すると compact 直後にだけ
# 発火する。そのため実装は SessionStart 側に置く。
#   https://code.claude.com/docs/en/hooks.md
#
# **指示ファイル (CLAUDE.md / AGENTS.md) は流さない。** ユーザー全体の指示と
# cwd とその祖先の指示はハーネスが compact 後にディスクから読み直し、cwd の子に
# ある指示は子のファイルを Read したときに載せ直す。流すと二重になる
# (2.1.295 / 2.1.272 で実測。AGENTS.md は 2.1.277 以降)。
#   https://code.claude.com/docs/en/context-window#what-survives-compaction
#
# ファイル名は役割と合っていないが、改名すると配置先に旧ファイルが残るので変えない。
#
# ## 出力量の上限
#
# additionalContext が 10,000 文字を超えるとハーネスがファイルへ退避し、
# コンテキストには先頭 2,000 文字のプレビューしか載らない。
# **エラーにはならず、載ったように見える。**
#
# 閾値は公開されていないが、本体のバンドルに定数として入っている。
# バージョンが上がったら次で引き直す (2.1.200 で確認)。
#
#   $ grep -ao 'PHa=1e4.\{0,40\}' "$(readlink -f "$(which claude)")"
#   → var PHa=1e4; ... async function CXe(e,t,n,r=PHa){if(e.length<=r)return e;
#
# 判定は `e.length` すなわち文字数であってバイト数ではない。`wc -c` で
# 見積もると日本語 1 文字が 3 バイトなので 3 倍過大になる。`wc -m` を使う。
#
# 上限を超えたら古い側を行の単位で省き、新しい側を上限まで出す。状態ファイルは追記で
# 育ち、最近の判断と、直前の PreCompact が書いた作業ツリーの状態は末尾にある。省いた
# ことは本文の頭に書く。黙って落とすと、全部載ったものとして扱われる。
#
# ## 「決まった前提」節は先に出す
#
# ユーザーが決めた方針は、決めた時点では末尾にあっても、追記が続くと古い側へ押し出されて
# 省かれる。同じ内容が後ろの行に仮置きや推奨として残っていると、決定ではなく仮置きとして
# 読まれる。そこで `## 決まった前提` 節だけは位置によらず抜き出し、ほかの本文より先に出す。
# 節にも上限を設けて残りを判断ログに回し、超えた分は省いたと書く。
set -uo pipefail

INPUT="$(cat)"

# JSON の取り出しに jq を使わない。環境によっては入っておらず、その場合
# 抽出が空になって**フックが黙って素通りする**。防御が無効になったことに
# 気づけないため、依存を持たない実装にする (guard-branch-base.sh と同じ理由)。
extract() {
  printf '%s' "$INPUT" | python3 -c "
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
cur = d
for k in sys.argv[1].split('.'):
    if not isinstance(cur, dict):
        sys.exit(0)
    cur = cur.get(k)
    if cur is None:
        sys.exit(0)
print(cur, end='')
" "$1" 2>/dev/null
}

CWD="$(extract cwd)"
[ -n "$CWD" ] || CWD="$PWD"
SOURCE="$(extract source)"

HOOK_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=./session-state-path.sh
. "$HOOK_DIR/session-state-path.sh"
STATE="$(session_state_path "$CWD")"
TRANSCRIPT="$(extract transcript_path)"
# 会話記録に出た cwd を、最後に出た順の新しい側から並べる。行ごとに JSON を解くと数十 MB の記録で
# 遅いので、cwd のキーだけを正規表現で拾う。Codex の会話記録は行の頂上に cwd を持たないので空になる。
NL=$'\n'
PREV_STATES=""
while IFS= read -r prev; do
  [ -n "$prev" ] || continue
  path="$(session_state_path "$prev")"
  [ "$path" != "$STATE" ] || continue
  case "$NL$PREV_STATES" in *"$NL$path$NL"*) continue ;; esac
  PREV_STATES="$PREV_STATES$path$NL"
done < <(
  python3 - "$TRANSCRIPT" "$CWD" 2>/dev/null <<'PREV'
import json, re, sys

pat = re.compile(rb'"cwd"\s*:\s*("(?:[^"\\]|\\.)*")')
last = {}
try:
    with open(sys.argv[1], "rb") as f:
        for n, line in enumerate(f):
            for m in pat.finditer(line):
                try:
                    last[json.loads(m.group(1))] = n
                except Exception:
                    pass
except Exception:
    pass
for cwd, _ in sorted(last.items(), key=lambda kv: -kv[1]):
    if cwd != sys.argv[2]:
        print(cwd)
PREV
)

STATE="$STATE" PREV_STATES="$PREV_STATES" SOURCE="$SOURCE" python3 <<'PY'
import json, os, pathlib

STATE = pathlib.Path(os.environ["STATE"])
PREV_STATES = [pathlib.Path(x) for x in os.environ.get("PREV_STATES", "").splitlines() if x]
SOURCE = os.environ.get("SOURCE", "")

# 全体の上限。ハーネスの 10,000 に 1 割のマージンを取る。冒頭「出力量の上限」を参照。
MAX_TOTAL_CHARS = 9_000
# 前にいた場所の分を合わせた上限と、1 つの場所で前提節に回す上限。いまの cwd の判断が載る分を残す。
MAX_PREV_CHARS = 3_500
MAX_PREV_PREMISES_CHARS = 1_500
# 残りがこれを切ったら、それより古い場所は足さない。見出しと案内文だけになる。
MIN_PREV_BLOCK_CHARS = 600


def read(path):
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


# 状態が無い・空なら黙って終わる。見出しだけを返すと「判断が無い」と読める
# 文字列がコンテキストに入る。
body = read(STATE)
prev_bodies = [(path, read(path)) for path in PREV_STATES]
prev_bodies = [(path, b) for path, b in prev_bodies if b.strip()]
if not body.strip() and not prev_bodies:
    raise SystemExit(0)

append_rule = (
    f"\n\nグローバル指示の「判断ログ」節に挙げた場面で判断を下したら、その節の書き方で {STATE} の「判断ログ」節へ追記すること。"
)
if SOURCE == "resume":
    lead = (
        "セッションが再開された。会話の履歴はそのまま読み込まれているが、止まっていた間に"
        "同じ作業ディレクトリのほかのセッションが下した判断は入っていない。以下はこの作業"
        "ディレクトリの状態ファイルで、並行して動いたセッションや以前のセッションの判断も含む。"
        "以下のうち、いまの作業に関わる判断だけを使うこと。履歴に会話の要約があれば、要約には"
        "判断（採用案・却下案・却下理由）と順序制約が残らないので、要約の側は仮説として扱うこと。"
        "履歴と以下、または以下の判断どうしが食い違うときは、新しいほうを採ること。新しさは"
        "日付か覆したという記述で決める。履歴に無い判断で、履歴の最後のやり取りより後の日付が"
        "付いたものは、止まっていた間に足されたものとして以下を採る。どちらでも決められなければ、"
        "グローバル指示の「ユーザーに判断を委ねるとき」節に従って確かめること。"
        "「作業ツリーの状態」節は見出しの時刻に保存した写しで、いまの状態ではないので、"
        "使う前に git status で確かめること。履歴の中に前に戻した状態ファイルの写しがあれば、"
        "こちらを正とすること。" + append_rule
    )
else:
    lead = (
        "会話の要約が行われた。要約には「何を話したか」しか残らず、判断（採用案・"
        "却下案・却下理由）と順序制約は落ちる。以下はこの作業ディレクトリの状態ファイルで、"
        "並行して動いたセッションや以前のセッションの判断も含む。いまの作業に関わる"
        "判断は以下を正とし、要約の側は仮説として扱うこと。ただし以下の判断どうし、または"
        "以下と要約が食い違うときは、新しいほうを採ること。新しさは日付（要約はいまの"
        "セッションのもの）か覆したという記述で決め、どちらでも決められなければ、"
        "グローバル指示の「ユーザーに判断を委ねるとき」節に従って確かめること。" + append_rule
    )
heading = f"\n\n# この作業ディレクトリの状態 ({STATE})\n\n"

PREMISES_HEADING = "## 決まった前提"
# 節の終わりの印。save-session-state.sh が節と一緒に置く。印が無いと、節の後ろに見出しの
# 無い追記が続いたとき、その行まで節として先に出してしまう。
PREMISES_END = "<!-- 決まった前提はここまで。前提の行はこの印より上に書く -->"
# 節に回す上限。節が育ちすぎて判断ログの新しい側が載らなくなると、直前の作業の続きが
# 分からなくなるので、全体の上限の半分より下に置く。
MAX_PREMISES_CHARS = 3_500
NOTE_BUDGET = 200  # 省略の注記 1 つを収める分


def u16(s):
    # ハーネスの判定は JS の length で、UTF-16 のコード単位を数える。絵文字のような
    # BMP の外の文字は len() では 1、length では 2 になる。
    return len(s.encode("utf-16-le")) // 2


def split_premises(lines):
    """「決まった前提」節を抜き出す。

    返すのは (節の行, 残りの行, 見出しの行番号)。節が無ければ ([], lines, None)。
    節は見出しから、終わりの印か次の `#`・`##` の見出しの前まで。印はどちらにも残さない。
    見出しを探すときはコードブロックの中で引用された見出しを飛ばすが、節の中ではフェンスを
    数えない。閉じ忘れのフェンスが 1 つあるだけで、判断ログ全体が前提として先に出るのを防ぐ。
    """
    in_fence = False
    start = None
    for i, line in enumerate(lines):
        if start is None:
            if line.startswith("```"):
                in_fence = not in_fence
            elif not in_fence and line.rstrip() == PREMISES_HEADING:
                start = i
            continue
        if line.rstrip() == PREMISES_END:
            return lines[start:i], lines[:start] + lines[i + 1 :], start + 1
        if line.startswith("# ") or line.startswith("## "):
            return lines[start:i], lines[:start] + lines[i:], start + 1
    if start is None:
        return [], lines, None
    return lines[start:], lines[:start], start + 1


def tail_lines(lines, budget):
    """末尾から budget に収まるだけの行の開始位置を返す。"""
    start, used = len(lines), 0
    while start > 0 and used + u16(lines[start - 1]) <= budget:
        start -= 1
        used += u16(lines[start])
    # 省いた側でコードブロックが開いたままなら、閉じのフェンスの次の行から始める。
    # そのまま始めると、閉じのフェンスが開きとして読まれ、以降が全部コードに見える。
    if sum(line.startswith("```") for line in lines[:start]) % 2:
        while start < len(lines) and not lines[start].startswith("```"):
            start += 1
        start += 1
    return start


AUTO_HEADING = "## 作業ツリーの状態"
AUTO_END = "<!-- 作業ツリーの状態はここまで"
# 終わりの印が無い古い形式で、自動収集の節に出る行。save-session-state.sh の skip_legacy_auto と同じ形。
AUTO_LINE_PREFIXES = ("cwd: `", "### ", "- ブランチ: `", "- 未コミットの変更", "- 直近のコミット", "（作業中のリポジトリを特定できなかった）")


def drop_auto_section(lines):
    """PreCompact が書く作業ツリーの状態の節を除く。前にいた場所のそれは、いまの cwd の状態ではない。

    印の無い古い形式では、節に出る形の行だけを飛ばし、その後ろのモデルの行は残す。
    """
    out, i = [], 0
    while i < len(lines):
        if not lines[i].startswith(AUTO_HEADING):
            out.append(lines[i])
            i += 1
            continue
        end = next((k for k in range(i + 1, len(lines)) if lines[k].startswith(AUTO_END)), None)
        if end is not None:
            i = end + 1
            continue
        i += 1
        in_fence = False
        while i < len(lines):
            t = lines[i].rstrip("\r\n")
            if t.startswith("```"):
                in_fence = not in_fence
            elif not in_fence and t and not t.startswith(AUTO_LINE_PREFIXES):
                break
            i += 1
    return out


PREMISES_RULE = (
    "「決まった前提」節はユーザーが決めた方針と制約なので、判断ログの仮置き・推奨と"
    "食い違えばこの節を採ること。ユーザーの決定どうしの食い違いは、上の新しさの決め方に従うこと。"
)


def prev_block(path, text, room):
    """前にいた場所の状態ファイルを、前提節と新しい側に分けて room に収める。

    前提を判断と一緒に末尾から切ると、大きいファイルでは前提から落ちるので、前提は別の枠で先に置く。
    返すのは (ブロック, 前提を載せたか)。
    """
    premises, rest, _ = split_premises(drop_auto_section(text.splitlines(keepends=True)))
    head = (
        f"\n\n# 前にいた場所の状態 ({path})\n\n"
        "（このセッションは前にこの場所にいた。そこで下した判断はこちらに残る。同じ場所のほかの"
        "セッションの判断も混ざるので、いまの作業に関わるものだけを使うこと。新しく書く判断は、"
        "冒頭に書いた追記先へ書くこと）\n\n"
    )
    premises_text = ""
    if any(l.strip() and not l.lstrip().startswith("<!--") for l in premises[1:]):
        cap = min(MAX_PREV_PREMISES_CHARS, room // 2)
        premises_text = "".join(premises).strip("\n") + "\n"
        if u16(premises_text) > cap:
            body_lines = premises[1:]
            s0 = tail_lines(body_lines, cap - u16(premises[0]) - NOTE_BUDGET)
            premises_text = (
                premises[0]
                + f"（節の全 {len(body_lines)} 行のうち、後ろの {len(body_lines) - s0} 行だけを載せた）\n"
                + "".join(body_lines[s0:]).strip("\n")
                + "\n"
            )
        premises_text += "\n"
    rest_text = "".join(rest).strip("\n") + "\n"
    space = room - u16(head + premises_text)
    if u16(rest_text) > space:
        lines = rest_text.splitlines(keepends=True)
        kept = "".join(lines[tail_lines(lines, max(space - NOTE_BUDGET, 0)) :])
        rest_text = f"（全 {len(rest_text):,} 文字のうち、新しい側の {len(kept):,} 文字だけを載せた）\n\n" + kept
    return head + premises_text + rest_text, bool(premises_text)


# 前にいた場所のファイルを、最近いた順に、合わせて上限まで載せる。
prev_part = ""
prev_has_premises = False
remaining = MAX_PREV_CHARS
for path, text in prev_bodies:
    if remaining < MIN_PREV_BLOCK_CHARS:
        break
    block, has_premises = prev_block(path, text, remaining)
    prev_part += block
    prev_has_premises |= has_premises
    remaining -= u16(block)
if prev_has_premises:
    lead += PREMISES_RULE

if not body.strip():
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": lead.replace("以下はこの作業ディレクトリの状態ファイル", "以下はこのセッションが前にいた場所の状態ファイル", 1)
            + prev_part,
        }
    }))
    raise SystemExit(0)

premises, rest, premises_lineno = split_premises(body.splitlines(keepends=True))

# 見出しと HTML コメントの案内しかない節は出さない。見出しだけを出すと「前提が無い」と
# 読める文字列が入るうえ、案内文に上限を使う。
premises_block = ""
if any(l.strip() and not l.lstrip().startswith("<!--") for l in premises[1:]):
    if u16("".join(premises)) > MAX_PREMISES_CHARS:
        # 前提は書き換えて保つので並びに日付の順は無いが、足した行は末尾に来る。
        s = tail_lines(premises[1:], MAX_PREMISES_CHARS - u16(premises[0]) - NOTE_BUDGET) + 1
        premises_block = (
            premises[0]
            + f"（節の全 {len(premises) - 1} 行のうち、後ろの {max(len(premises) - s, 0)} 行だけを載せた。"
            f"全文は状態ファイルの {premises_lineno} 行目から Read すること）\n"
            + "".join(premises[s:])
        )
    else:
        premises_block = "".join(premises)
    premises_block = premises_block.rstrip() + "\n\n"
    # 節が勝つのは判断ログの仮置き・推奨に対してだけにする。ユーザーの決定どうしの食い違いまで
    # 節を勝たせると、書き換え損ねた古い行が、要約にある新しい決定を覆す。
    if PREMISES_RULE not in lead:
        lead += PREMISES_RULE

rest_body = "".join(rest).strip("\n") + "\n"
if u16(lead + heading + premises_block + rest_body + prev_part) > MAX_TOTAL_CHARS:
    rest_lines = rest_body.splitlines(keepends=True)
    budget = MAX_TOTAL_CHARS - u16(lead + heading + premises_block + prev_part) - NOTE_BUDGET
    # 判断は日付で始まる 1 行の箇条書きで、見出しを持たないものが多い。見出しで
    # 切ると、末尾の作業ツリーの状態の節まで飛んで最近の判断を落とすので、行で切る。
    kept = "".join(rest_lines[tail_lines(rest_lines, budget):])
    scope = "「決まった前提」節のほかの" if premises_block else ""
    rest_body = (
        f"（{scope}全 {len(rest_body):,} 文字のうち、新しい側の {len(kept):,} 文字だけを載せた。"
        "古い判断が要るときは、全文を grep するか offset を付けて Read すること）\n\n"
        + kept
    )

print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": lead + heading + premises_block + rest_body + prev_part,
    }
}))
PY
