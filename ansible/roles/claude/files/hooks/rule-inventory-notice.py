"""記憶の棚卸しの時期が来たら、利用者に知らせる（SessionStart の startup で動かす）。

消すかどうかは中身の判断なので、ここでは何も消さない。モデルのコンテキストにも入れない。棚卸しを促す文を
毎回読ませると、それ自体が溜まったルールになる。
"""

import datetime
import json
import pathlib
import re
import time

HOME = pathlib.Path.home()
MEMORY = HOME / ".claude" / "projects"
STATE = HOME / ".local" / "state" / "rule-inventory"
# skills/rule-inventory/scripts/inventory.py の STAMP と揃える。
STAMP = STATE / "last-done"
NOTIFIED = STATE / "last-notified"
# 同じことを続けて知らせると読み飛ばされるので、間を空ける。
NOTIFY_EVERY_DAYS = 7
INVENTORY_EVERY_DAYS = 30
# skills/rule-inventory/scripts/inventory.py の EXPIRY と揃える。
EXPIRY = re.compile(r"期限[:：]\s*(\d{4}-\d{2}-\d{2})")


def days_since(path, now):
    try:
        return (now - path.stat().st_mtime) / 86400
    except FileNotFoundError:
        return None


def count_memories():
    """メモリのファイルの数と、期限が過ぎた索引の行数を返す。"""
    today = datetime.date.today().isoformat()
    # 索引に載っていないメモリも見直しの対象なので、索引の行ではなくファイルを数える。
    total = sum(p.name != "MEMORY.md" for p in MEMORY.glob("*/memory/**/*.md"))
    expired = 0
    for index in MEMORY.glob("*/memory/MEMORY.md"):
        for line in index.read_text(encoding="utf-8", errors="replace").splitlines():
            m = EXPIRY.search(line)
            # 日付は YYYY-MM-DD なので、文字列の順が日付の順になる。
            expired += bool(m and m.group(1) < today)
    return total, expired


def message(now):
    notified = days_since(NOTIFIED, now)
    if notified is not None and notified < NOTIFY_EVERY_DAYS:
        return None
    total, expired = count_memories()
    reasons = []
    if expired:
        reasons.append(f"{expired} expired")
    done = days_since(STAMP, now)
    if total and done is None:
        reasons.append("never reviewed")
    elif total and done >= INVENTORY_EVERY_DAYS:
        reasons.append(f"last reviewed {int(done)} days ago")
    if not reasons:
        return None
    return f"memory: {total} entries ({', '.join(reasons)}). Run /rule-inventory to review them"


def main():
    try:
        text = message(time.time())
        if text:
            STATE.mkdir(parents=True, exist_ok=True)
            NOTIFIED.touch()
    except Exception as e:  # noqa: BLE001
        # 黙ると、知らせる仕組みが壊れたことに気づけない。
        text = f"rule-inventory-notice failed ({type(e).__name__})"
    if text:
        # systemMessage は利用者に見せる警告で、Claude のコンテキストには入らない。
        print(json.dumps({"systemMessage": text}, ensure_ascii=False))


if __name__ == "__main__":
    main()
