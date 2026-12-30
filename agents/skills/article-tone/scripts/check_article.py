"""記事が article-tone の数えられる規則に合っているかを調べる。

使い方: python3 check_article.py [--kind tech|slide|hobby] <記事.md>
1 行に 1 件、「直す」か「読む」、行番号、規則、内容の順に出す。
「直す」は規則に反している所で、1 件でもあれば終了コードは 1 になる。
「読む」は機械では決められない候補で、終了コードには影響しない。
記事を読めないときの終了コードは 2 である。
"""

import argparse
import re
import sys
from collections import Counter

# scripts/ は丸ごと配布されるので、import で __pycache__ を残さない。
sys.dont_write_bytecode = True

from count_commas import SENTENCE, count

TLDR_MAX_ITEMS = 3
TLDR_MAX_CHARS = 60
MAX_NOTES = 2
MAX_BOLD = 4
MAX_EMOJI = {"tech": 1, "slide": 4, "hobby": 1}
MAX_SHIMASHOU = 2
LONG_SENTENCE = 50
MIN_LINES_FOR_RATIO = 20
MAX_UNKNOWNS = 2
MAX_NEGATIVE_RUN = 2
MAX_NUMBERS_PER_HEADING = 6
MAX_FLAT_LINES = 21
MAX_SAME_NOUN = 2
UNIT_NOUNS = ("ドル", "トークン", "ミリ秒")

FRAME_TITLES = ("TL;DR", "はじめに", "まとめ", "おわりに", "最後に")

HEADING = re.compile(r"(#+)\s+(.*)")
BULLET = re.compile(r"\s*(?:[-*+]|\d+\.)\s+(.*)")
EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf]")
MONEY = re.compile(r"\\*\$\s?\d")
DATE = re.compile(r"\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}(?:\s*日)?|(?<![\d.])\d{1,2}\s*月\s*\d{1,2}\s*日")
SECTION_REFERENCE = re.compile(
    r"(?:[前後上下次別述記]の|この|その|[」』]の|[前後次]|第?\s*\d+\s*)(?:節|章|項)(?![目点])"
)
PLAIN_ENDING = re.compile(r"(?:である|のだ|[^んまい]だ)。")
# 「1 回あたり」の 1 と、製品名の数字は、結論の数字に数えない。範囲は 1 つに数える。
PRODUCT_NUMBER = re.compile(r"[A-Za-z][\w/.-]*\s?\d[\d.]*")
RANGE = re.compile(r"\d[\d,.]*\s*[〜~]\s*(?=\d)")
NUMBER = re.compile(r"\d[\d,.]*(?!\s*[^\s\d、。]{1,8}あたり)")

