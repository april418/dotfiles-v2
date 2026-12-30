#!/usr/bin/env bash
# ==================================================
# 圧縮の直前に、機械で拾える作業状態を保存する
# ==================================================
# compact は「何を話したか」の要約を作る非可逆操作で、判断（採用案・却下案・
# 却下理由）や順序制約が落ちる。要約に案そのものは残るのに理由だけが消えるため、
# 却下したはずの案を実装し始める、失敗した手順を復旧手順として再実行する、
# といった誤動作が起きる。
#   https://qiita.com/hiranuma/items/60cd5dbf642e346f8be7
#
# ## このフックが書くもの / 書かないもの
#
# **シェルスクリプトはモデルの判断を知らない。** ここで保存できるのは
# git の状態のような機械で拾えるものだけである。判断ログはモデル自身が
# 作業中に同じファイルへ追記する（グローバル指示「判断ログ」を参照）。
#
# そのため既存の内容は消さない。機械が拾える節だけを差し替え、モデルが
# 書いた節はそのまま残す。「決まった前提」節が無いファイルにだけ、空の節を
# 1 行目の見出しの直後に差し込む（置き場所の理由は下の premises_heading）。
#
# 圧縮はブロックしない。PreCompact は exit 2 でブロックできるが、自動 compact
# を止めると context が溢れたまま進めなくなる。
set -uo pipefail

INPUT="$(cat)"
HOOK_DIR="$(cd "$(dirname "$0")" && pwd)"

# jq を使わない理由は guard-branch-base.sh と同じ。入っていない環境では
# 抽出が空になり、フックが黙って素通りして気づけない。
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
TRIGGER="$(extract trigger)"
TRANSCRIPT="$(extract transcript_path)"

# 発火した時刻を残す。systemMessage は会話記録に残らないので、アイドル圧縮で
# 発火したか・要約を作る時点と当てる時点のどちらで発火したかを後から確かめられない。
# 保存の途中で落ちても残るよう、最初に書く。
HOOK_LOG="$HOME/.local/state/claude-hooks/precompact.log"
if mkdir -p "$(dirname "$HOOK_LOG")" 2>/dev/null; then
  printf '%s\ttrigger=%s\tsession=%s\tcwd=%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${TRIGGER:-unknown}" "$(extract session_id)" "$CWD" >>"$HOOK_LOG"
  # 1 行は 200 バイトほどなので、1,000 行で切っても 200 KB に収まる。
  if [ "$(wc -l <"$HOOK_LOG")" -gt 1000 ]; then
    tail -n 1000 "$HOOK_LOG" >"$HOOK_LOG.tmp" && mv "$HOOK_LOG.tmp" "$HOOK_LOG"
  fi
fi

# shellcheck source=./session-state-path.sh
. "$HOOK_DIR/session-state-path.sh"
STATE="$(session_state_path "$CWD")"
mkdir -p "$(dirname "$STATE")" 2>/dev/null || exit 0

