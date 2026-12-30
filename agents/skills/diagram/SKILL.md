---
name: diagram
description: README・ドキュメント・PR・Issue・記事に載せる図とグラフの作り方。図の種類から元データの書き方（Mermaid・D2・Python で書く SVG）を選び、SVG か PNG に書き出して確かめる。フロー図・構成図・全体像・時刻の帯・棒グラフなどを新しく作るとき、「図表を作って」「図にして」と頼まれたとき、既にある図を直すときに参照する。スライドの図と Artifact のページの図には使わない。
---

# diagram

図の元データをテキストで書き、そこから SVG か PNG を作る手順である。図は一度作った後に何度も直されるので、
座標を触らずに直せて、差分で変更を読める書き方を選ぶ。

## 書き方を選ぶ

| 図                                                       | 元データ                                       | README・docs・PR・Issue | 記事 |
| -------------------------------------------------------- | ---------------------------------------------- | ----------------------- | ---- |
| 箱が 10 個くらいまでで、枠で囲まないフロー図             | README などは Mermaid、記事は D2               | コードブロック          | PNG  |
| それより箱が多い図、枠で囲む図、構成図、枠を並べた全体像 | D2                                             | SVG                     | PNG  |
| 位置そのものに意味がある図（時刻の帯など）               | SVG を書き出す Python スクリプト               | SVG                     | PNG  |
| 棒グラフなどのデータの図                                 | 同上。形と配色は dataviz の skill があれば従う | SVG                     | PNG  |
| 項目の対応や比較                                         | Markdown の表                                  | 表                      | 表   |

- 置き場所が依頼にも文脈にも無ければ、会話の中に図を表示する道具で見せ、ファイルを作らない。項目の対応は Markdown の表で書く。
  表示する道具が無ければ、上の表の README の列で描いてファイルを渡す。載せる先が後で決まったら、上の表の書き方で描き直す
- PR と Issue の本文に画像を載せるときは、本文に `![<要点>](./<名前>.svg)` と書き、`gh` に `--attach ./<名前>.svg` を渡す。
  `--attach` が使えなければ、コミットした図へのリンクを書く。添付するだけの図はコミットせず、元データを本文の `<details>` に入れる
- 既にある図を直すときは、その図の今の元データとスクリプトを使う。D2 への描き直しは頼まれたときだけにする
- `d2` が無いマシンでは勝手に入れない。無いことを伝え、Mermaid か Python の SVG で描く

## Mermaid

GitHub が使う Mermaid のバージョンはこちらで選べず、配置と配色は後から変わりうる。色や位置に意味を持たせず、
矢印のラベルと箱の文字だけで読める図にする。

## D2

自動配置は D2 に同梱の TALA を使う。ほかの配置（dagre と ELK）は、枠をまたぐ線が途中の枠や見出しに重なりやすい。
配置の設定をファイルの先頭に書いておくと、次に直す人がオプションを知らなくても同じ配置で描ける。

```d2
vars: {
  d2-config: {
    layout-engine: tala
    pad: 20
  }
}
classes: {
  # 担い手や種類ごとに 1 つ作り、色は class だけで決める
  bot: {style: {fill: "#f6f8fa"; stroke: "#57606a"; border-radius: 8; font-color: "#1f2328"; bold: false}}
  human: {style: {fill: "#ddf4ff"; stroke: "#0969da"; border-radius: 8; font-color: "#1f2328"; bold: false}}
  branch: {style: {fill: "#dafbe1"; stroke: "#1a7f37"; border-radius: 16; font-color: "#1f2328"; bold: false}}
  band: {label.near: top-left; style: {fill: "#f6f8fa"; stroke: "#d0d7de"; border-radius: 10; font-color: "#1f2328"; font-size: 18; bold: false}}
}
(** -> **)[*].style: {stroke: "#57606a"; font-color: "#57606a"}

# 枠を縦 1 列に積む
grid-columns: 1
grid-gap: 40

ci: CI を通すまで {
  class: band
  direction: right
  pr: "PR を作る\n平日 10:00" {class: bot}
  run: CI {class: bot}
  fix: 担当が直す {class: human}
  pr -> run
  run -> fix: 落ちた
  fix -> run: 直した
}
merge: マージしてから {
  class: band
  direction: right
  who: 担当がマージする {class: human}
  main: main {class: branch}
  who -> main
}
ci.run -> merge: 通った
```

- 枠を並べる図には `grid-columns: 1` を書く。無いと枠の幅と位置がそろわず、枠が多いと上下左右に散らばる。枠の無い図ではこの 2 行を外す
- 枠をまたぐ線は相手の箱ではなく枠につなぐ。箱につなぐと、線が途中の枠の中を横切ることがある
- 箱の座標（`top`・`left`）は書かない。1 か所の変更でほかの箱の位置も直すことになる。位置を決めたい図なら Python で描く
- SVG では `bold: false` にする。D2 は日本語のフォントを SVG に埋め込まないので、ブラウザでは英数字だけが太字になる。
  PNG だけに書き出す図なら太字を使ってよい
- 箱を足すと、ほかの箱の位置が大きく変わることがある。直した後も全体を見直す

## Python で書く SVG

- データ（時刻、値、ラベル）をスクリプトの先頭にまとめ、描く処理と分ける。値を直すときに座標を触らずに済む
- 標準ライブラリだけで書き、文字は `xml.sax.saxutils.escape` を通す
- `font-family` に `"Hiragino Sans", "Noto Sans JP", "Yu Gothic", sans-serif` のように複数の OS の日本語フォントを並べ、
  背景に白い四角を敷く。背景が透明だと、GitHub のダークモードで文字が読めない

## 書き出す

```bash
d2 <名前>.d2 <名前>.svg
d2 <名前>.d2 <名前>.png
rsvg-convert -z 2 <名前>.svg -o <名前>.png
```

`rsvg-convert` は Python で書いた SVG を PNG にするときに使う。D2 の PNG は `d2` で直に作る。`rsvg-convert` が無ければ
ヘッドレスの Chrome で撮り、`--window-size` を SVG の大きさに合わせる。合わせないと端が切れる。

元データ（`.d2` か `.py`）は、書き出した画像と同じディレクトリに置き、一緒にコミットする。リポジトリに図の置き場所の決まりが
あれば従う。画像だけを残すと、次に直す人が描き直すことになる。D2 の SVG は 1 行なので、レビューでも元データを見る。

## 確かめる

書き出した画像を開いて見る。SVG を貼るなら、読み手と同じくブラウザで開いた表示も見る。自動配置でも次は起きる。

- 日本語が □ になっている。D2 も `rsvg-convert` もエラーを出さない。そのマシンに日本語のフォントが無いことを、ユーザーに伝える
- 文字と線、枠の見出しと線が重なっている
- 別の意味の線が途中まで重なり、どちらのラベルか分からない
- 横に長く、本文の幅に縮むと文字が読めない。枠の中の `direction` を変えるか、図を分ける

貼るときは代替テキストに図の要点を書く。