POLITE_WITHOUT_MARK = re.compile(r"(?:です|ます|でした|ました|ません|でしょう)$")
WARM = re.compile(r"[！？!?…]|ですね|ですよね|こんな感じ")
# 測っていない・確かめていないことの断り。決めていないことの断りは、集める数に入れない。
UNKNOWN = re.compile(
    r"(?:測っ|測定し|計測し|確かめ|確認し|検証し|補正し)て(?:は)?(?:い|お)?(?:ません|らず|ない)"
    r"|(?:測|確かめら|確認でき|測定でき|計測でき|検証でき)(?:れ)?(?:て(?:い)?)?ません"
    r"|分かって(?:い|お)?(?:ません|らず|ない)|分かりません(?!でした)|不明(?:です|な)"
)
UNKNOWNS_TITLE = re.compile(
    r"(?:測|測定|計測|確かめ|確認|検証|分か|わか|試)[ぁ-ん]{0,6}(?:ない|なかった)(?:こと|点|項目|部分)$"
    r"|^(?:未検証|未確認|未測定)(?:の?(?:こと|点|項目|部分))?$"
)
# 文末の否定。「〜ませんか」の誘いは除く。形だけが否定で打ち消していない言い方は NOT_NEGATIVE で除く。
NOT_NEGATIVE = re.compile(
    r"かもしれ(?:ません|ない)|な(?:ければ|くては)(?:なり|いけ)ません|(?:問題|間違い)は?ありません|(?:構い|かまい|すみ)ません"
)
NEGATIVE = re.compile(r"(?:ません(?:でした)?|(?:では|じゃ|てい|れ|でき)ない(?:です)?|なかったです)(?:[。！]|$)")
POINTER = re.compile(r"(?<![一-龠])(?:この|その|これ|それ)(?!ほか|他|まま|後|ため|ぞれ|でも|では|なら|から|まで)")
CONNECTED = re.compile(r"(?:そこで|そのため|ただし|しかし|それでも|また|一方|なので|例えば|たとえば|次に|まず|今は)")
UNDECIDED = re.compile(
    r"決めて(?:いな|いません|おらず)|決まって(?:いな|いません|おらず)|未定|検討中|検討して|調整中|調整して|様子を見|途中です|模索|試して(?:い|お)|お試し|仮の"
)
TLDR_HEDGE = re.compile(r"見積もり|ただし|場合に?よ|を除[きく]|除いて|かもしれ")
TLDR_HEDGE_CANDIDATE = re.compile(r"目安|可能性|一部|およそ|\d\s*[%％]?\s*ほど")
# 「契約 10 件」「予約 3 件」の「約」は、概数の「約」ではない。
ABOUT = re.compile(r"(?<![一-龠])約\s*(?:\d|半)")
PROMISED_COUNT = re.compile(r"(\d+)\s*(?:つ|個|点|選)")
DOCUMENT_TITLE = re.compile(r"^(?:title:|#)\s+(.+)$", re.MULTILINE)
PER_UNIT = re.compile(r"\d[\d,.]*\s*[^\s\d、。]{1,8}あたり")
WORDING = [
    (re.compile(r"(?:^|(?<=。)|(?<=^[-*+] ))ですので"), "「そのため」にする"),
    (re.compile(r"無く"), "「なく」にする"),
    (re.compile(r"(?<![有台])無し(?=[でにの、。]|$)"), "「なし」にする"),
    (re.compile(r"是非(?![をはがにの])"), "「ぜひ」にする"),
    (re.compile(r"(?<![一-龠])要(?:る|り(?:ます|ました|ません)|らない|れば)"), "「必要な」「必要です」にする"),
]
BARE_NUMBER = re.compile(r"[約+-]?\s*\d[\d,.]*$")
UNIT = r"件|円|ドル|回|個|人|行|台|日|時間|分|秒|ミリ秒|倍|万|トークン|文字|字|%|％|[KMGT]?B\b|ms\b"
NUMBER_WITH_UNIT = re.compile(rf"[約+-]?\s*\d[\d,.]*\s*(?:{UNIT})")
HEADER_WITHOUT_UNIT_OK = re.compile(rf"数|番号|順位|年|ID|バージョン|[（(].+[）)]|{UNIT}")
NOT_A_LABEL = {"", "-", "—", "–", "なし"}
SCALES = [{"最低", "低", "中", "高", "最高"}, {"特小", "小", "中", "大", "特大"}]

READ = [
    ("ルール 9 断り", UNDECIDED),
    ("ルール 9 断り", UNKNOWN),
    ("ルール 3 確度", re.compile(r"ようです|(?<![良よ]さ)そうです|かもしれません|かも[。！]")),
    ("ルール 9 請け合い", re.compile(r"おすすめ|オススメ|(?<!で)しよう[！!]|見込み|リスク(?:なし|ゼロ)|ノーリスク")),
    (
        "ルール 8 疑問の節",
        re.compile(r"(?<![ほな])か(?:が|を|は|も)(?![らなしま？?！!…。]|.{0,10}(?:確かめ|決め|検討))"),
    ),
    (
        "ルール 8 疑問の節",
        re.compile(r"(?:なぜ|どう|何[がを]|誰が|いつ|どこ)[^。、]{0,20}か(?=\s*(?:$|[:：]|\*\*|分から|分かり))"),
    ),
    ("ルール 8 量の書き方", re.compile(r"(?<![\w.`])\d[\d.]*\s?[KMkm](?![\w])")),
    ("ルール 9 報告", re.compile(r"という\s*(?:報告|Issue|話|声)")),
    ("ルール 9 バージョン", re.compile(r"(?<![\w.])v?\d+\.\d+\.\d+(?![\w.])")),
    ("ルール 8 並びの切れ目", re.compile(r"・(?![^。]*と、)[^、。]*と[^、。]*と")),
    ("ルール 8 「は」の並び", re.compile(r"は[^、。はＡ-ｚ]{1,6}は(?![じずめなたいっ])")),
]


