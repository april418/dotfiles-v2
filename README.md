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
上げる PR がまだ開いているときも止まる。マージしていない固定値をこのマシンだけに入れないよう、`apply` は `ansible/` に
コミットしていない変更があると止まる。同じ理由で、`write` や `pr` の後に続けて `apply` を流すには、`pr` と `--merge` が
要る。上げるものが無いときも `apply` は流す。

固定値が最新より古いものは、`dotfiles update`（シェルを開いたときの質問を含む）でも `p` で選べ、`a`（all）にも入る。選ぶと、
知らせた固定値の名前を付けて `dotfiles bump --steps all --merge` を流す。上げる先は bump がその場で取り直した最新なので、
知らせたバージョンより新しいことがある。CI を待ってマージするまで、そのシェルは使えない。

続くグループは、前のグループで済んでいれば流さない（bump はマージの後にプレイブックも流す）。`p` が失敗か中断で
終わったら、その回の dotfiles の適用は流さない。bump は固定値のブランチや書き換えた固定値を残して止まりうるためで、
同じ理由で、checkout が master 以外にあるときと `ansible/` にコミットしていない変更があるときは、update は適用を出さない。

## Agent ごとに配るもの

Claude Code・Codex・Antigravity CLI（`agy`）への指示は、`ansible/roles/claude/files/` の同じファイルから作る。
このファイルを直してプレイブックを流すと、3 つの Agent への指示がまとめて更新される。

Claude Code にはすべてを配る。Codex と `agy` には Claude Code の機能が無いと使えないものを除いて配る。
`agy` は常に読める指示の量にも上限があるので、Codex よりも配るものが少ない。

| 配るもの                                                           | Claude Code | Codex            | `agy`                |
| ------------------------------------------------------------------ | ----------- | ---------------- | -------------------- |
| 共通の指示（言語や承認の取り方など、どのプロジェクトでも守ること） | 配る        | 配る             | 3 つの節を除いて配る |
| 選んだキャラクターの口調                                           | 配る        | 配る             | 配る                 |
| コードコメントの書き方と、覚えておくことの置き場所の規則           | 配る        | 配る             | 配らない             |
| skill（コミットや PR の作成などの手順）                            | 配る        | 一部を除いて配る | Codex と同じ         |
| subagent の定義                                                    | 配る        | 一部を除いて配る | 配らない             |
| フック（規則に反するコマンドを止めるスクリプトなど）               | 配る        | 一部を除いて配る | 配らない             |

### Codex に配らないもの

- `orchestrate`・`rule-inventory`・`token-usage` の skill。Claude Code の subagent、メモリ、会話の記録を使う手順である
- `explore.md` の subagent。Claude Code に組み込まれた subagent のモデルを変えるだけの定義である
- Claude Code の会話の記録を読むフック、上の skill のためのフック、利用枠の消費率を記録する `usage-limit-log`

### `agy` に配らないもの

- 共通の指示のうち「作業の途中で発言が届いたとき」「判断ログ」「サブエージェント」の節。`agy` に配っていない skill・フック・subagent を使う手順である
- コードコメントの書き方と、覚えておくことの置き場所の規則。`agy` が常に読む指示には合計 20,000 トークンの枠があり、
  足すとプロジェクトごとの指示に使える分がほとんど残らない。代わりに、必要になったら Claude Code 用に置いたファイルを開くよう、共通の指示に書いている
- subagent の定義とフック。`agy` の形式に直す処理を、このリポジトリに用意していない

### 置き場所

| 配るもの                 | Claude Code                                     | Codex                     | `agy`                                                                |
| ------------------------ | ----------------------------------------------- | ------------------------- | -------------------------------------------------------------------- |
| 共通の指示               | `~/.claude/CLAUDE.md`                           | `~/.codex/AGENTS.md`      | `~/.gemini/GEMINI.md`                                                |
| 選んだキャラクターの口調 | `~/.claude/rules/character.md`                  | `~/.codex/AGENTS.md` の中 | `~/.gemini/config/rules/` の `character.md` と `character-common.md` |
| コードコメントなどの規則 | `~/.claude/rules/`                              | `~/.codex/AGENTS.md` の中 | —                                                                    |
| skill                    | `~/.claude/skills/`                             | `~/.agents/skills/`       | `~/.agents/skills/`                                                  |
| subagent の定義          | `~/.claude/agents/`                             | `~/.codex/agents/`        | —                                                                    |
| フック                   | `~/.claude/hooks/` と `~/.claude/settings.json` | `~/.codex/hooks.json`     | —                                                                    |

配るものを変えるときは、次の一覧を直す。

- Codex: `ansible/roles/codex/vars/main.yml` の `codex_shared_skills`（配る skill）、`codex_shared_hooks`（配るフック）、`codex_excluded_agents`（配らない subagent）
- `agy`: `ansible/roles/antigravity/vars/main.yml` の `antigravity_excluded_sections`（配らない節）

## Codex / ChatGPT のグローバル指示

`codex` ロールは `~/.codex/AGENTS.md` にグローバル指示を配置する。
`CODEX_HOME` が設定されていれば、そのディレクトリに配置する。
次の原本を連結し、Codex 向けの環境差の説明を添えて生成する。

- `ansible/roles/claude/files/AGENTS.md`
- `ansible/roles/claude/files/rules/*.md`（ファイル名順）
- `ansible/roles/claude/files/characters/<選択した名前>.md`

原本は分割したまま管理できる。生成したファイルには規則の本文が入るため、
Codex が参照先を開くかどうかに依存しない。rules の削除やキャラクターの変更も再生成時に反映する。
既存の配置先を更新するときは Ansible がバックアップを残す。

Codex CLI と Codex / ChatGPT デスクトップの、新しいチャットから適用される。
グローバル指示を読むための追加プラグインは不要。
Claude Code の権限設定は Codex には適用されない。hook と subagent は下のとおり同じロールで Codex にも渡す。
skill など、収録していない Claude 側のファイルは、存在して利用できる場合だけ参照する。

`dotfiles character set <名前>` は Claude Code のキャラクターを配置した後、
Codex と Antigravity CLI のグローバル指示も再生成する。`none` を選ぶと、どれもキャラクターを使わない。
この処理では Codex CLI・Node.js・Antigravity CLI をインストールしない。

同じロールで Codex CLI（`@openai/codex`）も固定バージョンでインストールする。
配置先は `~/.local/share/codex`（`XDG_DATA_HOME` があればその下）で、
`~/.local/bin/codex` から起動する。ChatGPT アプリ同梱版とは別に管理する。
Node.js が無い、または古い場合はインストールをスキップして知らせるので、
nvm で対応する Node.js を入れてから流し直す。

