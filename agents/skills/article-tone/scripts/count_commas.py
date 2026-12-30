"""記事の地の文のうち、読点の無い文の割合を出す。

使い方: python3 count_commas.py <記事.md>...
ファイルごとに「ファイル名 文の数 読点の無い文の割合」を 1 行で出す。
数えるのは地の文の「。」「！」「？」で終わる文で、見出し・箇条書き・表・引用・
コード・:::note・details・画像・URL・HTML の行は除く。
"""

import re
import sys

EXCLUDED_LINE = re.compile(r"\s*([|#!>*-]|\d+\.|http|<)")
SENTENCE = re.compile(r"[^。！？]+[。！？]")


def count(text):
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    text = re.sub(r":::note.*?:::", "", text, flags=re.DOTALL)
    text = re.sub(r"<details>.*?</details>", "", text, flags=re.DOTALL)
    lines = [l.strip() for l in text.split("\n") if l.strip() and not EXCLUDED_LINE.match(l)]
    sentences = [s for l in lines for s in SENTENCE.findall(l)]
    without = sum(1 for s in sentences if "、" not in s)
    return len(sentences), without


def main(paths):
    for path in paths:
        with open(path, encoding="utf-8") as f:
            n, without = count(f.read())
        ratio = 100 * without / n if n else 0
        print(f"{path} {n} {ratio:.0f}%")


if __name__ == "__main__":
    main(sys.argv[1:])