def body_lines(text):
    """本文の行を、元の行番号と一緒に返す。

    frontmatter・HTML コメント・コードの中身は空にし、インラインコードと URL は除く。
    """
    blank = lambda found: "\n" * found[0].count("\n")
    text = re.sub(r"\A---\n.*?\n---(?=\n)", blank, text, flags=re.DOTALL)
    text = re.sub(r"^<!--.*?-->", blank, text, flags=re.DOTALL | re.MULTILINE)
    lines, fence = [], None
    for number, raw in enumerate(text.split("\n"), 1):
        mark = re.match(r"\s*(`{3,}|~{3,})(.*)", raw)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = None
            lines.append((number, "", raw))
            continue
        if mark:
            fence = mark[1]
            lines.append((number, "", raw))
            continue
        clean = re.sub(r"`[^`]*`", "", raw)
        clean = re.sub(r"\]\([^)]*\)", "]", clean)
        clean = re.sub(r"https?://\S+", "", clean)
        lines.append((number, clean, raw))
    return lines


def sections(lines):
    """見出しごとの (行番号, 見出し, 中の行) を、記事の順に返す。中の行には下の階層の行も入る。"""
    found, opened = [], []
    for number, clean, raw in lines:
        heading = HEADING.match(clean)
        if heading:
            level = len(heading[1])
            opened = [(depth, content) for depth, content in opened if depth < level]
            content = []
            found.append((number, heading[2].strip(), content))
            opened.append((level, content))
        else:
            for _, content in opened:
                content.append((number, clean, raw))
    return found


def lines_under(parts, *titles):
    return {n for _, title, content in parts if title in titles for n, _, _ in content}


def is_prose(clean):
    return bool(clean.strip()) and not re.match(r"\s*([|#!>-]|\*(?!\*)|\d+\.|:::|<)", clean)


