# dotfiles-v2

## Installation

```sh
bash -c "$(curl -L g.oftn.lv/dtfls)"
```

リポジトリは `DOTPATH`、無ければ `~/.dotfiles` に clone する。`dotfiles` コマンドも同じ順に checkout を探し、どちらにも
無いときだけ、最後にプレイブックを流した checkout（`~/.local/state/dotfiles/applied.json` の記録）を使う。

## 固定バージョン

ロールが入れるツールの多くは、ロールの `vars/main.yml` に書いたバージョンで固定する。プレイブックはどのマシンでも
固定したバージョンを入れるので、固定値を上げてマージしない限り、マシンごとにバージョンがずれない。
`dotfiles update` が上げる uv・nvm・Homebrew などは固定せず、マシンごとに上がる。

固定値の前の行に `# dotfiles: tags <URL> [接頭辞]` の目印を付けると、`dotfiles check` はこのマシンに入っている
バージョンを公開から 7 日経った最新と比べて知らせる。固定値は `dotfiles bump` で上げる。流すステップは `--steps` で選ぶ。

| ステップ | すること                                                                                                                                      |
| -------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `write`  | 目印のある固定値を、公開から 7 日経った最新に書き換える。このマシンに入っていないものも上げる。変数名を並べると、それだけを上げる             |
| `pr`     | 書き換えた固定値を `feature/pins-bump-<日付>` にコミットし、push して PR を作る。`--merge` を付けると、CI を待ってマージし、master を取り込む |
| `apply`  | プレイブックを流す。yomiyasu のようにプレイブックだけでは入れ替わらないものは、続けてその手順も流す                                           |

```sh
dotfiles bump --dry-run            # 上がるものを表示するだけ
dotfiles bump                      # write だけ
dotfiles bump --steps pr           # 書き換えた分を PR にする
dotfiles bump --steps all --merge  # 書き換えから、PR、マージ、プレイブックまで通しで流す
dotfiles bump --steps apply        # PR をマージした後に、ほかのマシンで流す
```

`pr` と `apply` は master の上でだけ流れ、master が origin/master より遅れていれば `git pull --ff-only` で取り込んでから
流す。origin/master に無いコミットが master にあるときは止まる。`pr` は、固定値の行のほかに変更があるときと、固定値を
上げる PR がまだ開いているときも止まる。マージしていない固定値をこのマシンだけに入れないよう、`apply` は `ansible/` か
agent-config にコミットしていない変更があると止まる。同じ理由で、`write` や `pr` の後に続けて `apply` を流すには、`pr` と `--merge` が
要る。上げるものが無いときも `apply` は流す。

固定値が最新より古いものは、`dotfiles update`（シェルを開いたときの質問を含む）でも `p` で選べ、`a`（all）にも入る。選ぶと、
知らせた固定値の名前を付けて `dotfiles bump --steps all --merge` を流す。上げる先は bump がその場で取り直した最新なので、
知らせたバージョンより新しいことがある。CI を待ってマージするまで、そのシェルは使えない。

続くグループは、前のグループで済んでいれば流さない（bump はマージの後にプレイブックも流す）。`p` が失敗か中断で
終わったら、その回の dotfiles の適用は流さない。bump は固定値のブランチや書き換えた固定値を残して止まりうるためで、
同じ理由で、checkout が既定ブランチ以外にあるときと `ansible/` か agent-config にコミットしていない変更があるときは、update は適用を出さない。

## Agent への指示と skill