# 作業中のリポジトリだけを対象にする。親ディレクトリで起動すると候補が全部
# ヒットするため（実測で 6 件）、transcript から絞る。
REPOS="$(CWD="$CWD" TRANSCRIPT="$TRANSCRIPT" HOOK_DIR="$HOOK_DIR" python3 -c "
import importlib.util, os, pathlib
spec = importlib.util.spec_from_file_location(
    'active_projects', os.path.join(os.environ['HOOK_DIR'], 'active-projects.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
for r in m.git_repos(pathlib.Path(os.environ['CWD']), os.environ.get('TRANSCRIPT', '')):
    print(r)
")" || REPOS=""

collect() {
  # resume では前に圧縮したときの写しが読まれるので、いつの状態かを見出しに残す。
  printf '## 作業ツリーの状態（自動収集 / trigger=%s / %s）\n\n' "${TRIGGER:-unknown}" "$(date -u +%Y-%m-%dT%H:%MZ)"
  printf 'cwd: `%s`\n\n' "$CWD"

  [ -n "$REPOS" ] || {
    printf '（作業中のリポジトリを特定できなかった）\n'
    return
  }

  local repo
  while IFS= read -r repo; do
    [ -n "$repo" ] || continue
    local branch status log
    branch="$(git -C "$repo" rev-parse --abbrev-ref HEAD 2>/dev/null)" || continue
    printf '### %s\n\n' "$(basename "$repo")"
    printf -- '- ブランチ: `%s`\n' "$branch"

    status="$(git -C "$repo" status --short 2>/dev/null | head -20)"
    if [ -n "$status" ]; then
      printf -- '- 未コミットの変更:\n\n```\n%s\n```\n\n' "$status"
    else
      printf -- '- 未コミットの変更: なし\n\n'
    fi

    log="$(git -C "$repo" log --oneline -5 2>/dev/null)"
    [ -n "$log" ] && printf -- '- 直近のコミット:\n\n```\n%s\n```\n\n' "$log"
  done <<<"$REPOS"
}

AUTO="$(collect)"

# 既存ファイルからモデルが書いた行をすべて保ち、自動収集の節だけを差し替える。
# 失敗したら書かずに抜け、保存できなかったことを表示する。
AUTO="$AUTO" STATE="$STATE" python3 <<'PY' || {
import os, pathlib, sys

state = pathlib.Path(os.environ["STATE"])
auto = os.environ["AUTO"]
marker = "## 作業ツリーの状態（自動収集"
# モデルは自動収集の節の後ろに箇条書きや見出しを足し、その形は決まっていない。
# 見出しで節の終わりを探すと取りこぼすので、終わりを印で示す。印の中の文は、
# ファイルを読んだモデルが印より前に書き足さないためにある。
end_marker = "<!-- 作業ツリーの状態はここまで。PreCompact フックが毎回書き換えるので、追記はこの行より後ろへ -->"

# 「決まった前提」節。見出しと終わりの印は reload-claude-md.sh と同じ文字列にする。モデルが置き場所を
# 選ぶと末尾に置かれ、後から足した判断が節に入る。そこで節の無いファイルには、このフックが 1 行目の
# 見出しの直後に差し込む。
premises_heading = "## 決まった前提"
premises_end = "<!-- 決まった前提はここまで。前提の行はこの印より上に書く -->"
premises_section = (
    f"{premises_heading}\n\n"
    "<!-- グローバル指示の「判断ログ」節の書き方で、ユーザーが決めた方針と制約を 1 行ずつ置く -->\n\n"
    f"{premises_end}\n\n"
)

header = (
    "# セッション状態\n\n"
    "compact で失われる判断と状態を、圧縮の外側に置くためのファイル。\n"
    "「作業ツリーの状態」節は PreCompact フックが毎回書き換える。\n"
    "それ以外の節はモデルが書く。消さないこと。\n\n"
    + premises_section
    + "## 判断ログ\n\n"
    "グローバル指示の「判断ログ」節の書き方で、ここへ追記する。\n"
)

existing = ""
if state.is_file():
    # UTF-8 として読めないバイトも書き戻せるようにする。読めないからと空扱いすると、
    # ファイル全体を header で上書きしてしまう。
    try:
        existing = state.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        sys.exit(1)


# collect() が節の最後に出しうる行。
legacy_last_lines = ("（作業中のリポジトリを特定できなかった）", "- 未コミットの変更: なし")


def skip_legacy_auto(lines, i):
    """終わりの印が無い自動収集の節を、collect() が出す行の形だけ読み飛ばす。

    返すのは、節の後ろにあるモデルの行の位置。lines を書き換えることがある。
    """
    in_fence = False
    while i < len(lines):
        s = lines[i].rstrip("\r\n")
        # 印の無いファイルは末尾に改行が無く、追記が節の最後の行にくっついていることがある。
        # くっついた機械の部分だけを外して残す。
        if in_fence:
            if s == "```":
                in_fence = False
            elif s.startswith("```"):
                lines[i] = lines[i][3:]
                return i
        elif s == "```":
            in_fence = True
        elif s.startswith("### "):
            following = [l.strip() for l in lines[i + 1 : i + 3] if l.strip()]
            if not (following and following[0].startswith("- ブランチ: `")):
                return i
        elif s in ("", "- 未コミットの変更:", "- 直近のコミット:", *legacy_last_lines) or s.startswith(
            ("cwd: `", "- ブランチ: `")
        ):
            pass
        else:
            for p in legacy_last_lines:
                if s.startswith(p):
                    lines[i] = lines[i][len(p) :]
            return i
        i += 1
    return i


def is_auto_start(lines, i):
    """collect() の出力の始まりか。

    コードブロックの中で引用された見出しを節と取り違えないよう、次の行まで見る。
    フェンスを追って判定すると、閉じ忘れのフェンスがあるたびに節が増えていく。
    """
    if not lines[i].startswith(marker):
        return False
    following = [l.strip() for l in lines[i + 1 : i + 3] if l.strip()]
    return bool(following) and following[0].startswith("cwd: `")


lines = existing.splitlines(keepends=True)
kept_lines = []
i = 0
while i < len(lines):
    if not is_auto_start(lines, i):
        kept_lines.append(lines[i])
        i += 1
        continue
    j = i + 1
    while j < len(lines) and not is_auto_start(lines, j):
        if lines[j].rstrip("\r\n") == end_marker:
            break
        j += 1
    if j < len(lines) and lines[j].rstrip("\r\n") == end_marker:
        i = j + 1
    else:
        i = skip_legacy_auto(lines, i + 1)
kept = "".join(kept_lines).rstrip() or header


def has_premises(text):
    # コードブロックの中で引用された見出しは節と見なさない。reload-claude-md.sh と同じ判定。
    in_fence = False
    for line in text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and line.rstrip() == premises_heading:
            return True
    return False


if not has_premises(kept):
    first, _, after = kept.partition("\n")
    if first.startswith("# "):
        kept = f"{first}\n\n{premises_section}{after.lstrip(chr(10))}".rstrip()
    else:
        kept = (premises_section + kept).rstrip()

# 末尾に改行を付ける。無いと、シェルの >> で足した最初の行が終わりの印にくっつく。
state.write_text(f"{kept}\n\n{auto}\n\n{end_marker}\n", encoding="utf-8", errors="surrogateescape")
PY
  printf '{"systemMessage":"セッション状態を保存できなかった: %s"}\n' "$STATE"
  exit 0
}

# 保存したことをユーザーに見せる。黙って動くと、動いていないのか
# 保存するものが無かったのか区別できない。
printf '{"systemMessage":"セッション状態を保存した: %s"}\n' "$STATE"