def check(text, kind="tech"):
    """(重さ, 行番号, 規則, 内容) の一覧を返す。重さは「直す」か「読む」。"""
    out = []

    def fix(number, rule, message):
        out.append(("直す", number, rule, message))

    def read(number, rule, message):
        out.append(("読む", number, rule, message))

    lines = body_lines(text)
    parts = sections(lines)
    prose = [(n, c.strip()) for n, c, _ in lines if is_prose(c)]

    for number, clean, raw in lines:
        if not clean.strip():
            continue
        if MONEY.search(clean):
            fix(number, "ルール 6 金額", "$ を使わず「12 ドル」と書く")
        if SECTION_REFERENCE.search(clean):
            fix(number, "ルール 8 節で指す", SECTION_REFERENCE.search(clean)[0])
        for date in DATE.finditer(clean):
            if "時点" not in clean[date.end() : date.end() + 4]:
                read(number, "ルール 9 日付", date[0])
        for rule, pattern in READ:
            if pattern.search(clean):
                read(number, rule, raw.strip())

    for number, clean, _ in lines:
        if not clean.lstrip().startswith(">"):
            for pattern, message in WORDING:
                for word in pattern.finditer(clean.strip()):
                    fix(number, "ルール 6・8 表記", f"{word[0]} → {message}")
    check_tables(lines, fix, read)

    for number, clean in prose:
        for sentence in SENTENCE.findall(clean):
            for noun, times in Counter(re.findall(r"[一-龠]{2,}|[ァ-ヴー]{2,}", sentence)).items():
                if times > MAX_SAME_NOUN and noun not in UNIT_NOUNS:
                    read(number, "ルール 8 同じ名詞", f"「{noun}」が 1 文に {times} 回: {sentence}")
        if len(SENTENCE.findall(clean)) >= 3:
            fix(number, "ルール 2 改行", "3 文以上が 1 行に続いている")

    notes = [n for n, c, _ in lines if re.match(r"\s*:::note", c)]
    if len(notes) > MAX_NOTES:
        fix(notes[MAX_NOTES], "ルール 5 注記", f"{len(notes)} 個ある（{MAX_NOTES} 個まで）")
    for number in notes:
        read(number, "ルール 5 注記", "種類と、注記に入れてよい中身か")
    for number, clean, _ in lines:
        if "<details" in clean:
            read(number, "ルール 5 折りたたみ", "コード・ログ・設定だけか")

    bold = [n for n, c in prose for _ in re.findall(r"\*\*[^*]+\*\*", c)]
    if len(bold) > MAX_BOLD:
        fix(bold[MAX_BOLD], "ルール 5 太字", f"{len(bold)} か所ある（{MAX_BOLD} か所まで）")
    emoji = [n for n, c, _ in lines if not c.strip().startswith("|") for _ in EMOJI.findall(c)]
    if len(emoji) > MAX_EMOJI[kind]:
        fix(emoji[MAX_EMOJI[kind]], "ルール 5 絵文字", f"{len(emoji)} 個ある")

    for number, title, _ in parts:
        if EMOJI.search(title):
            fix(number, "ルール 5 絵文字", "見出しに付いている")
        if title not in FRAME_TITLES and re.search(
            r"[？?]$|(?:に|から|まで|ので)$|^(?:なぜ|どう|何|どこ|いつ).*か$", title
        ):
            fix(number, "ルール 6 見出し", f"問いか言いさし: {title}")

    for number, clean, raw in lines:
        if re.match(r"\s*```\w+\s*$", raw):
            read(number, "ルール 6 ファイル名", "ファイルのコードなら名前を付ける")

    check_negative_run(lines, fix, read)

    if kind == "hobby":
        return sorted(out, key=lambda item: item[1])

    for number, clean in prose:
        if PLAIN_ENDING.search(clean):
            fix(number, "ルール 2 常体", clean)
    shimashou = [n for n, c in prose for _ in re.findall("ましょう", c)]
    if len(shimashou) > MAX_SHIMASHOU:
        fix(shimashou[MAX_SHIMASHOU], "ルール 2 しましょう", f"{len(shimashou)} 回ある")

    check_openings(parts, kind, tldr_limit(text), fix, read)
    if kind == "tech":
        framed = lines_under(parts, "はじめに", "おわりに", "最後に")
        for number, clean in prose:
            if EMOJI.search(clean) and number not in framed:
                read(number, "ルール 5 絵文字", "説明の文に付いている")
        check_presence(parts, prose, fix)
        check_amounts(prose, read)
        check_ratios(text, prose, fix, read)
        check_marks(lines, fix)
        check_flat_run(prose, read)
        check_neighbors(lines, read)
        check_unknowns(parts, fix)
        check_number_density(lines, read)
    return sorted(out, key=lambda item: item[1])


def tldr_limit(text):
    """TL;DR の項目の上限。タイトルが 4 以上の数を約束していれば、その数まで書ける。"""
    title = DOCUMENT_TITLE.search(text)
    promised = PROMISED_COUNT.search(title[1]) if title else None
    return max(TLDR_MAX_ITEMS, int(promised[1])) if promised else TLDR_MAX_ITEMS


