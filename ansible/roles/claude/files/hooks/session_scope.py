"""セッションの担当（自分で作った PR と Issue、着手の目印を付けた Issue、ユーザーが名指ししたもの）を会話記録から拾う。

コマンドとして流すと、今の状態を付けた一覧を出す。会話記録は要約の後も消えないので、要約の前の分も入る。

    python3 ~/.claude/hooks/session_scope.py [--all] [<セッションの ID>]

ID を省くと CLAUDE_CODE_SESSION_ID を使う。--all は、マージ済みと閉じたものも並べる。

orchestrate-slots-guard.py と orchestrate-scope-guard.py は、このファイルを import して同じ一覧で判断する。

拾うのはメインの会話だけで、subagent の会話、貼り付けた文、通知、ほかのセッションの発言は数えない。バックグラウンドで
流したコマンドの結果は会話記録に残らないので、それで作ったものは拾えない。

PR と Issue は「owner/repo#番号」で持つ。番号だけの言い方は、直前の応答か問いに出てくるもの、自分の担当、作業中の
リポジトリの順に当てて読む。リポジトリの分からない番号をそのまま持つと、別のリポジトリの同じ番号まで担当に見える。持ち主の分からないものは
「repo#番号」で持ち、分かっている部分だけで照らし合わせる。GitHub の PR と Issue は番号を共有するので、種類は分けない。
"""

import argparse
import collections
import functools
import glob
import importlib.util
import itertools
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unicodedata

# フックは ~/.claude/hooks から動く。そこに __pycache__ を作らない。
sys.dont_write_bytecode = True

# Linux の /tmp はほかのユーザーと共有なので、uid を名前に入れ、自分だけが読み書きできるようにする。
STATE_DIR = os.path.join(tempfile.gettempdir(), f"claude-session-scope-{os.getuid()}")
# フックの timeout（10 秒）の中で、会話記録を読む時間を残す。
GH_TIMEOUT = 5
# 1 回の GraphQL に入れる数。多いと GH_TIMEOUT の中で返らない。
GH_BATCH = 100
MAX_REPLY = 20000
MAX_MENTIONED = 20

NAME = r"[A-Za-z0-9_.-]+"
URL = re.compile(rf"https?://github\.com/({NAME})/({NAME})/(?:pull|issues)/(\d+)")
# \w は日本語の文字にも当たるので、「残りの#2」を落とさないよう英数字だけを並べる。
REF = re.compile(
    rf"https?://github\.com/(?P<uo>{NAME})/(?P<ur>{NAME})/(?:pull|issues)/(?P<un>\d+)"
    rf"|(?<![A-Za-z0-9_./-])(?:(?P<o>[A-Za-z0-9-]+)/)?(?P<r>{NAME})#(?P<n>\d+)"
    r"|(?<![A-Za-z0-9_&/])#(?P<b>\d+)"
)
# 「87 を PR まで」の 87。数（「2 本」「5 から 24 に変えて」）、日付、時刻、バージョンの一部は除く。
BARE = re.compile(
    r"(?:(?<![A-Za-z0-9_.#/:@~-])|(?<=PR)|(?<=Issue))(\d{1,6})(?![A-Za-z0-9_%:/.-])"
    r"(?!\s*(?:本|件|つ|個|点|回|分|秒|時|日|月|年|週|人|台|行|字|か所|箇所|ヶ所|割|倍|円|列|章|節|番目|種|通り|ページ|以|未満|位|度|から|に(?:変|増|減|上げ|下げ|し[てた]|する)))"
)
# 応答の中の「PR 24」。応答には数が多く出るので、番号だけでは読まない。
NUMBERED = re.compile(r"(?:PR|Issue) ?(\d{1,6})(?![A-Za-z0-9_.-])")
# gh の create は作ったものの URL だけを行の終わりに出す。案内や JSON の中の URL は行の途中にある。
CREATED_URL = re.compile(
    rf"(?:^|\s)(https://github\.com/{NAME}/{NAME}/(?:pull|issues)/\d+)\s*$",
    re.MULTILINE,
)