同じロールで、Claude Code のプラグインと同じ yomiyasu の skill を Codex にも置く（[Claude Code のプラグイン](#claude-code-のプラグイン)）。
`claude_yomiyasu_version` のタグを `~/.local/share/yomiyasu`（`XDG_DATA_HOME` があればその下）に浅く clone し、
Codex がユーザー全体の skill を探す `~/.agents/skills/yomiyasu` を、その中の `skills/yomiyasu` へのリンクにする。
置き場は `CODEX_HOME` を設定していても変わらない。ChatGPT アプリ同梱の codex も同じ場所を読むので、
Codex CLI を入れられなかったときも置く。skill の名前は Codex でも `yomiyasu:yomiyasu` になる
（skill のフォルダにある `.codex-plugin/plugin.json` による）。Codex は skill の変化を自分で拾い、
一覧に出てこなければ Codex を起動し直す。一覧に載ったかは、モデルを呼ばずに数えられる。
1 なら載っていて、0 なら載っていない。グローバル指示にも `yomiyasu:yomiyasu` の文字があるので、一覧の行の形で数える。

```sh
codex debug prompt-input | grep -c -F -e '- yomiyasu:yomiyasu: '
```

同じロールで、Claude Code に配る skill のうち `codex_shared_skills`（`ansible/roles/codex/vars/main.yml`）に挙げたものを
Codex にも見せる。`~/.agents/skills/<名前>` を、`claude` ロールが置いた `~/.claude/skills/<名前>` へのリンクにするので、
プレイブックを流すたびに Claude Code と同じバージョンになる。frontend-design は `claude` ロールがプラグインで入れ、
`~/.claude/skills` には無いので、`claude_frontend_design_skill_url` の SKILL.md を
`~/.local/share/dotfiles/codex-skills/frontend-design/`（`XDG_DATA_HOME` があればその下）に取り、そこへリンクする
（`codex_shared_skill_sources`）。Claude Code の subagent と worktree の分離を前提にした
`orchestrate` と、Claude Code のメモリを見る `rule-inventory` は入れていない。
skill の中の `AskUserQuestion` などの名前は、グローバル指示の冒頭にあるとおり Codex が読み替える。
Claude Code の skill を足したり改名したり消したりしたら、Codex に見せるかを決めて `codex_shared_skills` も直す。
`claude` ロールは古い `~/.claude/skills/<旧名>` を消さず、一覧から外しても `~/.agents/skills` のリンクは残るので、
どちらも `evacuate` で退避する。古いコピーが残っていると、知らせずにそれへリンクする。

`~/.agents/skills` の yomiyasu と `codex_shared_skills` の名前に、リンクではないフォルダ（`npx skills add -g` で入れたものや、
下の取り込みが写したものなど）があれば、置き換えずに知らせる。`evacuate` で退避してから流し直す。
別の場所へのリンクと壊れたリンクは、流すたびに張り替える。リンク元の無い skill は、置かずに知らせる。

同じロールで、Claude Code の hook のうち `codex_shared_hooks`（`ansible/roles/codex/vars/main.yml`）に挙げたものを
`~/.codex/hooks.json`（`CODEX_HOME` があればその下）に登録する。登録は `ansible/roles/claude/files/settings.json` の `hooks` から作り、
コマンドは `claude` ロールが置いた `~/.claude/hooks/` のスクリプトをそのまま指すので、スクリプトの更新は Codex にも届く。
Codex はシェルのツールを `Bash` という名前で hook に渡すので、matcher も Claude Code と同じものが当たる。
`reply-language-guard.py` と `claim-evidence-guard.py` は Claude Code の会話記録の形を読むので入れていない。`orchestrate-slots-guard.py` と
`orchestrate-scope-guard.py` も同じ理由に加え、Codex に見せない `orchestrate` の作業を見るものなので入れていない。
`rule-inventory-notice.py` も、Codex に見せない skill を勧めるので入れていない。hook を足したり改名したりしたら、
Codex に登録するかを決めて `codex_shared_hooks` も直す。一覧の名前が `settings.json` の hook に無ければ、登録せずに知らせる。
Codex は信頼した hook だけを走らせる。信頼はスクリプトの中身ではなく、`hooks.json` の中の位置（イベントと、その中の組と hook の順番）と、
matcher・コマンド・`statusMessage`・`timeout` といった登録の内容で覚える。登録が変わった hook は Codex で信頼し直すまで走らず、
共有する hook を既存のものより前に足すと、後ろの hook も位置がずれて信頼し直しになる。`hooks.json` を書き換えたときは
プレイブックが知らせる。`hooks.json` はこのロールが書くので、Codex で足した hook は流すたびに消える（前の内容は Ansible のバックアップに残る）。
Codex はフックの `additionalContext` が上限を超えると、全文をファイルに保存し、先頭と末尾の抜粋と保存先をモデルに渡す。
既定の上限は概算 2,500 トークンで、4 バイトを約 1 トークンとして数える。
会話の要約後と resume 時に判断ログを復元する `reload-claude-md.sh` には、Codex 側で `additionalContextLimit: 9000` を設定する。
これでフックが返す最大 9,000 文字が収まる。フックは状態ファイルの `## 決まった前提` 節を先に載せ、残りの枠に
ほかの本文の新しい側を載せる。収まらない分は省き、省いたことと、元のファイルを読むことをモデルに伝える。

同じロールで、`ansible/roles/claude/files/agents/*.md` を Codex の subagent（`~/.codex/agents/<名前>.toml`）にする。
frontmatter の `name` と `description`、本文を写し、`tools` と `model` は写さないので、ツールと権限は呼び出したセッションのものになる。
`researcher` にはファイルを書き換えず、コマンドも実行しないよう指示する。Claude Code では `tools` でも制限するが、
Codex では指示による制限であり、ツール自体を制限するわけではない。
`explore.md` は Claude Code の組み込みの Explore を Haiku で動かすための上書きで、Codex では役目が無いので
`ansible/roles/codex/vars/main.yml` の `codex_excluded_agents` で外している。
frontmatter が無いか、`name` か `description` が無い md は、agent にせずに知らせる。
md を消したり改名したりしても `~/.codex/agents/` の toml は残るので、`evacuate` で取り除く。

Codex / ChatGPT デスクトップの Settings → Import にある Claude Code からの取り込みも、`~/.claude/skills` の
直下のフォルダを、`orchestrate` や `synced/`・`.trash/` まで含めて `~/.agents/skills` へ写す。写した SKILL.md では、
単語としての `claude`（`Claude Code`・`claude-code` など）が `Codex` に、`CLAUDE.md` が `AGENTS.md` に置き換わる（`~/.claude/` も `~/.Codex/` になる）。
取り込みは同じ名前のフォルダやリンクがあれば写さないので、写したものは古いまま残り、このロールのリンクも上書きされない
（[openai/codex#55903](https://github.com/openai/codex/issues/55903)）。一方、取り込める項目を数えるときはリンクを
フォルダとみなさないので、リンクにした skill も Import の画面に取り込める項目として出続ける。skill はこのロールのリンクで渡し、
取り込まない。取り込むと、手で取り込んでも自動更新でも、退避した `orchestrate`・`synced/`・`.trash/` の写しがまた写される。
取り込みが写した skill は、次の順に片付ける。先に自動更新を止めないと、退避した写しが次の自動更新で戻る。

1. Settings → Import の自動更新（文書の「Keep imported work in sync」）を切るか、取り込む項目から skill を外す
2. `~/.agents/skills` にある、取り込みが写したフォルダ（写した skill と `orchestrate`・`synced/`・`.trash/`）を `evacuate` で退避する
3. プレイブックを流す

取り込みは skill のほかにも次のものを写し、どれも Codex で効く。上の 1. で自動更新を切ってから片付ける。

| 取り込みの項目 | 写す先                                                                     | 片付け                                                                                                                                                                      |
| -------------- | -------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| CONFIG         | `~/.codex/config.toml` の `[shell_environment_policy]`                     | 節ごと消す。`settings.json` の `env` から `inherit = "core"` で写すので、Codex のシェルが引き継ぐ環境変数が PATH・HOME・LANG など 11 個に絞られる                           |
| HOOKS          | `~/.codex/hooks.json` と `~/.codex/hooks/`（スクリプトの写し）             | プレイブックが `hooks.json` を書き換えた後に `~/.codex/hooks/` を `evacuate` で退避し、Codex で hook を信頼し直す。先に退避すると、古い `hooks.json` が無いスクリプトを指す |
| SUBAGENTS      | `~/.codex/agents/<名前>.toml`                                              | プレイブックが上書きする。`codex_excluded_agents` に挙げた md は toml を置かないので、写されたら `evacuate` で退避する                                                      |
| projects       | 各リポジトリ直下の `AGENTS.md`（`.claude/CLAUDE.md` を語を置き換えた写し） | `evacuate` で退避する。取り込みは無いか空のときだけ書くので、残すと古いまま読まれ続ける                                                                                     |

取り込みは `hooks.json` や同じ名前の agent の toml が既にあれば書かないので、このロールが置いたものは上書きされない。
このロールが置かない agent（`codex_excluded_agents`）は、取り込みが写すと Codex に出て、プレイブックを流しても残る。

ブラウザ版 ChatGPT はローカルファイルを自動では読み込まない。
全チャットに適用する指示は Settings → Personalization の Custom instructions に設定する。
ローカルの `AGENTS.md` とは自動同期されない。

仕様: [AGENTS.md](https://learn.chatgpt.com/docs/agent-configuration/agents-md)、
[デスクトップの Personalization](https://learn.chatgpt.com/docs/app/settings)、
[ChatGPT のカスタム指示](https://learn.chatgpt.com/docs/personalize)、
[skill の置き場](https://learn.chatgpt.com/docs/build-skills)、
[ほかのエージェントからの取り込み](https://learn.chatgpt.com/docs/import)。

## Claude Code のキャラクター

応答のキャラクターは `ansible/roles/claude/files/characters/` から 1 つ選び、
`~/.claude/rules/character.md` に置く。既定は `zundamon`、`none` でキャラクターを使わない。
選んだキャラクターは Codex と Antigravity CLI のグローバル指示にも入る。

まだ選んでいなければ、プレイブック（`install` を含む）がロールを流す前に名前を聞く。Enter で既定になる。
選んだキャラクターは `~/.local/state/dotfiles/claude-character.json`（`XDG_STATE_HOME` があればその下）に
記録され、次からは聞かずにそれを使う。選んでいたキャラクターのファイルを改名・削除すると、もう一度聞く。
新しいセッションから効く。

端末が無いときは聞かずに既定を選び、選んだものとして記録する。次に端末から流しても聞かない。
改名・削除で聞き直す場面でも、端末が無ければ既定に置き換え、そのことを表示する。

今のキャラクターと選べるものは `dotfiles character` で見る。選び直すときは `dotfiles character set` に名前を渡す。
名前を省くと一覧から聞く（Enter で今のまま）。

```sh
dotfiles character set pico
```

プレイブックに `-e claude_character=<名前>` を渡しても選べる。

キャラクターを足すときは次に従う。

- ファイル名は英小文字・数字・`-` だけにする。それ以外の名前は記録に残しても読めないため、
  選択肢に出さず、名前を渡してもプレイブックが止める
- `characters/zundamon.md` と同じく「プロフィール」「文末と言い回し」「場面ごとの反応」の節を書く。
  振る舞いの規則は `files/AGENTS.md` の「場面ごとの振る舞い」にあり、キャラクターのファイルは声だけを持つ
- 「場面ごとの反応」の場面の名前は `AGENTS.md` の表と揃える。反応の言葉が要らない場面は「入れない」と書く
- Antigravity CLI が 1 つのファイルから読む 24,000 バイトに収める。表の桁揃えの空白は配るときに詰めるので数えない。
  超えるとテストが落ちる

## Claude Code のプラグイン

`claude` ロールは、プラグインとそのマーケットプレイスを `~/.claude/settings.json` の `enabledPlugins` と
`extraKnownMarketplaces` に宣言する。宣言は `ansible/roles/claude/vars/main.yml` の `claude_plugin_settings` にあり、
`files/settings.json` の後に重ねる。

| プラグイン                                                                                                                                                  | 中身                                                                                                                                                                                 | バージョン                                                  |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------- |
| `yomiyasu@yomiyasu`（[nanaism/yomiyasu](https://github.com/nanaism/yomiyasu)）                                                                              | AI が書いた日本語を推敲する skill。名前を出したとき（`/yomiyasu:yomiyasu`、「yomiyasu で推敲して」）、スキルでの推敲をはっきり頼んだとき、CLAUDE.md などで使うよう指示したときに動く | `claude_yomiyasu_version`（タグで固定）                     |
| `frontend-design@dotfiles`（[anthropics/claude-plugins-official](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/frontend-design)） | UI を新しく作るときや作り直すときに、見た目の方向づけを示す skill                                                                                                                    | `claude_frontend_design_skill_url` の SHA（コミットで固定） |

anthropics/claude-plugins-official にはタグが無く、マーケットプレイスの `ref` では固定できない。そこでプレイブックは
`~/.local/share/dotfiles/claude-marketplace/`（`XDG_DATA_HOME` があればその下）に `dotfiles` という名前の
マーケットプレイスを書き、そこで frontend-design の取得元をコミット SHA で指す（vars の `claude_marketplace`）。
Claude Code はこのディレクトリを写さずにその場で読むので、残しておく。

どの文章を `explain-before-shorten` と `yomiyasu:yomiyasu` で推敲するかは、共有のグローバル指示（`files/AGENTS.md`）の「手順を持つ skill」の節が決める。
この節は Codex のグローバル指示にも入り、Codex には `codex` ロールが同じバージョンの skill を置く
（[Codex / ChatGPT のグローバル指示](#codex--chatgpt-のグローバル指示)）。

応答本文の言語は、フック `files/hooks/reply-language-guard.py` が見る。ツールのバッチの後（`PostToolBatch`）に、
まだ見ていない直近の応答本文（画面で要約に置き換わった合間の一文を含む）が英語ならそれを、英語の術語を漢字に置き換えた造語（version を「版」と書くなど）が
あればその語を名指しして、日本語の書き方に戻す一文を差し込む。最終応答（`Stop`）は英語のときだけ日本語で書き直させる。
造語は応答本文に加えて、Write と Edit で書いた文書（`.md`・`.markdown`・`.txt`・`.html`）の本文からも拾う。
拾うのはこのプラグインの lint（`installed_plugins.json` の `installPath` から読む）で、作業ディレクトリから上にたどった git の
最上位の `.yomiyasu-words/` を使う。`allow.txt` の語は名指しせず、`flag.txt` と `flag-patterns.txt` に当たった語は名指しし、`flag.txt` に使う語があれば添える。
lint の辞書に無い語（LLM の context を指す「文脈」、区分を指す「帯」、テスト用のモックやスタブを指す「偽の」、推測を指す「推す」など）は、全プロジェクトで見るよう
`files/hooks/yomiyasu-words/flag-patterns.txt` に書く。yomiyasu は 1 つのフォルダしか読まないので、フックがプロジェクトの一覧に重ねて渡す。
この一覧はフックの中でだけ効き、`/yomiyasu` で推敲するときの lint には入らない。プラグインが無いときは英語の検査だけをする。

何も調べていないのに「確かめました」と書き出した応答は、フック `files/hooks/claim-evidence-guard.py` が見つけて訂正させる。
対象は、書き出しの文が「確かめました」「確認しました」などと言い切っていて、ユーザーの発言の後に調べた結果がまだ 1 つも
返っていないものである。ツールの前の一文なら次の本文で訂正させ（`PostToolBatch`）、最終応答なら書き直させる（`Stop`）。
進行表の更新や `AskUserQuestion` の結果は調べた結果に数えない。次のものは見つけられない。

- 調べた結果が 1 つでも返った後の「確かめました」。失敗したコマンドや `Edit` の結果も 1 つに数える。その結果が裏付けになるかは、
  フックには分からない
- 「確かめた」と言わずに、調べていないことを事実として書いた文
- 書き出しより後ろの文と、会話記録で thinking の要約に置き換わった一文
- 作業の途中に届いた発言の直後の文。その発言より前の結果も、調べた結果に数える
- subagent の報告などの通知や、圧縮の要約から始まったターンの文。確かめた中身が、その通知や要約に入っていることがある
- ほかの `Stop` フックが続けさせた後の最終応答

「確かめた」の言い方は正規表現の一覧で拾うので、一覧に無い言い方も通る。前のターンで確かめたことを指す正しい文にも当たるので、
差し込む文では、その場合にはいつ何を見たかを書かせる。

フックが走るのは、文が画面に出た後である。画面の文を差し替える `MessageDisplay` は出る前に止める手段に
ならないので使っていない。デスクトップアプリは書きかけの文も受け取る設定（`--include-partial-messages`）で Claude Code を
起動している。この設定では、書きかけの文が元のまま先に届き、差し替わるのは完成したメッセージだけで、会話記録にも元の文が
残る（Claude Code 2.1.347 で実測）。
キャラクターの例文の書き出しは応答に写りやすいので、`files/characters/` の例文も「確かめました」で始めない。これはテストが確かめる。

プレイブックはプラグインを取得しない。宣言を読んだ Claude Code が、セッションの開始後にマーケットプレイスを
登録して（github のものはクローンして）プラグインを取得する。宣言だけの状態では、マーケットプレイスがまだ登録されて
いないので、`claude plugin install` も `claude plugin marketplace update` も not found で失敗する。セッションを待たずに
入れるときは、宣言と同じ source でマーケットプレイスを足してから入れる。

```sh
claude plugin marketplace add 'nanaism/yomiyasu#<claude_yomiyasu_version の値>'
claude plugin install yomiyasu@yomiyasu
claude plugin marketplace add "${XDG_DATA_HOME:-$HOME/.local/share}/dotfiles/claude-marketplace"
claude plugin install frontend-design@dotfiles
```

前に frontend-design の SKILL.md を `~/.claude/skills/frontend-design/` へ写していたマシンでは、そのディレクトリが残り、
同じ skill が 2 つ並ぶ。残っていればプレイブックが知らせるので、プラグインが入ったのを `claude plugin list` で確かめてから、
`evacuate` で取り除く。

```sh
evacuate -n frontend-design-skill ~/.claude/skills/frontend-design
```

yomiyasu の lint と check は Python 3 の標準ライブラリで動き、skill の `allowed-tools` により確認なしで実行される。
ファイルを渡したときに読むのは作業フォルダの中のものだけで、作業フォルダの外のものと、作業フォルダからのパスに
点で始まる部分（`.claude/` など）を含むものは、読まずに終了コード 2 で止まる。標準入力からは読める。
check は原稿の写しと記録を git の最上位の `.yomiyasu/`（環境変数 `YOMIYASU_STATE_DIR` で変えられる）に書き、
既定の場所では `.gitignore` も置くので git の管理には入らない。Python が無いと、検査を飛ばして目視で点検する。

入っているバージョン（`~/.claude/plugins/installed_plugins.json`）より新しいバージョンが公開から 1 週間たつと、`dotfiles check` が知らせる。
`claude_yomiyasu_version` を書き換えてプレイブックを流すと、
取得済みのマーケットプレイスの source が宣言と食い違い、プラグインは読み込まれなくなる（`claude plugin list` が
`failed to load` と `added but ignored` を出す）。前に別のバージョンや `ref` なしで足していたマシンに初めて配ったときも同じになる。
宣言のバージョンでマーケットプレイスを足し直してから、プラグインをそのバージョンに合わせる。足し直すだけではバージョンは変わらず、
足し直す前の `claude plugin update` は not found で失敗する。合ったかは `claude plugin list` の Version で確かめる。

```sh
claude plugin marketplace add 'nanaism/yomiyasu#<claude_yomiyasu_version の値>'
claude plugin update yomiyasu@yomiyasu
```

`dotfiles bump --steps apply` と `dotfiles update` の dotfiles の適用（`d`）は、プレイブックの後に `dotfiles after-apply` を流す。
これは入っているバージョンが固定値と違うときだけ、この 2 行を流す。固定値より新しいものも固定値に戻す（宣言と食い違うと読み込まれないため）。
プレイブックを手で流したときなど、適用の後もずれが残っていれば、`dotfiles check` の dotfiles の節に出て、`dotfiles update` の `d` で
`dotfiles after-apply` だけを流せる。出すのは、dotfiles の適用と同じく checkout が master の上にあり、`ansible/` にコミットしていない変更が
無いときだけで、`dotfiles after-apply` を直接流したときも同じ条件で止まる。

Codex の側は手で揃えなくてよい。プレイブックが clone を新しいタグへ checkout し直し、リンクはそのまま新しいバージョンを指す。

`dotfiles check` は入っているバージョンを最新と比べるが、コミット SHA で固定した frontend-design は入っているバージョンを
読めないので、その更新は知らせない。上げるときは上流の履歴を見て、`claude_frontend_design_skill_url` の SHA を書き換えてプレイブックを流す。
すると marketplace.json の `sha` が変わる。宣言のパスは変わらないので、yomiyasu のように読み込まれなくなることはない。
続けてプラグインを更新する。

```sh
claude plugin update frontend-design@dotfiles
```

`plugin.json` に `version` があれば、プラグインのバージョンはそれで決まる（今の固定先は 1.1.1）。上流がそれを上げずに
SKILL.md だけを変えていると、update は `already at the latest version` と出て何もしない。そのときは入れ直す。
プレイブックは、`~/.claude/plugins/installed_plugins.json` の `gitCommitSha` が固定の SHA と違えば、そのことを知らせる。

```sh
claude plugin uninstall frontend-design@dotfiles
claude plugin install frontend-design@dotfiles
```

Codex の側は手で揃えなくてよい。プレイブックが同じ URL の SKILL.md を取り直す。

`/plugin` で無効にしても、`enabledPlugins` はリポジトリ側の値なので、プレイブックを流すたびに有効に戻る。
外すときは `claude_plugin_settings` から yomiyasu の 2 項目を消し、`claude plugin marketplace remove yomiyasu` を流す。
取得済みなら、プラグインのアンインストールと、配置先の `~/.claude/settings.json` の 2 つのキーの削除まで行われる。
一度も取得していなければ remove は not found で失敗するので、配置先から `extraKnownMarketplaces.yomiyasu` と
`enabledPlugins` の `yomiyasu@yomiyasu` を手で消す。宣言が残ると、次のセッションでまた取得される。
Codex の側も外すときは、`ansible/roles/codex/tasks/skills.yml` から名前に yomiyasu を含む 4 つのタスクを、
`ansible/roles/codex/vars/main.yml` から `codex_yomiyasu_version`・`codex_yomiyasu_dir` を消す。
`skills.yml` の取り込みと `codex_skills_dir` は、Claude Code と共有する skill（[Codex / ChatGPT のグローバル指示](#codex--chatgpt-のグローバル指示)）が
使うので残す。配置先の `~/.agents/skills/yomiyasu`（リンク）と `~/.local/share/yomiyasu`（`XDG_DATA_HOME` があればその下）は
`evacuate` で退避する。yomiyasu のタスクを残したまま `claude_yomiyasu_version` を消すと、codex ロールがバージョンを読めずに止まる。
両方から外すときは、`files/AGENTS.md` の「手順を持つ skill」の推敲の項目から yomiyasu の部分を消し、
`files/skills/explain-before-shorten/SKILL.md` の yomiyasu との分担の記述も直す。残すと、無い skill で推敲するよう指示し続ける。
推敲の項目は explain-before-shorten の指示と同じ項目なので、項目ごと消すとそちらの指示も消える。

frontend-design を外すときは、vars から `claude_frontend_design_skill_url`・`claude_frontend_design_source`・
`claude_marketplace_dir`・`claude_marketplace` と、`claude_plugin_settings` の `dotfiles` と `frontend-design@dotfiles` を消す。
ただし Codex の側に残すときは、`codex` ロールがこの URL を読むので
`claude_frontend_design_skill_url` は残す。tasks からも、Check the pinned frontend-design URL から
Write the dotfiles marketplace までの 3 つと、末尾の Check if installed_plugins.json exists から
Report the old frontend-design skill までの 5 つを消す。そのうえで `claude plugin marketplace remove dotfiles` を流す。
登録済みなら、yomiyasu と同じく、プラグインのアンインストールと 2 つのキーの削除まで行われる。一度も登録していなければ
remove は not found で失敗するので、配置先から `extraKnownMarketplaces.dotfiles` と `enabledPlugins` の
`frontend-design@dotfiles` を手で消す。marketplace.json のディレクトリは残るので、`evacuate` で取り除く。

```sh
evacuate -n claude-marketplace "${XDG_DATA_HOME:-$HOME/.local/share}/dotfiles/claude-marketplace"
```

Codex の側も外すときは、`ansible/roles/codex/tasks/skills.yml` から名前に frontend-design を含む 2 つのタスクを、
`ansible/roles/codex/vars/main.yml` から `codex_frontend_design_skill_url`・`codex_frontend_design_dir` と、
`codex_shared_skills`・`codex_shared_skill_sources` の frontend-design を消す。codex のタスクを残したまま
`claude_frontend_design_skill_url` を消すと、codex ロールが URL を読めずに止まる。配置先のリンクと取った SKILL.md は残るので、
`evacuate` で取り除く。

```sh
evacuate -n codex-frontend-design ~/.agents/skills/frontend-design "${XDG_DATA_HOME:-$HOME/.local/share}/dotfiles/codex-skills/frontend-design"
```

## 作業の途中で別の作業を頼んだとき

作業の途中で届いた発言を、Claude Code は中止・変更・質問・別の作業に分けて扱う（`files/AGENTS.md` の「作業の途中で発言が
届いたとき」）。別の作業なら、途中だった作業をメインが続け、別の作業は `orchestrate` の手順で worktree の subagent に出して
push まで進める。Issue を立てるかと PR を作るかは、途中だった作業が済むか返事待ちになったときに聞く。このために、
`orchestrate` はモデルからも呼べるようにしている。

作業の途中でなくても、頼んだ作業は別のセッションや提案カードに分けない。別の PR に分かれる独立した作業が複数あれば、
同じ手順で subagent に出す（`files/AGENTS.md` の「サブエージェント」）。

## `/orchestrate` の担当を見るフック

`/orchestrate` を呼んだセッションが、始めた作業を途中で置いたり、頼まれていない作業を探して勧めたりしないよう、2 つのフックが
セッションの担当を見る。発言をどう解釈したかはフックには分からない。発言を広げて読まない規則は `files/AGENTS.md` の「作業の範囲」に
置き、フックは、広げて読んだ結果の書き込み・問い・検索を止める。担当とは、そのセッションで作った PR と Issue、着手の目印を付けた Issue、ユーザーが番号か URL で頼んだ
PR と Issue である。会話記録から拾うので、会話の要約より前の分も入る。頼む言い方が掛かっている番号だけを数え、ユーザーが尋ねたか読むよう
言っただけのもの、苦情の中のもの、「#24 の後に」「#24 を参考に」のように引き合いに出しただけのものは、頼まれたことにしない。マージを
止められた PR は、そのマージを頼まれるまで、ほかの直しを頼まれてもマージさせない。

担当の一覧は次のコマンドで今の状態と一緒に見られる。

```sh
python3 ~/.claude/hooks/session_scope.py            # 今のセッション。--all でマージ済みと閉じたものも出す
python3 ~/.claude/hooks/session_scope.py <セッションの ID>
```

`files/hooks/orchestrate-scope-guard.py` は、ツールを呼ぶ前（`PreToolUse`）に次のものを止める。

| 止めるもの                                                                                              | 対象のセッション                                         | 通し方                                                          |
| ------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- | --------------------------------------------------------------- |
| 担当の外の PR と Issue を書き換える `gh pr`・`gh issue`・`gh api`。番号を変数やブランチ名で書いたものも | `/orchestrate` を呼んだもの                              | ユーザーが番号か URL で挙げる。変数は番号に書き直す             |
| 担当の外の着手・マージ・クローズを勧める問い（`AskUserQuestion` と、デスクトップアプリの `wrap_up`）    | 同上                                                     | ユーザーが番号か URL で挙げる。着手はバックログを進めるよう言う |
| 断られた問いと、頼まれていない作業について 2 回聞いて答えの無い問い（`wrap_up`）                        | 同上                                                     | ユーザーが対象を挙げるか、残りや状況を聞くか、再開を促す        |
| org やユーザーの全体の PR と Issue の検索（1 つのリポジトリに絞ったものは除く）                         | `/orchestrate` を呼んだか、自分の PR か Issue を持つもの | 止めたときに担当の一覧を渡す。一覧を見て同じコマンドを打ち直す  |

`gh pr merge` は許可規則で確認なしに通るので、担当の外の PR をマージする前に止めるのはこのフックだけである。フックが止めないことは、
マージの承認にはならない。

`files/hooks/orchestrate-slots-guard.py` は、ターンの終わり（`Stop`）に次のときだけ一文を差し込んで続けさせる。

| いつ                                                                                                               | 差し込む文                                              |
| ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------- |
| 走っている subagent が 3 本を下回り、返事や依存を待たずに動かせる担当の Issue が、走っている本数より多く残っている | その Issue を並べ、出せるものを出させる                 |
| 最終応答が、ユーザーの返事を待っていると書くだけで、答える問いを出していない                                       | 次に答える問いを、選択肢と推奨を付けて書かせる          |
| 最終応答が、担当の外の着手・マージ・クローズを勧めた                                                               | 勧めを取り下げさせる                                    |
| 最終応答が、断られた勧めか、2 回書いて返事の無い、頼まれていない作業の勧めをまた並べた                             | 外して書き直させる。再開を促されたら 1 回だけ聞き直せる |
| 作った PR をまだ 1 度も挙げていないか、その PR より先に新しい着手を勧めた                                          | 開いたままの PR を並べ、新しい着手より先に書かせる      |

枠が空いているだけでは差し込まない。残りがすべて返事待ちでも、最終応答に問いがあれば黙る。返事待ちのときに問いを書かせるのは、
ユーザーの発言 1 つにつき、subagent が走っているあいだに 1 回、走り終えてから 1 回までにする。ユーザーの質問に答えたターンでは
書かせず、まだ挙げていない PR も次のターンの終わりに並べる。始めた作業と頼まれた作業の問いは、別の話で流れただけのことが
あるので、発言をまたいだ回数では止めない。止めるのは subagent の報告のたびに同じ発言のあいだに何度も書いた分だけにする。枠の点検は同じ状態では 1 回しか出さず、
走っている subagent が変わったか、マージや着手のように出せる作業が増えうることが起きたときに、もう一度出す。

ユーザーが「残って」「途中」「どうなった」などと書くと、同じフックが自分の PR、着手した Issue、判断ログと台帳のパスを渡し、広く検索する前に
読ませる（`UserPromptSubmit` と `PostToolBatch`）。この文は `/orchestrate` を呼んだセッションのほか、PR を作ったセッションにも渡す。作業の
途中に届いた発言は会話記録から拾うので、渡るのが次のツールのバッチの後になることがある。

PR と Issue の今の状態は `gh api graphql` で GitHub に聞く（5 秒で打ち切る）。`gh` が失敗したら、状態を確かめられなかったと書いて並べる。
フックが失敗したときは、ツールもターンも止めずに知らせだけを出す。

次のものは拾えない。

- バックグラウンドのコマンドと subagent が作った PR と Issue。担当に見えないので、書き換えるにはユーザーが番号か URL で挙げる
- 出力を加工して URL が行の終わりに出ない `gh pr create` と、`gh api` で作った PR や付けた目印。同じく、ユーザーが挙げれば書き換えられる
- 決まった言い方に当たらない頼み。番号を挙げても頼まれたことにならず止まることがあるので、「#24 をマージして」のように言い直す
- 番号も URL も書かない名指し（「ログインの PR」など）。ユーザーが頼んだつもりでも止まるので、番号で言い直す
- `gh api graphql` の mutation のうち、マージとクローズのほかのもの。`gh project`、`curl` などの `gh` を使わない書き込み、MCP のツール、ブラウザからの書き込み
- 決まった語を使わない勧め。「マージ」「着手」「進める」「閉じる」などの動詞と番号の組で見分けるので、どちらかが無い文は素通しする
- 話の途中かどうかの細かい見分け。発言が質問か相談の言い方なら話の途中とみなすだけなので、ほかの場面はモデルが skill の
  指示で判断する
- 決まった語を使わない返事待ち。「承認待ち」「答えを待って」「未回答」などの語で見分けるので、待っていることを別の言い方で
  書いた応答には、問いを書かせない
- 発言を広げた読み方そのもの。頼まれた Issue の中で、頼まれていない項目まで進めても、フックには見分けられない
- モデルが `orchestrate` を呼んだセッション（上の「作業の途中で別の作業を頼んだとき」）での枠の点検、担当の外への書き込みと問いの停止、
  最終応答の勧めの点検。ユーザーが `/orchestrate` を打った行だけを数えるためで、理由は次の項目と同じである
- `/orchestrate` を呼んでいないセッションでの、担当の外への書き込みと問い。「この PR をマージして」のように番号を言わずに
  頼まれて始まることが多く、会話記録からは対象が決まらない

## 作業の規則に反するコマンドを止めるフック

`files/hooks/` の次の 3 本は、Bash のコマンドが動く前（`PreToolUse`）に次のものを止める。`guard-publish.py` はユーザーの確認画面に回し、
ほかは直し方を Claude に渡す。コマンドの読み方と失敗したときの扱いは `command_guard.py` に置き、3 本が import する。Codex にも登録する。

| フック                     | 止めるもの                                                                                                         | 通し方                                                         |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------- |
| `guard-banned-commands.py` | `corepack` の呼び出し（`disable` を除く）と、corepack がキャッシュした実行ファイルの直接の起動                     | 必要なバージョンを `npm install -g` で入れる                   |
| `guard-banned-commands.py` | `--rebase` の無い `gh pr update-branch` と、同じことをする API                                                     | `--rebase` を付ける                                            |
| `guard-banned-commands.py` | `--rebase` も `--ff-only` も無い `git pull`、`git -C <dir> merge`                                                  | `--rebase` か `--ff-only` を付ける。統合は `git rebase` で行う |
| `guard-pnpm-overrides.py`  | package.json の `pnpm.overrides` に足すか値を変えるコミット、それが残ったまま `pnpm-workspace.yaml` に足すコミット | 全部を `pnpm-workspace.yaml` の `overrides` へ移す             |
| `guard-pnpm-overrides.py`  | 上限の無い override と、バージョン付きのセレクタの override を足すコミット                                         | 1 回だけ止める。確かめて、意図どおりなら同じコミットを打ち直す |
| `guard-publish.py`         | 内容に公開でないリポジトリか、その持ち主の名前がある、公開リポジトリへの push と `gh` の書き込み                   | 内容を見て、確認画面で許可する                                 |
| `guard-publish.py`         | author か committer のメールアドレスが公開側の履歴にまだ無いコミットの、公開リポジトリへの push                    | 公開してよいアドレスなら許可する。違えば付け直す               |

`pnpm-workspace.yaml` の `overrides` は pnpm 10.5 から効く。10 では package.json 側があるとそちらだけが使われ、11 では package.json 側が
無視される（9.15.9・10.4.1・10.5.2・10.33.0・11.28.5 で実測）。package.json が 10.5 より前の pnpm か別のパッケージマネージャーを
宣言していれば、overrides の検査はしない。

公開リポジトリに社内の情報を書いていないかは、機械では決めきれない。そこで `guard-publish.py` は、書き込む内容に公開でないリポジトリか
その持ち主の名前があるかだけを見る。名前の一覧は持たない。公開リポジトリには置けず、手元に置いても、漏れれば攻撃の手がかりになるためである。
代わりに、公開リポジトリへ書き込むコマンドのたびに、手元のクローンから名前を拾う。

- 行き先: `git push` の送り先と、`gh` で書き込む先。公開かどうかは実行するときに GitHub に聞く。gist と、公開で作るリポジトリも含める。
  `cd` の先が変数で決まらないときのように、分からなければ公開とみなす。本文を付けない `gh pr merge` などは、新しい内容を送らないので数えない
- 名前: 作業中のリポジトリと、ホームディレクトリから 4 階層下までにあるクローンの remote から拾う。公開かどうかは、書き込む内容に出てきた
  ものだけを GitHub に聞き、読めないリポジトリは公開でないものとみなす。確認に回すのは、持ち主の名前、6 文字以上のリポジトリ名、
  `owner/repo` の形のどれかが内容にあるときである。5 文字以下の名前は、ふつうの語と重なりやすいので `owner/repo` の形だけを見る。
  自分のアカウント名、書き込み先の持ち主の名前、手元にある公開リポジトリと同じリポジトリ名は数えない
- 内容: push では、公開側の履歴にまだ無いコミットのメッセージ、足した行、新しいファイルの名前と、ブランチとタグの名前を見る。`git switch` や
  `git rebase` と同じコマンドで push するときは、送るコミットが決まらないので、手元の全部のブランチとタグを見る。同じコマンドでコミットも
  するなら、まだコミットしていない変更も見る。`gh` と `curl` では、コマンドに書いた文面、ヒアドキュメント、`--body-file` などで渡した
  ファイルを見る
- 確かめられないとき: 本文が変数やほかのコマンドの出力のときのように、動かす前に内容が決まらなければ、理由を添えて確認に回す。
  `git stash pop` のように手元の別の内容を持ち込むコマンドと同時に push するとき、リポジトリを公開に変えるとき、`git subtree push` も同じである

メールアドレスも push のたびに見る。`user.email` の設定がリポジトリに効いておらず、仕事用の
アドレスでコミットしたまま公開するのを防ぐためである。許可するアドレスの一覧は持たず、push 先と、ほかの公開リポジトリの remote の、
手元にある履歴に出てくるかで決める。初めて push するリポジトリ、まだ fetch していない remote、URL を直に書いた push では、
公開済みのアドレスでも確認に回ることがある。`git switch` や `git cherry-pick` と同じコマンドで push するときのように、送るコミットが
決まらなければ手元の全部のブランチとタグを見る。動く場所やアドレスの設定が決まらなければ確認に回す。GitHub の `noreply` の
アドレスは通す。

確認画面には見つけた名前を出さず、名前があった場所（コミットとファイル名など）を出す。Codex のフックは確認画面を出せないので、
止めてユーザーに流してもらう。

次のものは止められない。

- シェルスクリプトの中のコマンド、`caffeinate` のようにフックが知らない前置きを付けたコマンド、MCP のツール、ブラウザからの書き込み、
  `gh project`、`gh agent-task`
- `overrides: {...}` のように 1 行 1 項目でない YAML
- 公開でないリポジトリの名前も、その持ち主の名前も含まない社内の情報。略称や、`-` を `_` に変えた名前も見つけられない
- 手元にクローンの無いリポジトリの名前。4 階層より深い場所、隠しディレクトリ、シンボリックリンクの先、`~/Library` や `~/Pictures` などにある
  クローン、読めない場所のクローン、bare クローンと、remote の URL のホストが `github.com` でないもの（SSH の別名を含む）の名前も拾えない
- 圧縮したファイルの中身、注釈付きタグの本文、コミットの author の名前
- 同じコマンドの中で、フックが見た後に変わるもの。書き換わったファイルと、`read` や `+=` で途中から変わる変数の値が当たる
- 確認画面で許可された内容。社内の情報を見分けるのはユーザーである
- 公開でない remote の URL を公開リポジトリへ付け替えた後の、前の追跡ブランチに残るアドレス。公開側の履歴に見える
- 同じコマンドの中で取ってきた（`git pull` など）コミットの内容とアドレス
- 既に公開側の履歴にあるアドレスでのコミット、`Co-Authored-By` などの本文と、注釈付きタグの tagger のアドレス
- override のセレクタが依存元の宣言に実際に当たるか。`pnpm why` で見るよう伝えるだけである
- ほかのセッションからの指示が作業の規則と食い違うこと一般。止まるのは、上の表と権限の拒否規則にあるコマンドだけで、
  残りは git-workflow skill の文で守る

フックが失敗したときは、コマンドを止めずに知らせだけを出す。公開リポジトリへの書き込みだけは、確かめられなければ確認画面に回す。

## 溜まったルールの棚卸し

Claude Code が自分で決めたルールや、メモリに残した教訓は、条件が変わっても残って次の作業を縛る。`/rule-inventory` で見直す。

| 対象                                                               | 見直し方                                                                                       |
| ------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------- |
| いまの会話で Claude が自分で決めたルール                           | `/rule-inventory session`。出どころごとに分け、自分で決めたもののうち要らないものを外す        |
| 全プロジェクトのメモリと、セッション状態ファイルの「決まった前提」 | `/rule-inventory memory`。根拠に当たって残す・直す・移す・退避に分け、承認された分だけを変える |
| `CLAUDE.md`・rules・skill の文面                                   | `/doctor prompt-audit`                                                                         |

候補は `files/skills/rule-inventory/scripts/inventory.py` が集める。期限切れ、索引の漏れ、根拠を辿れないメモリ、名前の似た組、
元のディレクトリが無くなった状態ファイルを JSON で出すだけで、記憶のファイルは書き換えない。要らないかどうかは機械では決まらないので、
自動では消さない。

`files/hooks/rule-inventory-notice.py` は、期限切れのメモリがあるか、最後の棚卸しから 30 日たつと、新しいセッションの開始時に画面で知らせる。
知らせは 7 日に 1 回までで、Claude のコンテキストには入れない。時刻は `~/.local/state/rule-inventory/` に置く。
会話の中のルールには自動のきっかけが無いので、長い作業の途中で動きが慎重すぎると感じたときに呼ぶ。

## 利用枠の消費率の記録

週と 5 時間の利用枠の消費率は、画面には出るが履歴が残らない。`files/skills/usage-limit-log/` の mod（Claude Code の
フックのモジュール）が、値が動くたびに時刻と一緒にファイルへ足す。設定を変えた前後で、枠の減り方を比べるために使う。

| 項目       | 内容                                                                                                              |
| ---------- | ----------------------------------------------------------------------------------------------------------------- |
| 書く場所   | `~/.local/state/claude-usage-limits/<セッションの ID>.jsonl`（`XDG_STATE_HOME` があればその下）                   |
| 書く時     | `session.measure` イベントで、どれかの枠の値が前の行から変わったとき。モデルは呼ばない                            |
| 1 行の中身 | `at`（UTC）、`session`、`limits`（`kind`・`percentUsed`・`resetsAt` の並び。週の枠は `kind` が `seven_day` の行） |

消費率はアカウント全体の値なので、ほかのマシンや claude.ai で使った分も含む。記録はそのマシンのセッションが
動いている間だけ進むので、マシンをまたいで比べるときは両方のファイルを集める。週の途中で枠をリセットすると、
`resetsAt` が同じまま `percentUsed` が下がる。リクエストの件数と費用は、同じ時刻の範囲を token-usage skill で集計する。

`SKILL.md` は無く、`~/.claude/skills/` に置いたフォルダを Claude Code がプラグインとして読む。mod を直したら次の 2 つを流す。
CI には Claude Code が無いので流していない。

```sh
claude plugin validate ansible/roles/claude/files/skills/usage-limit-log
claude plugin test ansible/roles/claude/files/skills/usage-limit-log
```

やめるときは、リポジトリから消したうえで `evacuate -n usage-limit-log ~/.claude/skills/usage-limit-log` を流す。

## AWS CLI

`awscli` ロールは AWS CLI v2 を固定バージョンでインストールする。公式の `install.sh` にバージョンを渡し、
`~/.local/share/aws-cli`（`XDG_DATA_HOME` があればその下）へ入れて、`~/.local/bin/aws` から起動する。
Linux では、`install.sh` が使う `unzip` と `gpg` を先に sudo でパッケージから入れる。

`~/.local/bin` は PATH の末尾にあるので、Homebrew や OS のパッケージで入れた別の `aws`
（`/opt/homebrew/bin`、`/usr/local/bin`、`/usr/bin`、`/snap/bin` など）があると、そちらが使われる。
固定したバージョンを使うときは、別の `aws` を取り除く。

`aws update` などで固定より新しいバージョンが入っていれば、そのまま使う。固定より古いバージョンへ戻すときは、
`~/.local/share/aws-cli` と `~/.local/bin/aws`、`~/.local/bin/aws_completer` を取り除いてからプレイブックを流す。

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

同じロールで、`agy` のグローバル指示も置く。`agy` は 1 つのファイルを 24,000 バイトで切り捨て、上限を変える設定は公式の文書にも
設定ファイルのスキーマにも無いので、Claude Code と共有する原本から次の 3 つのファイルを作る。

| 配置先                                       | 中身                                                                                                                                        |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `~/.gemini/GEMINI.md`                        | `ansible/roles/claude/files/AGENTS.md`。先頭に実行環境の違いの説明を足し、「キャラクター」の節と `antigravity_excluded_sections` の節を除く |
| `~/.gemini/config/rules/character-common.md` | `AGENTS.md` の「キャラクター」の節                                                                                                          |
| `~/.gemini/config/rules/character.md`        | 選択したキャラクター                                                                                                                        |

Claude Code の機能を前提にした節（`ansible/roles/antigravity/vars/main.yml` の `antigravity_excluded_sections`）と、`files/rules/` の規則は
入れていない。判断ログを参照する規則は、現在の会話内の作業メモに読み替えるよう `GEMINI.md` で指示する。
キャラクターの 2 つは、表の桁揃えの空白を詰めて置く。詰めないと `pico` が上限を超える。上限を超えたファイルは置かずに知らせる。
`AGENTS.md` の見出しを変えたり節を足したりしたら、`antigravity_excluded_sections` も見直す。一覧の見出しが `AGENTS.md` にあることと、
どのキャラクターでも上限に収まることは、`tests/test_antigravity_instructions.py` が CI で確かめる。

常に読む規則には、ファイルごとの上限とは別に、合計 20,000 トークンの枠がある。`agy` の記録ではトークン数がバイト数の 3 分の 1 ほどで、
この数え方だと `pico` を選んだときに 3 つのファイルで約 16,000 トークンを使う。プロジェクトの `AGENTS.md` などと合わせて枠を超えると、
`agy` は大きいファイルから順に、本文の代わりにパスと `description` だけを読み込む。各ファイルの先頭の `description` はこのときに使われる。
`pico` を選んだときに残る枠は約 11,900 バイトである。3 つのうちで最も大きいのは `GEMINI.md` なので、プロジェクトの規則がこれを超えると、
承認の取り方などを書いた `GEMINI.md` がキャラクターより先に本文から外れることがある。

3 つのファイルは Antigravity のアプリと IDE も読む。同じ名前のファイルを手で書いていればプレイブックが置き換え、前の内容は Ansible の
バックアップとして同じディレクトリに残る。`agy` の `/learn` で `~/.gemini/GEMINI.md` に保存した規則も次に流したときに置き換わるので、
すべてのプロジェクトに効く規則を足すときは `~/.gemini/config/rules/` に別の名前で置く。先頭の frontmatter に `trigger: always_on` を
書かないと、`agy` は常に読む規則として扱わない。
`codex` ロールが `~/.agents/skills` に置く skill も、公式の文書では `agy` の読み込み先に入っている。

仕様: [Rules](https://antigravity.google/docs/rules)、
[読み込み先の一覧](https://antigravity.google/docs/customization-discovery)。

設定ファイル（`~/.gemini/antigravity-cli/settings.json`）には、評価アンケートを切る項目だけを重ねる（[Agent のテレメトリ](#agent-のテレメトリ)）。
ほかの項目とログインは、このロールでは扱わない。

## Agent のテレメトリ

Claude Code・Codex・Antigravity CLI が、モデルの利用とは別に提供元へ送るものを、設定ファイルで切れる範囲で切る。
更新の確認のように、内容を送らない通信は対象にしない。

| Agent           | 切るもの                                                  | 配る設定                                                                   |
| --------------- | --------------------------------------------------------- | -------------------------------------------------------------------------- |
| Claude Code     | エラーの報告                                              | `~/.claude/settings.json` の `env` の `DISABLE_ERROR_REPORTING`            |
| Claude Code     | 評価アンケート                                            | 同じ `env` の `CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY`                        |
| Claude Code     | `/feedback`・`/bug`・`/share` と、Claude が下書きする報告 | 同じ `env` の `DISABLE_FEEDBACK_COMMAND`                                   |
| Codex           | 使用状況の計測                                            | `~/.codex/config.toml` の `[analytics]` の `enabled = false`               |
| Codex           | `/feedback` の送信                                        | 同じファイルの `[feedback]` の `enabled = false`                           |
| Antigravity CLI | 評価アンケート                                            | `~/.gemini/antigravity-cli/settings.json` の `"showFeedbackSurvey": false` |

次のものはこの設定では止まらない。

- Claude Code の使用状況の計測。`DISABLE_TELEMETRY` で切れるが、機能フラグの取得も止まり、`/ship` などが[使えなくなる](https://code.claude.com/docs/en/env-vars#features-that-need-feature-flag-fetching)ので設定していない
- Claude Code の WebFetch が取得の前にホスト名を `api.anthropic.com` へ送る確認。危険なサイトを避けるための検査なので残している
- Antigravity の Enable Telemetry。オンだと会話の記録が、Antigravity とそのモデルの評価・開発・改善に使われる。アカウントに保存され、
  `settings.json` に書いても読まれないので、`agy` の `/config` でオフにする
- Claude Code と Codex の会話をモデルの学習に使うかの選択。アカウントの側にあり、プレイブックからは変えられない

`DISABLE_ERROR_REPORTING` は、`0` や `false` を入れても報告を止める。戻すときは `files/settings.json` と配置先の
`~/.claude/settings.json` の両方からキーを消す。

`codex` ロールは `config.toml` の 2 つの `enabled` だけを `ansible/roles/codex/files/turn_off_telemetry.py` で書き換える。
書く前に TOML として読み、その値のほかが変わらないことを確かめる。確かめられない書き方のときは、変えずに知らせる。