def check_openings(parts, kind, max_items, fix, read):
    """TL;DR・はじめに・まとめ・おわりにの型を見る。"""
    for number, title, content in parts:
        bullets = [(n, BULLET.match(c)[1].strip()) for n, c, _ in content if BULLET.match(c) and c[0] != " "]
        joined = "\n".join(c for _, c, _ in content)
        if title == "TL;DR":
            if len(bullets) > max_items:
                fix(number, "ルール 1 TL;DR", f"{len(bullets)} 項目ある（{max_items} 個まで）")
            for n, item in bullets:
                size = len(re.sub(r"\s", "", item))
                if size > TLDR_MAX_CHARS:
                    fix(n, "ルール 1 TL;DR", f"{size} 字ある（40 字が目安、60 字まで）")
                if re.search(r"。.", item):
                    fix(n, "ルール 1 TL;DR", "2 文以上ある")
                if re.search(r"[（(]", item):
                    fix(n, "ルール 1 TL;DR", "括弧書きがある")
                hedge = TLDR_HEDGE.search(item) or UNDECIDED.search(item) or UNKNOWN.search(item)
                if hedge:
                    fix(n, "ルール 1 TL;DR", f"保険の文言がある: {hedge[0]}")
                elif TLDR_HEDGE_CANDIDATE.search(item):
                    read(n, "ルール 1 TL;DR", f"保険の文言か: {TLDR_HEDGE_CANDIDATE.search(item)[0]}")
                if ABOUT.search(item):
                    fix(n, "ルール 1 TL;DR", "数字に「約」が付いている")
                numbers = len(NUMBER.findall(RANGE.sub("", PRODUCT_NUMBER.sub("", item))))
                if numbers > 1:
                    read(n, "ルール 1 TL;DR", f"数字が {numbers} つある（効果の数字は 1 つまで）")
            if bullets:
                read(
                    number,
                    "ルール 1 TL;DR",
                    "文末: " + " / ".join(re.sub(r"（[^）]*）$", "", i)[-6:] for _, i in bullets),
                )
        elif title == "はじめに" and not re.search(r"[？?]|ですよね", joined):
            if re.search(r"この(?:記事|スライド)|今回|本記事|紹介|まとめ", joined):
                read(number, "ルール 1 はじめに", "読者への問いかけが無い")
            else:
                fix(number, "ルール 1 はじめに", "読者への問いかけも、扱う範囲も無い")
        elif title == "まとめ" and kind == "tech":
            if bullets:
                fix(bullets[0][0], "ルール 1 まとめ", "箇条書きがある")
            for n, clean, _ in content:
                if is_prose(clean) and re.search(r"\d", clean):
                    read(n, "ルール 1 まとめ", "数字がある。本文の結果の言い直しなら消す")
        elif title in ("おわりに", "最後に") and "ありがとうございま" not in joined:
            fix(number, "ルール 1 おわりに", "お礼が無い")


def check_presence(parts, prose, fix):
    """はじめにとおわりにがあるかを見る。書きかけの断片には当てない。"""
    if len(prose) < MIN_LINES_FOR_RATIO:
        return
    titles = {title for _, title, _ in parts}
    if "はじめに" not in titles:
        fix(1, "ルール 1 はじめに", "見出しが無い")
    if not titles & {"おわりに", "最後に"}:
        fix(1, "ルール 1 おわりに", "見出しが無い")


def check_amounts(prose, read):
    """地の文の 1 万以上の量が、「万」と桁区切りの両方で書かれていないかを見る。括弧の中の元の件数は除く。"""
    plain = [(n, re.sub(r"（[^）]*）", "", c)) for n, c in prose]
    if not any(re.search(r"\d\s*万", c) for _, c in plain):
        return
    for number, clean in plain:
        for amount in re.findall(r"(?<![\d.,])(?:\d{2,3},\d{3}|\d{1,3}(?:,\d{3}){2,})|(?<![\d.,])\d{5,}", clean):
            read(number, "ルール 8 量の書き方", f"「{amount}」とほかの所の「万」が混ざっている")