Claude Code・Codex・Antigravity CLI に配る指示・skill・フック・設定は、[agent-config](https://github.com/april418/agent-config) が
配置処理ごと持つ。`agents` ロールは、無ければ `~/.agent-config` に clone し、手元にあるコミットの配置処理を流す。
何をどこへ置くか、キャラクターやプラグインの扱いは、agent-config の README にある。

プレイブックは agent-config を pull しない。`dotfiles check` が dotfiles と並べて遅れと未適用を知らせ、`dotfiles update` の `d` と
`dotfiles bump --steps apply` が pull してからプレイブックを流す。clone できなければ、Agent への配置だけを飛ばして知らせ、
`dotfiles check` にも出し続ける。

yomiyasu のバージョン（`claude_yomiyasu_version`）は、ほかの固定バージョンと同じ手順で上げるため、
`ansible/roles/agents/vars/main.yml` に置いて agent-config に渡す。

Claude Code・Codex・Antigravity CLI の本体は、このリポジトリの `claude`・`codex`・`antigravity` ロールが入れる。

## AWS CLI

`awscli` ロールは AWS CLI v2 を固定バージョンでインストールする。公式の `install.sh` にバージョンを渡し、
`~/.local/share/aws-cli`（`XDG_DATA_HOME` があればその下）へ入れて、`~/.local/bin/aws` から起動する。
Linux では、`install.sh` が使う `unzip` と `gpg` を先に sudo でパッケージから入れる。

`~/.local/bin` は PATH の末尾にあるので、Homebrew や OS のパッケージで入れた別の `aws`
（`/opt/homebrew/bin`、`/usr/local/bin`、`/usr/bin`、`/snap/bin` など）があると、そちらが使われる。
固定したバージョンを使うときは、別の `aws` を取り除く。

`aws update` などで固定より新しいバージョンが入っていれば、そのまま使う。固定より古いバージョンへ戻すときは、
`~/.local/share/aws-cli` と `~/.local/bin/aws`、`~/.local/bin/aws_completer` を取り除いてからプレイブックを流す。

## Codex CLI

`codex` ロールは Codex CLI（`@openai/codex`）を固定バージョンでインストールする。
配置先は `~/.local/share/codex`（`XDG_DATA_HOME` があればその下）で、
`~/.local/bin/codex` から起動する。ChatGPT アプリ同梱版とは別に管理する。
Node.js が無い、または古い場合はインストールをスキップして知らせるので、
nvm で対応する Node.js を入れてから流し直す。

## Antigravity CLI

`antigravity` ロールは Google の Antigravity CLI（`agy`）を固定バージョンでインストールする。GitHub のリリースのバイナリを
`~/.local/share/antigravity-cli/<バージョン>`（`XDG_DATA_HOME` があればその下）へ入れ、`~/.local/bin/agy` から起動する。
公式の `install.sh` はバージョンを選べず、最後にシェルの設定を書き換えうるので使わない。`install.sh` で入れた
`~/.local/bin/agy` があれば、プレイブックが置き換える。

`agy` は起動中に自分を最新のバージョンへ置き換える。固定したバージョンから動かないよう、`~/.local/bin/agy` は環境変数
`AGY_CLI_DISABLE_AUTO_UPDATE=true` を付けて本体を起動するスクリプトにしている。この変数は公式の文書に載っておらず、根拠は
[上流の Issue](https://github.com/google-antigravity/antigravity-cli/issues/1046) と Homebrew の cask の定義である。

バージョンは `agy update` ではなく `dotfiles bump` で上げる。プレイブックは新しいバージョンを入れた後に古いバージョンを消すので、
動いている `agy` は先に終える。

`agy update` を流すと、本体の中身が固定したバージョンとずれることがある。`dotfiles check` は起動スクリプトに書かれたパスから
バージョンを読むので、このずれを検出しない。固定したバージョンへ戻すときは、
`~/.local/share/antigravity-cli/<バージョン>` を取り除いてからプレイブックを流す。

`agy remote-control start` が登録する常駐サービスはバージョンごとの本体のパスを直に指している可能性がある（未確認）。
指していれば、プレイブックが古いバージョンを消した後にサービスが起動できなくなる。このサービスを使っているなら、
バージョンを上げた後に `agy remote-control stop` と `agy remote-control start` を流し直す。

`~/.local/bin` は PATH の末尾にあるので、Homebrew や古い Antigravity のデスクトップアプリが入れた別の `agy` が PATH にあると、
そちらが使われる。固定したバージョンを使うときは、別の `agy` を取り除く。