# 名指しが、頼むのではなく止めるものであるときの言い方。
PROHIBIT = re.compile(
    r"[うくぐすつぶむるん]な(?=$|[。！!、,\s」]|よ)|ないで|しない(?=$|[。！!、,\s」]|方針|こと|よう)|なくて(?:も)?(?:いい|よい|[いよ])"
    r"|やめ(?:て|ろ|と|る(?!か))|待って(?!から|い|る)|後回し|(?:後|あと)で(?=$|[。！!、,\s」]|いい|やる)"
    r"|関係(?:の)?[な無][いく]|不要|[い要]らない|対象外"
)
TAIL = r"(?:だ|です|でしょ|から|ので|よ|ね|な|ください|くれ|って|[。！!\s」])*$"
PROHIBITED = re.compile(
    rf"(?:{PROHIBIT.pattern}|禁止|(?:いけ|なら)ない|だめ|ダメ|保留|見送り?|ストップ|止めて(?!い)){TAIL}"
)
# 作業をしないのがなぜかだけを言って、止める言い方。頼む言い方が同じ部分にあれば、そちらを採る。
NOT_YOURS = re.compile(
    r"担当(?:じゃ|では)ない|担当外|頼(?:んで|まれて)(?:い)?ない|(?:別|ほか|他)の?(?:セッション|人|担当)|(?:俺|私|わたし|僕|自分|こっち|こちら)[がで]"
)
REQUESTED = re.compile(
    r"(?:(?<!やめ)(?<!待っ)(?<!止め)(?<![さて])(?<!され)(?<!なっ)(?<!あっ)(?<!とし)(?:て|(?<=[んい])で)(?:ください|くれ|ほしい|おいて|いい|よい)?"
    r"|しろ|せよ|やれ|(?<!や)[めけせれげべえ]ろ|(?<!でも)(?<!もう)いい|OK|お願い(?:します)?|頼む|よろしく|まで|先に|したい|しよう|ましょう"
    r"|(?:承認|許可)(?:する|します)?|(?:マージ|着手|クローズ|対応|修正|レビュー|実装|対処|再開|続き)で?)" + TAIL
)
# 「24 を直す」のような言い切り。「24 は俺が直す」は頼みではない。
DECLARED = re.compile(
    r"(?:(?:マージ|着手|クローズ|対応|修正|レビュー|実装|更新|再開|追加|削除)する"
    r"|直す|進める|やる|閉じる|作る|始める|出す|続ける|片付ける)[。！!\s」]*$"
)
# 読むだけの頼み。書き換えることは頼んでいない。
LOOK = re.compile(rf"(?:見(?:せ)?|教え|調べ|確認し|確かめ|説明し|読ん)[てで]{TAIL}")
WHY = re.compile(r"なんで(?!も)|なぜ|どうして(?!も)")
CLOSING = re.compile("マージ|merge|クローズ|close|閉じ", re.IGNORECASE)
# 発言を、頼みや禁止が 1 つずつ入る部分に分ける所。
BREAK = re.compile(
    r"[、,]|(?<=[よねて])\s+(?!いい|よい|くだ|ほし)|(?<=やめて)|(?<=ないで)(?!くれ|くださ|もらえ|いただけ|ほし|おい|[ねよ])|(?<=[るすん]な)(?![らのど])"
    r"|(?:(?<=て)|(?<=てから))(?=\s*(?:(?:[A-Za-z0-9_./-]*#|PR ?|Issue ?)?\d|https?://))"
)
# 動詞の前に付く、理由や条件の節の終わり。
CLAUSE = re.compile("から|ので|たら|なら|れば|前に|後に")
# 番号だけでも、対象だと分かる言い方。
ACTED = re.compile(r"\s*[をはも]?\s*(?:マージ|クローズ|閉じ|直|進め|着手|やって|見て|PR ?まで)")
# 「30 をマージしてブランチは消さないで」の前半のような、止める言い方の前にある頼み。
DONE_FIRST = re.compile(r"(?:マージ|着手|クローズ|閉じ|直し|進め)(?:し)?て(?=.+[はをも])")
# 問いの形をした頼み。
ASKED_TO = re.compile(r"くれ(?:る|ない|ます|ません)|もらえ|いただけ|お願いでき")
# 番号を書かずに、直前の問いが並べたものを選ぶ言い方。「D, A, B をやって」のような記号の答えも入る。
PICK = re.compile(
    r"\d+\s*(?:本|件|つ|点|個)|両方|全部|すべて|全て|どっちも|どちらも|[A-Z]\d?"
    r"|^\s*(?:はい|うん|ええ|OK|お願い|おねがい|それで|いいよ|いいです|どうぞ|頼む|頼みます|やって|着手して|マージして)"
)
# 選ぶ言葉だけでできた発言。「テストを 3 件足して」のように、ほかの頼みに数や「全部」が混ざったものは選んだことにならない。
PICK_ONLY = re.compile(
    r"(?:\d+\s*(?:本|件|つ|点|個)|[A-Z]\d?(?![A-Za-z])|両方|全部|すべて|全て|どっちも|どちらも|はい|うん|ええ|どうぞ|OK|お願い(?:します)?|おねがい(?:します)?|頼(?:む|みます)|PR ?まで|それ|その|これ|で"
    r"|いい(?:です)?|よろしく|了解|順に|まとめて|マージ|着手|クローズ|閉じ|進め|やっ|する|して?|て|る|ください|と|も|を|は|よ|ね|[\s、,・。！!])+"
)
# 選択肢のうち、選んでも対象を頼んだことにならないもの。Issue の題にも同じ語が出るので、文末で見る。
DECLINE = re.compile(
    r"(?:やめ(?:る|て|ておく)|しない|足さない|立てない|待つ|待って|決めない|見送る?|保留(?:にする)?|残す|断る|あとで|後で|そのまま(?:にする)?)"
    r"[。\s]*$|^\s*自分で"
)
DECLINED_ROW = re.compile(
    r"[はを:：\s]*(?:まだ|今は)?\s*(?:(?:マージ|着手|クローズ)(?:は|を)?)?\s*(?:しない|待つ|見送る?|やめる|保留(?:にする)?|あとで|後で|残す|断る)[。\s]*"
)
# 返事待ちの作業、次の作業、進み具合を尋ねる言い方。返事待ちの話なので、答えの後に問いを続けてよい。
NEXT_WORK = re.compile(
    r"(?:[他外]|ほか)に(?:も|は)?[^。？?\n]*(?:やる|やれ|でき)|(?:次|あと)(?:に|は|の)?(?:何|なに|どう|やる|する|[？?])"
    r"|(?:判断|確認|承認|返事|回答|答え)待ち|未回答|(?:確認|判断|決め|答え)(?:すれば|れば|する|る)?(?:こと|もの|の|いい)"
    r"|(?:マージ|着手)できる(?:もの|やつ|の)|進められる|止まって|進捗|状況|^\s*(?:完了|終わった|どう|(?:いま|今)?どのくらい)[？?]"
)
# ユーザーが質問か相談をしているときの言い方。
QUESTIONING = re.compile(
    r"[？?]\s*$|(?:です|ます|ません|でしょう)か[。\s]*$|(?:かな|っけ|どういうこと)[。\s]*$|教えて|説明して|"
    + WHY.pattern
)
# 発言が、直前の問いを断る言葉だけでできているときの形。「ログの行は残す」のような別の頼みは、断りに数えない。
# 「後で」「待って」は対象が決まらないので、断りではなく未回答として扱う。
DECLINE_ONLY = re.compile(
    r"(?:(?:いや|いえ|ううん|まだ|今回?は|それは|どっちも|どちらも|両方|全部|やっぱり?|とりあえず|一旦|いったん)[\s、,]*)*"
    r"(?:(?:マージ|着手|クローズ|PR)\s*[はをも]?\s*)?(?:し(?:ない|なくて)|やめ(?:る|て|とく|ておく|ときます)?|待つ|見送(?:る|り)?|保留"
    r"|決めない|断る|不要|[い要]らない|そのまま|残す|足さない|立てない)(?:で|に)?(?:する|して)?(?:おいて|おく|ください|いい|よ|ね|です|ます)*"
    r"[。！!\s]*|自分で[^。\n]{0,12}"
)
UNDECIDED = re.compile(r"^\s*(?:ちょっと|少し|まだ)?\s*(?:待って|(?:後|あと)(?:で|回し))")
# バックログを回すよう言う言い方。
BACKLOG = re.compile(
    r"(?:バックログ|(?:開いている|残りの|[ほ他]か?の)\s*(?:Issue|課題)|Issue\s*を.*(?:全部|すべて|順)).*"
    r"(?:回し|進め|着手|消化|片付|全部|すべて|続け|やって)",
    re.IGNORECASE,
)
PAUSE = re.compile(
    r"(?:今日は|いったん|一旦)?ここまで(?:で|に|。|$)|(?:作業を?|全部|いったん|一旦|^\s*)(?:止め|ストップ|中断)"
)
# 「聞いて」は、返事待ちの問いを出すよう促す言い方。「もう聞いてくれなくていい」「聞いてよく分かった」は除く。
GO_AHEAD = re.compile(
    r"着手|取りかか|進め|続け|再開|(?:聞|(?<![ぁ-ん一-龥])き)いて(?:くだ|くれ(?!なく)|ほしい|[よね](?!く)|[\s。！!]|$)"
)
ORDER = re.compile("着手|取りかか|進め|PR ?まで|直して|やって")
# ユーザーが始めた作業の残りを尋ねるときの言い方。
LEFTOVERS = re.compile(
    "途中|残って|残してな|残り[はをのあ]|残件|放置|中途半端|どうなっ[たて]|やり残|やりかけ|終わって(?:い)?ない|忘れて(?:な|る|い)|未マージ"
)
COMMAND = re.compile(r"^\s*(?:<command-message>[^<]*</command-message>\s*)?<command-name>/?orchestrate</command-name>")
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
# 貼り付けと通知はタグで囲まれ、ほかのセッションの発言はタグか PEER の書き出しで届く。
OPEN_TAG = re.compile(r"<([a-z][\w-]*)\b[^>]*>")
# タグの無い大きな貼り付けで時間切れにならないよう、発言は頭と終わりのこの長さだけを読む。
MAX_WORDS = 10000
PEER = "Another Claude session sent a message"
# 状況のコメントの状態のうち、今は動かせないもの。書式は orchestrate の「状況を Issue に書く」が決める。
WAITING = re.compile("待ち|待って|済|手放|止|完了|保留|未回答|中断|無い")

# gh の値を取らないオプション。ここに無いものは、次の語を値として読み飛ばす。
FLAGS = {
    ("pr", "merge"): "--admin --auto -d --delete-branch --disable-auto -m --merge -r --rebase -s --squash",
    ("pr", "close"): "-d --delete-branch",
    ("pr", "ready"): "--undo",
    ("pr", "review"): "-a --approve -c --comment -r --request-changes",
    ("pr", "update-branch"): "--rebase",
    ("pr", "edit"): "--remove-milestone",
    ("issue", "edit"): "--remove-milestone --remove-parent --remove-type",
    ("issue", "delete"): "--yes",
    ("pr", "comment"): "--edit-last --delete-last --create-if-none -e --editor -w --web --yes",
    ("issue", "comment"): "--edit-last --delete-last --create-if-none -e --editor -w --web --yes",
}
READ_ONLY = {"view", "list", "status", "checks", "diff", "checkout", "develop", "create", "new"}
API_PATH = re.compile(r"^(?:https://api\.github\.com)?/?repos/([^/]+)/([^/]+)/(?:issues|pulls)/([^/?]+)(/[^?]*)?")
# 対象を node の ID で渡すので、どの PR や Issue かが決まらない mutation。
MUTATION = re.compile(
    r"\b(?:mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest|closePullRequest|closeIssue)\b"
)
# gh を引数の文字列として持つだけのコマンド。
MENTIONS = {"echo", "printf", "grep", "egrep", "rg", "ag", "git", "which", "type", "sed", "awk"}


# ---- 番号の読み方 ----


def make_ref(owner, repo, number):
    return f"{owner + '/' if owner and repo else ''}{repo or ''}#{int(number)}"


def split_ref(ref):
    path, number = ref.rsplit("#", 1)
    owner, _, repo = path.rpartition("/")
    return owner.lower(), repo.lower(), number


def url_ref(url):
    owner, repo, number = URL.search(url).groups()
    return make_ref(owner, repo, number)


def ref_url(ref):
    """GitHub に聞ける形。リポジトリの分からない番号は聞けないので None。"""
    path, number = ref.rsplit("#", 1)
    return f"https://github.com/{path}/issues/{number}" if "/" in path else None


def same(a, b):
    """分かっている部分が食い違わなければ、同じものとみなす。リポジトリは「some-app」を「app」や「some」と縮めた言い方も通す。"""
    (owner_a, repo_a, number_a), (owner_b, repo_b, number_b) = split_ref(a), split_ref(b)
    if number_a != number_b or (owner_a and owner_b and owner_a != owner_b):
        return False
    if not repo_a or not repo_b or repo_a == repo_b:
        return True
    short, long = sorted((repo_a, repo_b), key=len)
    # 持ち主まで書いたものどうしは、縮めた言い方ではない。
    return not (owner_a and owner_b) and (long.endswith("-" + short) or long.startswith(short + "-"))


def known(ref, refs):
    return any(same(ref, r) for r in refs)


def match_ref(m):
    g = m.groupdict()
    # 「PR#2」の PR はリポジトリの名前ではない。
    repo = None if g["r"] in ("PR", "Issue") else g["ur"] or g["r"]
    return make_ref(g["uo"] or g["o"], repo, g["un"] or g["n"] or g["b"])


@functools.lru_cache(maxsize=64)
def find_refs(text):
    """URL、「repo#番号」「#番号」で書かれたもの。"""
    return tuple(dict.fromkeys(match_ref(m) for m in REF.finditer(text)))


def resolve_number(number, context):
    """番号だけの言い方を、直前の応答に出てくるもので「repo#番号」に直す。箇条書きの番号なら、その行のものを指す。"""
    refs = [r for r in find_refs(context) if not r.startswith("#")]
    hits = [r for r in refs if r.rsplit("#", 1)[1] == str(int(number))]
    if not hits:
        item = re.compile(rf"^[\s|*-]*{int(number)}(?:[.)．）:：]|\s*\|)")
        hits = [r for line in context.splitlines() if item.match(line) for r in find_refs(line)]
    return hits or [make_ref(None, None, number)]