def check_tables(lines, fix, read):
    """表の列ごとに、単位の抜けと段階の語の混ざりを見る。"""
    table = []
    for number, clean, _ in [*lines, (0, "", "")]:
        if clean.strip().startswith("|"):
            table.append((number, [cell.strip() for cell in clean.strip().strip("|").split("|")]))
            continue
        headers, rows = (table[0][1] if table else []), table[2:]
        table = []
        for header, column in zip(headers, zip(*(cells for _, cells in rows))):
            if (
                len(column) > 1
                and all(BARE_NUMBER.match(c) for c in column)
                and not HEADER_WITHOUT_UNIT_OK.search(header)
            ):
                read(rows[0][0], "ルール 6 表の単位", f"「{header}」の列と見出しのどちらにも単位が無い")
            if any(NUMBER_WITH_UNIT.match(cell) for cell in column):
                for (n, _), cell in zip(rows, column):
                    if BARE_NUMBER.match(cell):
                        fix(n, "ルール 6 表の単位", f"「{cell}」に、同じ列のほかのセルと同じ単位を付ける")
            labels = set(column) - NOT_A_LABEL
            for scale in SCALES:
                if len(labels & scale) >= 2 and labels - scale:
                    other = "・".join(sorted(labels - scale))
                    read(rows[0][0], "ルール 6 段階の語", f"ほかの段階と違う尺度の語: {other}")


def check_marks(lines, fix):
    """「です」「ます」で終わるのに記号の無い地の文を見る。:::note の中は除く。"""
    in_note = False
    for number, clean, _ in lines:
        line = clean.strip()
        if line.startswith(":::"):
            in_note = line != ":::"
        elif not in_note and is_prose(clean) and POLITE_WITHOUT_MARK.search(line):
            fix(number, "ルール 2 句点", f"「。」が無い: {line[-20:]}")


def check_flat_run(prose, read):
    """話し言葉の行が 1 つも無いまま続く、いちばん長い所を見る。"""
    run = []
    for number, clean in [*prose, (0, "！")]:
        if not WARM.search(clean):
            run.append(number)
            continue
        if len(run) > MAX_FLAT_LINES:
            read(run[0], "ルール 2 報告調", f"L{run[0]}〜L{run[-1]} の {len(run)} 行に話し言葉が無い")
        run = []


def check_neighbors(lines, read):
    """同じ段落で隣り合う 2 文の、同じ文末と、指す語の重なりを見る。"""
    previous = None
    for number, clean, _ in lines:
        if not is_prose(clean):
            previous = None
            continue
        for sentence in (s.strip() for s in SENTENCE.findall(clean.strip())):
            before = previous or ""
            if before.endswith("ます。") and sentence.endswith("ます。") and not CONNECTED.match(sentence):
                read(number, "ルール 8 同じ文末", f"理由と結果なら 1 文にする: {before}{sentence}")
            here = len(POINTER.findall(sentence))
            if here and here + len(POINTER.findall(before)) >= 2:
                read(number, "ルール 8 指す語", f"「この」「その」が重なる: {before}{sentence}")
            previous = sentence


def check_negative_run(lines, fix, read):
    """否定で終わる文が続く所を見る。段落や箇条書きの項目をまたいでも、続けて読まれるので 1 続きに数える。"""
    run = []

    def close():
        if len(run) >= MAX_NEGATIVE_RUN:
            report = fix if len(run) > MAX_NEGATIVE_RUN else read
            report(run[0], "ルール 9 否定の続き", f"L{run[0]}〜L{run[-1]} に否定の文が {len(run)} つ続く")
        run.clear()

    for number, clean, _ in lines:
        line = clean.strip()
        if not line:
            continue
        item = BULLET.match(clean)
        if not item and not is_prose(clean):
            close()
            continue
        # 箇条書きの項目は「。」で終わらないことがあるので、残りも 1 文として見る。
        for sentence in re.findall(r"[^。！？]+[。！？]?", item[1] if item else line):
            if NEGATIVE.search(sentence.strip()) and not NOT_NEGATIVE.search(sentence):
                run.append(number)
            else:
                close()
    close()


def check_number_density(lines, read):
    """1 つの見出しの地の文に、量の数字が多すぎないかを見る。下の階層の見出しは別に数える。"""
    number, title, amounts = 1, "", []
    for n, clean, _ in [*lines, (0, "# ", "")]:
        heading = HEADING.match(clean) or clean == "# "
        if not heading:
            if is_prose(clean):
                amounts += NUMBER_WITH_UNIT.findall(PER_UNIT.sub("", clean))
            continue
        if len(amounts) > MAX_NUMBERS_PER_HEADING:
            found = "、".join(a.strip() for a in amounts)
            read(number, "話の筋 数字の数", f"「{title}」に {len(amounts)} 個ある（{found}）。筋に効くものだけ残す")
        repeated = [
            a
            for a, times in Counter(re.sub(r"[約\s]", "", a) for a in amounts if re.search("[%％]", a)).items()
            if times > 1
        ]
        if repeated:
            read(number, "話の筋 数字の繰り返し", f"「{title}」に同じ割合が 2 回以上ある: {'、'.join(repeated)}")
        number, title, amounts = n, clean.lstrip("# ").strip(), []


def check_unknowns(parts, fix):
    """測っていない・確かめていないことの断りの、数と置き場所を見る。"""
    for number, title, _ in parts:
        if UNKNOWNS_TITLE.search(title):
            fix(number, "ルール 9 断り", f"断りを集めた見出し: {title}")
    found = sorted(
        {
            n
            for _, _, content in parts
            for n, clean, _ in content
            if UNKNOWN.search(clean) and not clean.lstrip().startswith(">")
        }
    )
    summary = lines_under(parts, "まとめ")
    for number in found:
        if number in summary:
            fix(number, "ルール 9 断り", "まとめに断りがある")
    if len(found) > MAX_UNKNOWNS:
        where = "、".join(f"L{n}" for n in found)
        fix(
            found[0],
            "ルール 9 断りの数",
            f"{len(found)} か所ある（{where}）。{MAX_UNKNOWNS} か所まで。測るか、消すか、結論を狭める",
        )


def check_ratios(text, prose, fix, read):
    """行末の記号と読点の割合を見る。"""
    if len(prose) < MIN_LINES_FOR_RATIO:
        return
    ends = [c[-1] for _, c in prose]
    for mark, limit in (("。", 90), ("！", 30)):
        ratio = 100 * ends.count(mark) / len(ends)
        if ratio > limit:
            fix(1, "ルール 2 行末", f"「{mark}」が {ratio:.0f}%（{limit}% まで）")
    total, without = count(text)
    if not total:
        return
    ratio = 100 * without / total
    if ratio < 50:
        fix(1, "ルール 8 読点", f"読点の無い文が {ratio:.0f}%（50% 以上）")
    elif ratio > 80:
        for number, clean in prose:
            for sentence in SENTENCE.findall(clean):
                if "、" not in sentence and len(sentence) > LONG_SENTENCE:
                    read(number, "ルール 8 読点", f"{len(sentence)} 字で切れ目が無い: {sentence}")


def main(argv):
    parser = argparse.ArgumentParser(description="article-tone の数えられる規則を調べる")
    parser.add_argument("--kind", choices=sorted(MAX_EMOJI), default="tech")
    parser.add_argument("article")
    args = parser.parse_args(argv)
    try:
        with open(args.article, encoding="utf-8") as f:
            text = f.read()
    except OSError as error:
        parser.error(str(error))
    found = check(text, args.kind)
    for level, number, rule, message in found:
        print(f"{level} L{number} {rule}: {message}")
    fixes = sum(1 for item in found if item[0] == "直す")
    print(f"直す {fixes} 件、読む {len(found) - fixes} 件")
    return 1 if fixes else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