def normal(text):
    """全角の数字と記号を直し、Markdown のリンクを URL にする。"""
    return re.sub(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", r" \2 ", unicodedata.normalize("NFKC", text))


def mentions(text, context="", bare=True):
    """normal を通した文の中の PR と Issue の、(始まり, 終わり, 対象のリスト)。

    bare なら、番号だけの言い方も読む。"known" なら、そのうち context に出てくるものだけを読む。問いの文には、
    「Node 22 に進めますか？」のような、PR でも Issue でもない数も出る。
    """
    found = []
    for m in REF.finditer(text):
        ref = match_ref(m)
        found.append((m.start(), m.end(), resolve_number(ref[1:], context) if ref.startswith("#") else [ref]))
    blank = REF.sub(lambda m: " " * len(m.group(0)), text)
    written = {m.start(1) for m in NUMBERED.finditer(blank)}
    for m in itertools.islice((BARE if bare else NUMBERED).finditer(blank), 200):
        refs = resolve_number(m.group(1), context)
        if bare != "known" or m.start(1) in written or not refs[0].startswith("#"):
            found.append((m.start(), m.end(), refs))
    return sorted(found)


# 対象ではなく、待つ先や比べる相手として挙げた番号に続く言い方。
REFERENCE = re.compile(
    r"[」』)\s]*(?:の(?:後|あと|前に|次に|完了|マージ(?:後|の後|のあと|を?待|が|まで(?:待|は|に)))|より(?:先|後|前)|に(?:依存|続い|合わせ|倣|積|は?関係)"
    r"|以外|じゃなく|ではなく|を参考|みたい|のよう(?:に|な)|に書いて|のブランチから|の上に|はそのまま|[はを]?(?:無視|スルー)|は?置いと|に(?:は)?触(?:れ|ら)ず"
    r"|が(?:入|済|終|通|出た|閉じ[たられ]|マージ(?:さ|済|し|でき(?:たら|次第)))|を?待|をベース|と(?:同じ|重な|衝突|競合)|次第)"
)
JOIN = re.compile(r"(?:[\s、,・&/+とや]|および|及び|PR|Issue)*")


def without_notes(text):
    """括弧の中は説明なので、外にも番号があれば落とす。"""
    short = re.sub(r"\([^()]*\)", " ", text)
    return short if mentions(short) else text


def meant(text, found):
    """待つ先や比べる相手として挙げただけのものを除く。"""
    return [m for m in found if not REFERENCE.match(text, m[1])]


def spoken_refs(text, context=""):
    """発言の中の PR と Issue。番号だけの言い方も読む。"""
    return flat(mentions(normal(text), context))


def flat(found):
    return list(dict.fromkeys(r for m in found for r in m[2]))


def direct_refs(text, context="", bare=True):
    """文が対象として挙げたもの。"""
    text = without_notes(normal(text))
    return flat(meant(text, mentions(text, context, bare)))


def targets(text, pattern, context="", bare=True):
    """文の中の動詞 pattern が掛かる対象。動詞のすぐ前のものと、それに「と」や「、」で並べたもの。前に無ければ後ろの最初の組。"""
    text = without_notes(normal(text))
    found = mentions(text, context, bare)
    use = meant(text, found)
    hit = []
    for verb in pattern.finditer(text):
        before = [m for m in use if m[1] <= verb.start()]
        if before:
            hit.append(before[-1])
            for left, right in zip(before[-2::-1], before[:0:-1]):
                if not JOIN.fullmatch(text[left[1] : right[0]]):
                    break
                hit.append(left)
        elif not any(m[1] <= verb.start() for m in found):
            after = [m for m in use if m[0] >= verb.end()]
            hit += after[:1]
            for left, right in zip(after, after[1:]):
                if not JOIN.fullmatch(text[left[1] : right[0]]):
                    break
                hit.append(right)
    return flat(sorted(hit))


def sentences(text):
    return [s for s in re.findall(r"[^。\n！？!?]+[。！？!?]*", text) if s.strip()]


def plain(text):
    """引用を見分けるために、Markdown の記号とリンク先と空白を落とす。"""
    return re.sub(r"[\s*`>|-]", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", unicodedata.normalize("NFKC", text)))


def without_quotes(text, context):
    """直前の応答から写して問い返した行を除く。勧めた文面をそのまま返す答えと紛れるので、ほかの行があるときだけ見る。"""
    lines = [line for line in text.splitlines() if line.strip()]
    quoted = plain(context)
    rest = [line for line in lines if len(plain(line)) < 15 or plain(line) not in quoted]
    return "\n".join(rest or lines)


def acted_on(part, context):
    """部分の中の動詞が掛かる対象。動詞は文の終わりに来るので、最後のものと、それに「と」や「、」で並べたもの。

    「app#24 の項目 1 と 2 を進めて」の 1 と 2 のような数は、番号だと分かる書き方のものがあれば対象にしない。
    """
    found = meant(part, mentions(part, context))
    groups = []
    for m in found:
        if groups and JOIN.fullmatch(re.sub(r"^\s*も", "", part[groups[-1][-1][1] : m[0]])):
            groups[-1].append(m)
        else:
            groups.append([m])
    sure = {m[0] for m in mentions(part, context, "known")}
    clear = [g for g in groups if any(m[0] in sure or ACTED.match(part, m[1]) for m in g)]
    return flat((clear or groups or [[]])[-1])


def is_closing(part, context):
    """部分の終わりの動詞が、マージかクローズか。"""
    rest = part[max([end for _, end, _ in mentions(part, context)], default=0) :]
    return bool(CLOSING.search(([c for c in CLAUSE.split(rest) if c.strip()] or [""])[-1]))


def is_bare_list(part, context):
    """対象を並べただけで、何をするかを書いていない部分か。"""
    for start, end, _ in reversed(mentions(part, context)):
        # URL の後ろの「/files」は対象の一部
        part = part[:start] + re.sub(r"^[/?#][\w/?#=&-]*", "", part[end:])
    return bool(re.fullmatch(r"(?:[\s、,・&/+とやをはもの。！!]|および|及び|PR|Issue|まず|次に|先に|それから)*", part))


def is_item(part, refs, context):
    """「24 の 2 番目の項目はやらないで」のように、止めたのが対象の一部だけか。"""
    ends = [end for _, end, found in mentions(part, context) if set(found) & set(refs)]
    return bool(ends) and bool(re.match(r"\s*の(?!\s*(?:着手|件|PR|Issue|作業|対応))", part[ends[-1] :]))


# banned は、止めた操作がマージとクローズのもの。closing は、頼んだ操作がマージとクローズのもの。
Request = collections.namedtuple("Request", "granted asked refused banned closing")


def read_request(text, context):
    """発言が頼んだもの、触れただけのもの、止めたもの。

    部分ごとに、頼む言い方が掛かる対象だけを頼んだものにする。待つ先や比べる相手として挙げたもの、尋ねただけのもの、
    読むよう言っただけのもの、頼んだのか止めたのか決まらないものは、触れただけにする。
    """
    text = without_quotes(unicodedata.normalize("NFKC", text), context)
    out = Request([], [], [], [], [])
    # listed は並べただけの対象、loose は何をするか決まらなかった対象、last は直前に頼むか止めるかした対象
    listed, loose, last, partial = [], [], [], False

    def allow(refs, part):
        out.granted.extend(refs)
        if is_closing(part, context):
            out.closing.extend(refs)

    for sentence in sentences(normal(text)):
        every = flat(mentions(sentence, context))
        question = re.search(r"[？?]\s*$", sentence)
        out.asked.extend(every)
        if (question and not ASKED_TO.search(sentence)) or WHY.search(sentence):
            listed, loose, last = [], [], []
            continue
        # 前の文の対象を受けるのは、それが 1 つだけのとき。
        if every or len(loose) > 1:
            loose = []
        pointed = False
        for part in filter(str.strip, BREAK.split(without_notes(sentence))):
            own = acted_on(part, context)
            refs = [*listed, *(own or loose)]
            stopped = PROHIBITED.search(part) or re.search("ないで(?:くれ|もらえ|いただけ)", part)
            foreign = NOT_YOURS.search(part)
            wanted = (
                REQUESTED.search(part)
                or (DECLARED.search(part) and not foreign)
                or (question and ASKED_TO.search(part))
            )
            if LOOK.search(part):
                listed, loose, last, partial = [], [], refs, True
            elif wanted and not stopped:
                # 「マージはしないで PR まで」や「24 を見て、直して」の後半は、前の部分の対象を受ける。
                refs = refs or (last if partial else [])
                pointed = not refs
                allow(refs, part)
                listed, loose, last = [], [], refs
            elif stopped or foreign:
                first = DONE_FIRST.search(part)
                partial = bool(CLOSING.search(part) or re.search("下書き|draft|rebase|squash", part, re.IGNORECASE))
                if first and refs:
                    allow(refs, part[: first.end()])
                    out.banned.extend(refs if CLOSING.search(part, first.end()) else [])
                elif CLOSING.search(part):
                    out.banned.extend(refs or last)
                    out.refused.extend(refs)
                elif not is_item(part, refs, context):
                    out.refused.extend(refs)
                listed, loose, last = [], [], refs or last
            elif own and is_bare_list(part, context):
                listed = [*listed, *own]
            else:
                loose = own or loose
        # 「PR 87 と 88」のような対象だけの発言と、「これやって」の後ろに並べた対象
        out.granted.extend(listed if pointed or (every and is_bare_list(sentence, context)) else [])
        loose = loose or listed
        listed = []
    named = [*out.granted, *out.refused]
    return Request(*(list(dict.fromkeys(refs)) for refs in out))._replace(
        asked=[r for r in dict.fromkeys(out.asked) if r not in named]
    )


# ---- コマンドの読み方 ----


def _load_lexer():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard-branch-base-parse.py")
    spec = importlib.util.spec_from_file_location("guard_branch_base_parse", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shell = _load_lexer()
UNKNOWN = shell.UNKNOWN
LOOP = re.compile("\1(\\d+)\1")


class Lexer(shell.Lexer):
    """同じコマンドの中で決まる変数（R=owner/repo と、for n in 1 2 の n）を値に置き換える。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.env = {}
        self.loops = []

    def dollar(self, i, cur, in_dquote):
        m = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))", re.ASCII).match(self.s, i)
        value = self.env.get(m.group(1) or m.group(2)) if m else None
        if value is None:
            return super().dollar(i, cur, in_dquote)
        cur.add(value)
        return m.end()

    def end_command(self, cur, heredocs, op=""):
        count = len(self.commands)
        super().end_command(cur, heredocs, op)
        if len(self.commands) == count:
            return
        words = self.commands[-1][0]
        if words[0] in ("export", "local", "declare", "typeset", "readonly"):
            words = words[1:]
        if words and all(shell.ASSIGNMENT.match(w) for w in words):
            for w in words:
                name, _, value = w.partition("=")
                self.env[name] = value
        elif len(words) > 3 and words[0] == "for" and words[2] == "in":
            self.loops.append(words[3:])
            self.env[words[1]] = f"\1{len(self.loops) - 1}\1"

    def expanded(self):
        """単純コマンドの (単語のリスト, 動くディレクトリ)。for の変数を使うものは、値ごとに並べる。"""
        for words, state in self.run():
            loops = sorted({int(n) for w in words for n in LOOP.findall(w)})
            # 入れ子のループで数が膨らむものは、決まらないものとして扱う。
            if len(list(itertools.islice(itertools.product(*(self.loops[n] for n in loops)), 201))) > 200:
                yield [LOOP.sub(UNKNOWN, w) for w in words], state[0]
                continue
            for values in itertools.product(*(self.loops[n] for n in loops)):
                table = dict(zip(loops, values))
                yield [LOOP.sub(lambda m, t=table: t[int(m.group(1))], w) for w in words], state[0]


def gh_commands(command, cwd="."):
    """コマンド文字列の中で動く gh の (引数のリスト, 動くディレクトリ)。引用符とヒアドキュメントの中は読まない。"""
    if "gh" not in command:
        return
    lexer = Lexer(command, cwd or ".")
    for words, where in lexer.expanded():
        head = next((w for w in words if not shell.ASSIGNMENT.match(w) and w not in shell.CD_PREFIXES), "")
        names = [os.path.basename(w) for w in words]
        if os.path.basename(head) in shell.SHELLS | {"eval"}:
            args = words[words.index(head) + 1 :]
            script = " ".join(args) if os.path.basename(head) == "eval" else shell.shell_script(args)
            yield from gh_commands(script or "", where)
        elif "gh" in names and os.path.basename(head) not in MENTIONS:
            # xargs は標準入力の語を対象として足すので、対象が決まらない。
            at = names.index("gh")
            repo = next((w[8:] for w in words[:at] if w.startswith("GH_REPO=")), lexer.env.get("GH_REPO"))
            yield (
                (["--repo", repo] if repo else []) + words[at + 1 :] + ([UNKNOWN] if "xargs" in names else []),
                where,
            )


def split_args(args, flags):
    """(位置引数, オプションと値の組)。"""
    positional, options = [], []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            positional += args[i:]
            break
        if not a.startswith("-") or a == "-":
            positional.append(a)
        elif a.startswith("--") and "=" in a:
            options.append(tuple(a.split("=", 1)))
        elif a in flags or (not a.startswith("--") and len(a) > 2 and all(f"-{c}" in flags for c in a[1:])):
            options.append((a, ""))
        elif not a.startswith("--") and len(a) > 2:
            # -Rowner/repo、-XPATCH
            options.append((a[:2], a[2:].lstrip("=")))
        else:
            options.append((a, args[i] if i < len(args) else ""))
            i += 1
    return positional, options


def gh_calls(command, cwd="."):
    return [gh_call(args, where) for args, where in gh_commands(command, cwd)]


def gh_call(args, cwd="."):
    """gh の引数を {group, sub, refs, options, unknown} にする。refs は対象、unknown は対象が書いてないか決まらないこと。"""
    repo = None

    def skip_options(k):
        nonlocal repo
        while k < len(args) and args[k].startswith("-"):
            if args[k] in ("-R", "--repo"):
                repo = args[k + 1] if k + 1 < len(args) else None
                k += 1
            elif args[k].startswith("--repo="):
                repo = args[k].split("=", 1)[1]
            k += 1
        return k

    k = skip_options(0)
    group = (args[k : k + 1] or [""])[0]
    if group == "api":
        return {**api_call(args[k + 1 :]), "cwd": cwd}
    k = skip_options(k + 1) - 1
    sub = (args[k + 1 : k + 2] or [""])[0]
    positional, options = split_args(args[k + 2 :], set(FLAGS.get((group, sub), "").split()))
    repo = next((v for o, v in options if o in ("-R", "--repo")), repo)
    owner, name = None, None
    if repo and UNKNOWN not in repo and "/" in repo:
        owner, name = repo.rstrip("/").split("/")[-2:]
    call = {
        "group": group,
        "sub": sub,
        "refs": [],
        "options": options,
        "unknown": False,
        "words": positional,
        "cwd": cwd,
    }
    if group in ("pr", "issue") and sub not in ("create", "new"):
        for target in positional:
            if URL.match(target):
                call["refs"].append(url_ref(target))
            elif re.fullmatch(r"#?\d+", target):
                call["refs"].append(make_ref(owner, name, target.lstrip("#")))
            else:
                call["unknown"] = True
        call["unknown"] = call["unknown"] or not positional
    return call


def api_call(args):
    flags = {"-i", "--include", "--paginate", "--slurp", "--silent", "--verbose"}
    positional, options = split_args(args, flags)
    path = positional[0] if positional else ""
    fields = any(o in ("-f", "-F", "--field", "--raw-field", "--input") for o, _ in options)
    method = next((v.upper() for o, v in options if o in ("-X", "--method")), "POST" if fields else "GET")
    call = {"group": "api", "sub": method, "refs": [], "options": options, "unknown": False, "words": [path]}
    if path == "graphql":
        call["unknown"] = any(MUTATION.search(v) for _, v in options)
        return call
    if method == "GET":
        return call
    target = API_PATH.match(path)
    # コメントの ID からは、どの Issue のものかが決まらない。
    if target and target.group(3) != "comments":
        owner, repo, number, tail = target.groups()
        known_repo = UNKNOWN not in owner + repo and "{" not in owner + repo
        if number.isdigit():
            call["refs"].append(make_ref(owner, repo, number) if known_repo else make_ref(None, None, number))
        else:
            call["unknown"] = True
        if tail == "/merge":
            call["merge"] = True
    return call


def is_write(call):
    """PR か Issue を書き換える呼び出しか。作るものは、対象がまだ無いので除く。"""
    if call["group"] == "api":
        return bool(call["refs"] or call["unknown"])
    if any(o in ("--help", "-h") for o, _ in call["options"]):
        return False
    return call["group"] in ("pr", "issue") and bool(call["sub"]) and call["sub"] not in READ_ONLY


def is_comment(call):
    return call["sub"] == "comment" or (
        call["group"] == "api" and call["sub"] == "POST" and call["words"][0].endswith("/comments")
    )


def label_change(call, option):
    return (
        call["group"] == "issue"
        and call["sub"] == "edit"
        and any(o == option and "agent:doing" in v for o, v in call["options"])
    )


# ---- 会話記録の読み方 ----


def private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    # 同じ名前をほかのユーザーが先に作っていたら、その中には書かない。
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError(f"{path} が自分のディレクトリではない")
    return path


def load_json(session_id, kind, default):
    """項目の足りない状態は、前の形のスクリプトが書いたもの。続きから読むと、それまでの分を拾えないので捨てる。"""
    path = os.path.join(private_dir(STATE_DIR), f"{re.sub(r'[^A-Za-z0-9-]', '_', session_id)}.{kind}.json")
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    except (FileNotFoundError, ValueError):
        return default
    if not isinstance(saved, dict) or (default and saved.keys() != default.keys()):
        return default
    return saved


def save_json(session_id, kind, value):
    path = os.path.join(private_dir(STATE_DIR), f"{re.sub(r'[^A-Za-z0-9-]', '_', session_id)}.{kind}.json")
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".state-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f)
    os.replace(tmp, path)


def new_scope():
    return {
        # 会話記録を読み終えた位置
        "offset": 0,
        # /orchestrate の回数と、ユーザーがバックログを回すよう言っているか
        "calls": 0,
        "backlog": False,
        # ユーザーの発言と、問いへの答えの回数
        "turn": 0,
        # 出せる作業が増えうることが起きた回数
        "progress": 0,
        # 結果を待っている呼び出しの、tool_use の id ごとの中身
        "pending": {},
        "prs": [],
        "issues": [],
        # 着手の目印を付けた Issue と、今も付けているか
        "claimed": {},
        # ユーザーが名指しで頼んだもの、そのうち着手を頼んだもの、触れただけのもの、まとめて選んだもの、止めたもの、
        # マージとクローズを止めたもの
        "named": [],
        "ordered": [],
        "asked": [],
        "picked": [],
        "refused": [],
        "banned": [],
        # 断られた問いの「動詞 対象」
        "declined": [],
        # ユーザーが番号だけで挙げ、リポジトリを推測で補った番号。中身は guess が決める
        "guessed": {},
        # 直前の発言が名指ししたものと、その発言が促したこと（go は再開、left は残りの話）
        "latest": [],
        "resume": "",
        # 直前の発言が、残りの話のほかの質問か相談か
        "question": False,
        # 作業を止めて終えるよう言われたままか
        "paused": False,
        # 作業の途中に届いた、残りを尋ねる発言の位置
        "asked_at": None,
        # 作業ディレクトリごとのリポジトリ
        "repos": {},
        # 直前の応答の本文、問い、その問いが勧めた [動詞, 対象のリスト]
        "reply": "",
        "ask": "",
        "offered": [],
        # 最後に問いが勧めたもの。別の話を挟んでも残り、「6 件を閉じる」のように数が合うときだけ使う
        "last_offered": [],
    }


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


def brief_text(entry, scope):
    """ほかのセッションが立てたセッションの、最初の依頼。origin が無いので、最初の 1 行だけを見分ける。"""
    if (
        scope["turn"]
        or entry.get("type") != "user"
        or entry.get("origin")
        or entry.get("promptSource") != "sdk"
        or entry.get("isMeta")
        or entry.get("isCompactSummary")
    ):
        return ""
    return text_of((entry.get("message") or {}).get("content"))


def queued_text(entry):
    """作業の途中に届いたユーザーの発言。"""
    attachment = entry.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
        return ""
    return text_of(attachment.get("prompt")) if (attachment.get("origin") or {}).get("kind") == "human" else ""


def own_words(text):
    """貼り付けと通知を除いた、本人の言葉。"""
    if text.lstrip().startswith(PEER):
        return ""
    kept, at, unclosed = [], 0, set()
    for tag in OPEN_TAG.finditer(text):
        name = tag.group(1)
        if tag.start() < at or name in unclosed:
            continue
        close = text.find(f"</{name}", tag.end())
        if close < 0:
            unclosed.add(name)
            continue
        kept.append(text[at : tag.start()])
        at = (text.find(">", close) + 1) or len(text)
    words = " ".join([*kept, text[at:]])
    return words if len(words) <= 2 * MAX_WORDS else words[:MAX_WORDS] + "\n" + words[-MAX_WORDS:]


def asks_leftovers(text):
    return bool(LEFTOVERS.search(own_words(text)))


def asks_question(text):
    """質問か相談か。「直してくれる？」のような頼み、再開の促し、残りや返事待ちを尋ねるものは除く。"""
    if LEFTOVERS.search(text) or NEXT_WORK.search(text) or GO_AHEAD.search(text):
        return False
    # URL と括弧の中の「?」は問いではない。
    text = re.sub(r"https?://\S+|\([^()]*\)", " ", text)
    return any(QUESTIONING.search(s) and ("教えて" in s or not ASKED_TO.search(s)) for s in sentences(text))


def add_refs(scope, key, refs):
    scope[key] = list(dict.fromkeys([*scope[key], *refs]))


def drop_refs(scope, key, refs):
    scope[key] = [r for r in scope[key] if not known(r, refs)]


def repo_of(cwd):
    """作業ディレクトリの origin の「owner/repo」。GitHub のリポジトリでなければ空。"""
    try:
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"], cwd=cwd, capture_output=True, text=True, timeout=2, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(rf"github\.com[:/]({NAME})/({NAME}?)(?:\.git)?\s*$", url)
    return "/".join(m.groups()) if m else ""


def complete(scope, refs, cwd, mine=True):
    """リポジトリを書いていない番号を、自分の担当の同じ番号か、作業中のリポジトリのものにする。

    mine を False にすると担当を見ない。コマンドの対象は、打つ場所のリポジトリで決まる。
    """
    if any(r.startswith("#") for r in refs) and cwd not in scope["repos"]:
        scope["repos"][cwd] = repo_of(cwd)
    found = []
    for ref in refs:
        own = [r for r in owned(scope) if same(r, ref)] if mine and ref.startswith("#") else []
        found.append(own[-1] if own else scope["repos"][cwd] + ref if ref.startswith("#") else ref)
    return found


def guess(scope, refs, text):
    """リポジトリを書かずに挙げた番号を覚える。[発言の番号, マージとクローズにも使えるか]。

    戻せない操作には、番号だと分かる書き方（「#24」「PR 24」「24 をマージ」）をしたものだけを使う。
    """
    text = normal(text)
    plain_numbers = re.findall(r"(?:#|PR ?|Issue ?)(\d+)|(\d+) ?(?:を|は|も)? ?(?:マージ|クローズ|閉じ)", text)
    sure = {str(int(a or b)) for a, b in plain_numbers}
    for ref in refs:
        if ref.startswith("#"):
            scope["guessed"][ref[1:]] = [scope["turn"] + 1, ref[1:] in sure]


def decline(scope, pairs, cwd):
    """断られた (動詞, 対象のリスト) を覚える。"""
    keys = [f"{verb} {ref}" for verb, refs in pairs for ref in complete(scope, refs, cwd)]
    scope["declined"] = list(dict.fromkeys([*scope["declined"], *keys]))


def grant(scope, refs, order, closing=()):
    """頼まれたものを覚える。マージとクローズの禁止は、それを頼まれたもの（closing）だけ解く。"""
    drop_refs(scope, "refused", refs)
    drop_refs(scope, "banned", closing)
    scope["declined"] = [d for d in scope["declined"] if not known(d.split(" ", 1)[1], refs)]
    add_refs(scope, "named", refs)
    if order:
        add_refs(scope, "ordered", refs)


def refuse(scope, refs):
    for key in ("named", "ordered", "picked", "asked"):
        drop_refs(scope, key, refs)
    add_refs(scope, "refused", refs)
    add_refs(scope, "banned", refs)


def mention(scope, refs):
    # 尋ねただけでは、止めたことは取り消さない。
    add_refs(scope, "asked", [r for r in refs if not known(r, scope["refused"])])


def hear(scope, text, cwd):
    """ユーザーの発言を 1 つ読む。"""
    text = unicodedata.normalize("NFKC", own_words(text))
    context = scope["reply"] + "\n" + scope["ask"]
    request = read_request(text, context)
    guess(scope, request.granted, text)
    granted, asked, refused, banned, closing = (complete(scope, refs, cwd) for refs in request)
    refuse(scope, refused)
    grant(scope, granted, ORDER.search(text), closing)
    add_refs(scope, "banned", [r for r in banned if r not in closing])
    mention(scope, asked)
    if not granted and not asked and not refused:
        offered = [*scope["offered"], *reply_proposals(scope["reply"])]
        if DECLINE_ONLY.fullmatch(text.strip()):
            # 「まだ待つ」のような、直前の問いへの断り
            decline(scope, offered, cwd)
        elif PICK_ONLY.fullmatch(text.strip()) and PICK.search(text):
            groups = [[r for _, refs in offered for r in refs], *(refs for _, refs in scope["last_offered"])]
            groups = [list(dict.fromkeys(g)) for g in (*groups, direct_refs(scope["reply"], "", False))]
            # 「両方」は 2 つのこと。「6 件を閉じる」のように数を言ったら、その数に合う組だけを選んだとみなす。
            count = re.search(r"(\d+)\s*(?:本|件|つ|点|個)", re.sub("両方|どっちも|どちらも", "2 つ", text))
            picked = next((g for g in groups if len(g) == int(count.group(1))), []) if count else groups[0]
            guess(scope, picked, " ".join(picked))
            granted = complete(scope, picked, cwd)
            closing = {r for verb, refs in (*offered, *scope["last_offered"]) if CLOSING.search(verb) for r in refs}
            drop_refs(scope, "banned", complete(scope, [r for r in picked if r in closing], cwd))
            drop_refs(scope, "refused", granted)
            add_refs(scope, "picked", granted)
    scope["offered"] = []
    if PROHIBIT.search(text) and re.search("バックログ|勝手|指示|余計|頼(?:んで|まれて)(?:い)?ない", text):
        scope["backlog"] = False
    elif BACKLOG.search(text):
        scope["backlog"] = True
    if granted or GO_AHEAD.search(text):
        scope["paused"] = False
    elif PAUSE.search(text):
        scope["paused"] = True
    scope["turn"] += 1
    scope["latest"] = [*granted, *asked]
    scope["resume"] = "left" if LEFTOVERS.search(text) else "go" if GO_AHEAD.search(text) else ""
    scope["question"] = asks_question(text)
    scope["progress"] += bool(GO_AHEAD.search(text))


def declines(label, context):
    """番号の付いた選択肢が、その対象を断るものか。番号の後ろが Issue の題なら、題の中の言葉では決めない。"""
    text = without_notes(normal(label))
    found = mentions(text, context)
    rest = text[found[-1][1] :] if found else text
    return bool(DECLINED_ROW.fullmatch(rest) or (re.match(r"\s*[はを]", rest) and DECLINE.search(rest)))


def hear_answers(scope, result, cwd):
    """AskUserQuestion の答えを読む。選択肢の文面で選んだものも、ユーザーの名指しになる。"""
    options = {}
    for q in result.get("questions") or []:
        if isinstance(q, dict):
            rows = [o for o in q.get("options") or [] if isinstance(o, dict)]
            options[str(q.get("question"))] = {str(o.get("label")): str(o.get("description") or "") for o in rows}
    latest = []
    for question, answer in (result.get("answers") or {}).items():
        rows = options.get(str(question), {})
        rest = ", ".join(map(str, answer)) if isinstance(answer, list) else str(answer)
        chosen = []
        for label in sorted(filter(None, rows), key=len, reverse=True):
            if label in rest:
                chosen.append(label)
                rest = rest.replace(label, " ", 1)
        rest = rest.strip(" ,、\n")
        core = " ".join(s for s in sentences(question) if QUESTION.search(s)) or str(question)
        subject = direct_refs(core, str(question), "known")
        # 問いの前置きだけに対象があるなら、1 つのときだけそれを指す。いくつもあれば、どれを進めるのか決まらない。
        before = [] if subject else direct_refs(str(question), "", "known")
        subject = subject or (before if len(before) == 1 else [])
        verbs = asked_verbs(core) or verbs_in(" ".join(rows))
        granted, asked, refused, turned, banned, closing = [], [], [], [], [], []
        for label in chosen:
            refs = direct_refs(label, question)
            # 「3 つとも進める」は、問いの全体が並べたものを指す。
            every = direct_refs(str(question), "", "known") if PICK.search(label) else []
            if refs and declines(label, question):
                turned += refs
            elif not refs and DECLINE.search(label):
                turned += subject
            else:
                # 説明には依存の先も書くので、問いと選択肢のどちらにも番号が無いときだけ見る。
                own = verbs_in(label)
                # 「24 の上に積む」のように動詞の掛からない番号は、問いの対象をどう進めるかの説明である。
                picked = refs if own or not subject or set(refs) & set(subject) else []
                asked += [r for r in refs if r not in picked]
                picked = picked or every or subject or direct_refs(rows[label], "", "known")
                granted += picked
                asked += [] if picked else before
                closing += picked if CLOSING.search(" ".join(own or verbs)) else []
        if rest:
            more = read_request(rest, "\n".join([str(question), *rows, *rows.values()]))
            granted, asked, refused, banned, closing = (
                [*a, *b] for a, b in zip((granted, asked, refused, banned, closing), more)
            )
            if not chosen and not granted and not asked and not refused:
                if len(rest) <= 20 and DECLINE.search(rest) and not UNDECIDED.search(rest):
                    turned += subject
                elif PICK_ONLY.fullmatch(rest):
                    granted += subject or (direct_refs("\n".join(rows)) if PICK.search(rest) else [])
                    closing += granted if CLOSING.search(" ".join(verbs)) else []
        refuse(scope, complete(scope, refused, cwd))
        decline(scope, [(verb, turned) for verb in verbs], cwd)
        mention(scope, complete(scope, asked, cwd))
        guess(scope, granted, f"{question}\n{answer}")
        granted = complete(scope, granted, cwd)
        closing = complete(scope, closing, cwd)
        grant(scope, granted, ORDER.search(str(answer) + str(question)), closing)
        add_refs(scope, "banned", [r for r in complete(scope, banned, cwd) if r not in closing])
        latest += granted
    scope["offered"] = []
    scope["paused"] = scope["paused"] and not latest
    scope["turn"] += 1
    scope["latest"] = latest
    scope["resume"] = ""
    scope["question"] = False


def questions(tool, given):
    """問いのツールの入力の、問いごとの (問いの文, 選択肢の文面のリスト)。"""
    if tool == "AskUserQuestion":
        return [
            (str(q.get("question") or ""), [str(o.get("label") or "") for o in q.get("options") or []])
            for q in given.get("questions") or []
        ]
    actions = given.get("actions")
    labels = [str(a.get("label") or "") for a in actions if isinstance(a, dict)] if isinstance(actions, list) else []
    return [(str(given.get("ask") or ""), labels)]


def read_call(scope, block):
    """ツールの呼び出しを 1 つ読む。結果を見ないと決まらないものは pending に置く。"""
    name, given = block.get("name"), block.get("input") or {}
    if name == "AskUserQuestion" or str(name).endswith("__wrap_up"):
        scope["ask"] = json.dumps(given, ensure_ascii=False)[:MAX_REPLY]
        scope["offered"] = [p for q, labels in questions(name, given) for p in question_proposals(q, labels)]
        scope["last_offered"] = scope["offered"] or scope["last_offered"]
        if name == "AskUserQuestion":
            scope["progress"] += 1
            scope["pending"][block.get("id")] = {"answers": True}
    elif name == "Bash":
        command = str(given.get("command") or "")
        if not re.search(r"\bgh\b", command):
            return
        calls = gh_calls(command)
        wait = {
            "create": sorted({c["group"] for c in calls if c["sub"] in ("create", "new")} & {"pr", "issue"}),
            "claim": [r for c in calls if label_change(c, "--add-label") for r in c["refs"] or [""]],
            "release": [r for c in calls if label_change(c, "--remove-label") for r in c["refs"] or [""]],
            # 作ったものと同じ出力に URL を出しうる、既にあるもの
            "others": [r for c in calls for r in c["refs"]],
        }
        scope["progress"] += any(
            (c["group"], c["sub"]) in (("pr", "merge"), ("issue", "close")) or c.get("merge") for c in calls
        )
        if any(wait[key] for key in ("create", "claim", "release")):
            scope["pending"][block.get("id")] = wait


def read_result(scope, entry, block):
    wait = scope["pending"].pop(block.get("tool_use_id"), None)
    full = entry.get("toolUseResult")
    full = full if isinstance(full, dict) else {}
    if wait is None:
        return
    if wait.get("answers"):
        hear_answers(scope, full, entry.get("cwd") or ".")
        return
    # 長い結果は、会話に見せた分が途中で切れる。全文は toolUseResult の stdout にある。
    output = text_of(block.get("content")) + "\n" + str(full.get("stdout") or "")
    urls = list(dict.fromkeys(CREATED_URL.findall(output)))
    for url in urls:
        ref, kind = url_ref(url), "pr" if "/pull/" in url else "issue"
        if kind in wait["create"] and not known(ref, [r for r in wait["others"] if r]):
            add_refs(scope, "prs" if kind == "pr" else "issues", [ref])
    seen = [url_ref(m.group(0)) for m in URL.finditer(output)]
    for key, value in (("claim", True), ("release", False)):
        for ref in wait[key]:
            hits = [s for s in seen if known(s, [ref])] if ref else [url_ref(u) for u in urls if "/issues/" in u]
            # 出力を捨てていても、失敗の文が無くて対象がコマンドに書いてあれば、付いたとみなす。
            silent = output.strip() in ("", "(Bash completed with no output)")
            if silent and not block.get("is_error") and ref_url(ref or "#0"):
                hits = [ref]
            for hit in hits:
                scope["claimed"][hit] = value
                scope["progress"] += value


def read_entry(scope, entry, offset):
    cwd = entry.get("cwd") or "."
    if is_call(entry):
        args = COMMAND_ARGS.search(entry["message"]["content"])
        args = args.group(1).strip() if args else ""
        hear(scope, args, cwd)
        scope["calls"] += 1
        scope["backlog"] = (
            scope["backlog"]
            or not args
            or ("バックログ" in args and not PROHIBIT.search(args) and not re.search("ず|だけ", args))
        )
        scope["asked_at"] = None
    elif human_text(entry) or brief_text(entry, scope):
        hear(scope, human_text(entry) or brief_text(entry, scope), cwd)
        # 前のターンの途中に届いた問いは、もう応じ終えている。
        scope["asked_at"] = None
    elif queued_text(entry):
        hear(scope, queued_text(entry), cwd)
        # 作業の途中に届いた質問には合間に答えるので、ターンの終わりには話が済んでいる。
        scope["question"] = False
        if asks_leftovers(queued_text(entry)):
            scope["asked_at"] = offset
    content = (entry.get("message") or {}).get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if entry.get("type") == "assistant" and block.get("type") == "text":
            scope["reply"] = str(block.get("text") or "")[-MAX_REPLY:]
        elif entry.get("type") == "assistant" and block.get("type") == "tool_use":
            read_call(scope, block)
        elif entry.get("type") == "user" and block.get("type") == "tool_result":
            read_result(scope, entry, block)


def wanted(raw, scope):
    """JSON として読む行か。会話記録は数百 MB になるので、要らない行を読む前に捨てる。"""
    if b'"tool_result"' in raw:
        return any(str(i).encode() in raw for i in scope["pending"])
    if b'"tool_use"' in raw:
        return b"gh " in raw or b"AskUserQuestion" in raw or b"__wrap_up" in raw
    return (
        b'"human"' in raw
        or b"orchestrate</command-name>" in raw
        or (b'"assistant"' in raw and b'"text"' in raw)
        or (not scope["turn"] and b'"promptSource":"sdk"' in raw)
    )


def read_scope(session_id, transcript):
    """会話記録の続きを読み、担当を返す。前に読み終えた位置は STATE_DIR に置く。

    結果は会話記録の中身だけで決まるので、複数のフックが同時に書いても、どちらかの正しい途中経過が残る。
    """
    scope = load_json(session_id, "scope", new_scope())
    with open(transcript, "rb") as f:
        if f.seek(0, os.SEEK_END) < scope["offset"]:
            # 短くなったなら書き直されているので、頭から読み直す。作ったものは、残った行に無くても担当のままである。
            kept = {key: scope[key] for key in ("prs", "issues", "claimed", "named", "asked", "refused", "banned")}
            scope = {**new_scope(), **kept}
        f.seek(scope["offset"])
        for raw in f:
            # 書きかけの行は次に読む。
            if not raw.endswith(b"\n"):
                break
            offset = scope["offset"]
            scope["offset"] += len(raw)
            if not wanted(raw, scope):
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if isinstance(entry, dict) and not entry.get("isSidechain"):
                try:
                    read_entry(scope, entry, offset)
                except Exception:  # noqa: BLE001, S112
                    # 形の違う行で止まると、位置が進まず、この後のフックがすべて失敗する。
                    continue
    save_json(session_id, "scope", scope)
    return scope


def main_transcript(path):
    """subagent の会話記録のパスを渡されたら、親の会話記録のパスにする。"""
    head, sep, _ = (path or "").partition("/subagents/")
    return head + ".jsonl" if sep else path or ""


def owned(scope):
    """自分で作ったか、着手したもの。"""
    return [*scope["prs"], *scope["issues"], *scope["claimed"]]


def requested(scope, ref, verb=""):
    """始めた作業か、ユーザーに頼まれたものか。

    自分で立てた Issue は、親が頼まれた作業のもの（計画の sub-issue）だけを入れる。作業中に見えた課題には親が無い。
    """
    held = [r for r, on in scope["claimed"].items() if on]
    asked = [*scope["prs"], *held, *scope["named"], *scope["picked"]]
    if known(ref, asked):
        return True
    if known(ref, scope["issues"]):
        load_parents([ref])
        return known(_parents[ref], [*asked, *scope["issues"]])
    return scope["backlog"] and verb in BACKLOG_VERBS


def guessed(scope, ref, closing):
    """少し前の発言が、リポジトリを書かずに挙げた番号か。古いものは、別のリポジトリの同じ番号に当たるので見ない。"""
    turn, sure = scope["guessed"].get(ref.rsplit("#", 1)[1], (-100, False))
    return scope["turn"] - turn <= 5 and (sure or not closing)


def allowed(scope, writing):
    """書き込みか勧めの対象にしてよい範囲。ユーザーが尋ねただけのものは、勧めてよいが書き換えない。"""
    return [*owned(scope), *scope["named"], *scope["picked"], *([] if writing else scope["asked"])]


# ---- 応答と問いの中の勧め ----

VERBS = {
    "マージ": re.compile("マージ|merge|取り込", re.IGNORECASE),
    "着手": re.compile("着手|取りかか"),
    "作業": re.compile("進め(?!方)|始め(?!に)|(?:やり|(?<!に)直し)(?:ます|まし)|(?<!に)直すのが"),
    "クローズ": re.compile("クローズ|close|閉じ", re.IGNORECASE),
}
# バックログを回すよう言われたセッションでは、担当の外の着手と、済んだ Issue のクローズを聞くのが仕事になる。
BACKLOG_VERBS = {"着手", "作業", "クローズ"}
QUESTION = re.compile(r"[？?]\s*$")
# 問いの形でない文が、作業を勧めているときの言い方。
SUGGEST = re.compile(
    "いいですか|ますか|ましょうか|のがいい|がいいか|おすすめ|お勧め|推奨|次の候補|返してください|お願いします|よければ|教えてください|もらえ(?:れば|ると|ますか)"
    "|(?:承認|返事)(?:待ち|を待|をもら)"
)
# 「**返事待ち**」のような見出し。前の文の続きではない。
HEADING = re.compile(r"^\s*(?:#|\*\*.*\*\*\s*$)|[:：]\s*$")
# 番号も動詞も書かずに、すぐ前の文の作業への返事を求める言い方。
APPROVAL = re.compile("承認|許可|返事|いいですか|よいですか|よければ|お願いします")
ROW = re.compile(r"^\s*(?:\||[-*]\s|\d+[.)]\s)")


def verbs_in(text):
    return [verb for verb, pattern in VERBS.items() if pattern.search(text)]


def asked_verbs(sentence):
    """問いの文が聞いている動詞。「#24 のマージを待つ間に、どう直しますか？」の前半は、聞いていることではない。"""
    return verbs_in(re.split("[、,]", sentence)[-1] if QUESTION.search(sentence) else sentence)


def proposals_in(sentence, before, bare):
    """勧めか問いの文が勧めている (動詞, 対象のリスト)。文に番号が無ければ、すぐ前の文 before の対象を見る。"""
    verbs = asked_verbs(sentence)
    if HEADING.search(sentence) or mentions(normal(sentence), before):
        found = [(verb, targets(sentence, VERBS[verb], before, bare)) for verb in verbs]
    else:
        verbs = verbs or (verbs_in(before) if APPROVAL.search(sentence) else [])
        found = [
            (verb, targets(before, VERBS[verb], "", bare) or direct_refs(before, "", bare)) for verb in verbs if before
        ]
    return [(verb, refs) for verb, refs in found if refs]


def is_title(label, context):
    """「#40 通知の重複をやめる」のような、番号と題の選択肢か。題の中の動詞は、勧めている動詞ではない。"""
    found = mentions(normal(label), context)
    rest = normal(label)[found[0][1] :] if found else ""
    return len(rest) > 10 and not re.match(r"\s*[をのはがもと、,・]", rest)


def question_proposals(question, labels):
    """問いが勧めている (動詞, 対象のリスト)。対象を書いた選択肢があれば選択肢ごとに、無ければ問いの文で見る。

    問いの前置きには、動詞も番号も説明として出てくるので、「？」で終わる文と、そのすぐ前の文だけを見る。
    """
    parts = sentences(question)
    asked = [(s, parts[i - 1] if i else "") for i, s in enumerate(parts) if QUESTION.search(s)] or [(question, "")]
    verbs = list(dict.fromkeys(verb for s, _ in asked for verb in asked_verbs(s)))
    found = []
    for label in labels:
        refs = direct_refs(label, question)
        own = [] if is_title(label, question) else verbs_in(label)
        if refs and not declines(label, question):
            found += [(verb, targets(label, VERBS[verb], question)) for verb in own] or [(verb, refs) for verb in verbs]
    numbered = [label for label in labels if mentions(normal(label), question)]
    # 番号の無い選択肢は、「6 件を閉じる」のように問いの対象を指すことがある。
    if numbered and not any(PICK.search(label) and verbs_in(label) for label in labels if label not in numbered):
        return [(verb, refs) for verb, refs in found if refs]
    found = [p for s, before in asked for p in proposals_in(s, before, "known")] + [p for p in found if p[1]]
    if not verbs and not found:
        # 「#24 をどうしますか？」に「マージする」の選択肢
        refs = [r for s, _ in asked for r in direct_refs(s, "", "known")]
        found = [(v, refs) for label in labels if not DECLINE.search(label) for v in verbs_in(label) if refs]
    return found


def row_proposals(line, listing):
    """表の行と箇条書きが並べている対象。表では、番号のある最初の欄を対象とみなす。"""
    if "|" in line:
        cells = [direct_refs(cell, "", False) for cell in normal(line).split("|")]
        refs = next((c for c in cells if c), [])
        return [(verb, refs) for verb in verbs_in(line) or listing or ["返事"] if refs]
    first = direct_refs(next((s for s in sentences(line) if direct_refs(s, "", False)), ""), "", False)
    found = [(verb, targets(line, VERBS[verb], "", False) or first) for verb in verbs_in(line)]
    return [(verb, refs) for verb, refs in found or [(verb, first) for verb in listing or ["返事"]] if refs]


def reply_proposals(text):
    """最終応答が勧めているか返事を待っている (動詞, 対象のリスト)。

    「返事待ち」のような見出しの下の表と箇条書きは、行ごとに見る。動詞の無い行は「返事」にする。
    """
    found = []
    listing = None
    before = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if ROW.match(line):
            refs = direct_refs(line, "", False)
            if listing is None and not refs and SUGGEST.search(line):
                # 「| 対象 | おすすめ |」のような表の見出し
                listing = []
            elif refs and (listing is not None or SUGGEST.search(line) or QUESTION.search(line)):
                found += row_proposals(line, listing)
            before = ""
            continue
        listing = None
        for sentence in sentences(line):
            if QUESTION.search(sentence) or SUGGEST.search(sentence):
                hits = proposals_in(sentence, before, False)
                found += hits
                listing = listing if hits else asked_verbs(sentence)
            before = sentence
    return found


_parents = {}


def load_parents(refs):
    """Issue の親を 1 回の問い合わせで読んでおく。読めなかったものも覚え、同じフックの中では聞き直さない。"""
    refs = [r for r in refs if r not in _parents]
    infos = fetch(refs)
    _parents.update({r: infos.get(r, {}).get("parent") or "-/-#0" for r in refs})


def outside(scope, refs, cwd, writing=False):
    """担当の外のもの。担当の Issue の sub-issue は担当に入れる。"""
    within = allowed(scope, writing)
    full = dict(zip(refs, complete(scope, refs, cwd, not writing)))
    refs = [r for r in refs if not known(full[r], within)]
    load_parents([full[r] for r in refs])
    return [r for r in refs if not known(_parents[full[r]], within)]


def outside_proposals(scope, found, cwd):
    """勧めのうち、担当の外のものの (動詞, 対象のリスト)。"""
    found = [(v, refs) for v, refs in found if v in VERBS and not (scope["backlog"] and v in BACKLOG_VERBS)]
    foreign = outside(scope, list(dict.fromkeys(r for _, refs in found for r in refs)), cwd)
    return [(verb, hit) for verb, refs in found if (hit := [r for r in refs if r in foreign])]


# ---- GitHub の今の状態 ----


_down = False


def fetch(refs, comments=()):
    """PR と Issue の今の状態を GitHub に聞く。{ref: {state, title, parent, comments}} を返し、読めなかったものは入れない。

    ユーザーやほかのセッションもマージし、自分のマージもループの変数で打つことがあるので、会話記録のコマンドからは
    決めない。state は OPEN・DRAFT・CLOSED・MERGED。リポジトリは読めて番号が無いものは MISSING。
    """
    global _down
    refs = [r for r in dict.fromkeys(refs) if ref_url(r)]
    found = {}
    for start in range(0, 0 if _down else len(refs), GH_BATCH):
        batch = refs[start : start + GH_BATCH]
        fields = []
        for i, ref in enumerate(batch):
            path, number = ref.rsplit("#", 1)
            owner, repo = path.split("/")
            more = " comments(last: 50) { nodes { body } }" if ref in comments else ""
            fields.append(
                f'p{i}: repository(owner: "{owner}", name: "{repo}") {{ issueOrPullRequest(number: {number}) {{ '
                f"... on PullRequest {{ state isDraft title }} "
                f"... on Issue {{ state title parent {{ number repository {{ nameWithOwner }} }}{more} }} }} }}"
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
            # 読めないリポジトリが混ざると終了コードは 1 だが、ほかの分は data に入る。
            data = json.loads(result.stdout).get("data") or {}
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
            # 繋がらないときに残りも待つと、フックの時間を使い切る。同じフックの中では、もう聞かない。
            _down = True
            break
        for i, ref in enumerate(batch):
            repo = data.get(f"p{i}")
            node = (repo or {}).get("issueOrPullRequest")
            if repo and not node:
                found[ref] = {"state": "MISSING", "title": "", "pr": False, "parent": None, "comments": []}
            elif node:
                parent = node.get("parent")
                found[ref] = {
                    "state": "DRAFT" if node["state"] == "OPEN" and node.get("isDraft") else node["state"],
                    "title": node.get("title") or "",
                    "pr": "isDraft" in node,
                    "parent": f"{parent['repository']['nameWithOwner']}#{parent['number']}" if parent else None,
                    "comments": (node.get("comments") or {}).get("nodes") or [],
                }
    return found


def refresh(session_id, refs, comments=()):
    """fetch と同じものを返し、見た状態を次のフックのために残す。マージ済みは戻らないので聞き直さない。"""
    seen = last_seen(session_id)
    merged = {"state": "MERGED", "title": "", "pr": True, "parent": None, "comments": []}
    infos = {r: merged for r in refs if seen.get(r) == "MERGED"}
    infos.update(fetch([r for r in refs if r not in infos], comments))
    seen.update({r: info["state"] for r, info in infos.items()})
    save_json(session_id, "seen", seen)
    return infos


def last_seen(session_id):
    return load_json(session_id, "seen", {})


def progress_note(session_id, info):
    """自分の状況のコメントの「状態:」の行。無ければ空。"""
    note = ""
    for node in info["comments"]:
        body = str(node.get("body") or "")
        first = body.split("\n", 1)[0]
        if first.startswith("状況:") and session_id in first:
            m = re.search(r"^[-*]?\s*状態[:：]\s*(.+)$", body, re.MULTILINE)
            note = m.group(1).strip() if m else ""
    return note


def movable(session_id, scope, infos, candidates):
    """担当の Issue のうち、開いていて、返事や依存を待っていないもの。"""
    found = {}
    for ref in candidates:
        info = infos.get(ref)
        if not info or info["pr"] or info["state"] != "OPEN":
            continue
        note = progress_note(session_id, info)
        if not WAITING.search(note):
            found[ref] = note or ("進行中" if scope["claimed"].get(ref) else "頼まれて、まだ着手していない")
    return found


def movable_candidates(scope, waiting):
    """着手しているものと、着手を頼まれて、その確認を聞いていない（waiting に無い）もの。"""
    claimed = [r for r, held in scope["claimed"].items() if held]
    ordered = [r for r in scope["ordered"] if ref_url(r) and r not in scope["claimed"] and r not in scope["prs"]]
    ordered = [r for r in ordered if not known(r, waiting)]
    return [r for r in dict.fromkeys([*claimed, *ordered]) if not known(r, scope["refused"])]


STATE_NAMES = {"OPEN": "開いている", "DRAFT": "下書き", "CLOSED": "閉じた", "MERGED": "マージ済み"}


def with_owner(scope, ref):
    """「repo#番号」に、担当に出てくる同じ名前のリポジトリの持ち主を補う。"""
    path, number = ref.rsplit("#", 1)
    if "/" in path or not path:
        return ref
    paths = [*scope["repos"].values(), *(r.rsplit("#", 1)[0] for r in owned(scope))]
    return next((f"{p}#{number}" for p in paths if p.rpartition("/")[2].lower() == path.lower()), ref)


def listing(session_id, scope, everything=False, mentioned=True):
    """担当の一覧の文。everything でなければ、開いているものと、状態を読めなかったものだけを並べる。

    ユーザーが挙げただけのものは数が多く、推測で補ったリポジトリも混ざるので、後に挙げたものから MAX_MENTIONED 件にする。
    """
    claimed = list(scope["claimed"])
    issues = [r for r in scope["issues"] if r not in claimed]
    named = list(dict.fromkeys(with_owner(scope, r) for r in [*scope["asked"], *scope["named"]])) if mentioned else []
    named = [r for r in named if ref_url(r) and not known(r, owned(scope))]
    if not everything:
        named = named[-MAX_MENTIONED:]
    infos = refresh(session_id, [*scope["prs"], *claimed, *issues, *named], comments=claimed)
    lines = []
    for title, refs in (
        ("このセッションで作った PR", scope["prs"]),
        ("着手の目印を付けた Issue", claimed),
        ("このセッションで立てた Issue（着手していない）", issues),
        ("ユーザーが発言で挙げたもの（上に無いもの。頼まれた作業とは限らない）", named),
    ):
        rows = []
        for ref in refs:
            info = infos.get(ref)
            state = info["state"] if info else ""
            if state == "MISSING" or (state in ("CLOSED", "MERGED") and not everything):
                continue
            words = [STATE_NAMES[state] if info else "状態を確かめられなかった"]
            if refs is claimed:
                note = progress_note(session_id, info) if info else ""
                words.append(f"状況: {note}" if note else "目印あり" if scope["claimed"][ref] else "目印を外した")
            if known(ref, scope["refused"]):
                words.append("ユーザーが止めた")
            rows.append(f"- {ref}（{'、'.join(words)}）{' ' + info['title'] if info and info['title'] else ''}")
        if (rows if refs is named else refs) or refs is scope["prs"]:
            shown = "" if everything else f"、うち終わっていないもの {len(rows)} 件"
            lines += [title + (f": {len(refs)} 件{shown}" if refs is not named else ""), *rows]
    if scope["refused"]:
        lines.append("ユーザーが止めたもの: " + "、".join(scope["refused"]))
    return "\n".join(lines)


def find_transcript(session_id):
    root = os.path.expanduser("~/.claude/projects")
    paths = glob.glob(os.path.join(glob.escape(root), "*", glob.escape(session_id) + ".jsonl"))
    return max(paths, key=os.path.getmtime) if paths else None


def main():
    parser = argparse.ArgumentParser(description="このセッションの担当の PR と Issue を、今の状態を付けて並べる。")
    parser.add_argument("session_id", nargs="?", default=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    parser.add_argument("--all", action="store_true", help="マージ済みと閉じたものも並べる")
    args = parser.parse_args()
    if not args.session_id:
        parser.error("セッションの ID を渡す（CLAUDE_CODE_SESSION_ID が無い）")
    transcript = find_transcript(args.session_id)
    if not transcript:
        sys.exit(f"セッション {args.session_id} の会話記録が ~/.claude/projects に無い")
    print(listing(args.session_id, read_scope(args.session_id, transcript), args.all))


if __name__ == "__main__":
    main()
