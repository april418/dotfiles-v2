# dotfiles-v2

`install` が Ansible を入れ、`ansible/playbook.yml` で各ツールの設定を
ホームディレクトリへ配置する。ツールごとに `ansible/roles/<tool>/` を持つ。

## `ansible/roles/claude/files/` は配布物である

このディレクトリの中身は下の表の配置先（ほとんどは `~/.claude/`）へコピーされ、
すべてのプロジェクトで効く。このリポジトリ向けの指示ではない。

| リポジトリ                                                       | 配置先                                      |
| ---------------------------------------------------------------- | ------------------------------------------- |
| `files/AGENTS.md`                                                | `~/.claude/CLAUDE.md`（ユーザー全体の指示） |
| `files/hooks/` `files/skills/` `files/agents/` `files/rules/`    | `~/.claude/` の同名ディレクトリ             |
| `files/characters/<名前>.md`（`claude_character` で選んだ 1 つ） | `~/.claude/rules/character.md`              |
| `files/settings.json`                                            | `~/.claude/settings.json`                   |
| `files/bin/evacuate`                                             | `~/.local/bin/evacuate`                     |
| `files/ccstatusline.json`                                        | `~/.config/ccstatusline/settings.json`      |

- 編集はプレイブックを流すまで配置先に反映されない。動作確認は
  `HOME` を一時ディレクトリに向けて claude ロールだけを流すと、実環境を
  汚さずに配置結果を見られる
- `files/settings.json` は上書きではなく、配置先の既存の内容へ重ねる。
  ここにあるキーは配列も含めてリポジトリ側の値になるため、`/model` や
  `/permissions` で配置先を変えても、そのキーなら流すたびに戻る。キーを
  消しても配置先には残るので、`~/.claude/settings.json` からも手で消す。
  `hooks` のイベントをやめるときは、キーを消さずに空の並び（`"PostToolUse": []`）を
  残すと、流すたびに配置先の古い登録も空になる
- Claude の実行時だけツールの挙動を変えたくなったら、`files/settings.json` の allow 規則や
  skill の例外を足す前に、そのツールのロール（pnpm・npm・uv など）のグローバル設定で解決
  できないかを見る。グローバル設定ならユーザー自身の操作も同じ扱いになり、skill が自分の規則に
  例外を掘らずに済む。allow 規則や例外を足すときは、理由と代替案を示してユーザーに選ばせる
- プラグインの `extraKnownMarketplaces` と `enabledPlugins` は、バージョンを変数で持つため
  `ansible/roles/claude/vars/main.yml` の `claude_plugin_settings` に置き、`files/settings.json` の後に重ねる。
  バージョンを上げたり外したりした後に配置先で流すコマンドは、README の「Claude Code のプラグイン」にある
- `files/rules/` の .md は配置先で毎セッション読まれる。リポジトリで消したり改名したり
  しても配置先には残って効き続けるので、`~/.claude/rules/` からも `evacuate` で取り除く。
  `character.md` はキャラクターのタスクが書くので、`files/rules/` に同じ名前を置かない
- skill のうち `ansible/roles/codex/vars/main.yml` の `codex_shared_skills` に挙げたものは、
  codex ロールが `~/.agents/skills/` にもリンクして Codex に見せる。skill を足したり改名したり
  消したりしたら、Codex に見せるかを決めてこの一覧も直す。直さないと、足した skill が Codex に
  見えず、消した skill の古いコピーへのリンクが残る。手順は README の「Codex / ChatGPT のグローバル指示」にある
- hook の登録（`files/settings.json` の `hooks`）のうち `ansible/roles/codex/vars/main.yml` の
  `codex_shared_hooks` に挙げたものは、codex ロールが `~/.codex/hooks.json` にも登録する。hook を足したり
  改名したりしたら、Codex に登録するかを決めてこの一覧も直す。直さないと、足した hook が Codex で走らない
- `files/agents/` の md は、`ansible/roles/codex/vars/main.yml` の `codex_excluded_agents` に挙げたものを除き、
  codex ロールが `~/.codex/agents/<名前>.toml` にもする。md を消したり改名したりしたら、`~/.codex/agents/` の
  toml も `evacuate` で取り除き、除外の一覧の名前も直す。toml を残すと消した agent が Codex に出続け、
  除外の名前が古いと外したはずの md が Codex に配られる
- `files/AGENTS.md` は、`ansible/roles/antigravity/vars/main.yml` の `antigravity_excluded_sections` に挙げた節を除き、
  antigravity ロールが `~/.gemini/GEMINI.md` にもする。節を足したり見出しを変えたりしたら、`agy` に渡すかを決めて
  この一覧も直す。「キャラクター」の節と選んだキャラクターは、同じロールが `~/.gemini/config/rules/` に分けて置く。
  `agy` は 1 つのファイルを 24,000 バイトで切り捨てるので、ロールは上限を超えた指示を置かない。`files/characters/` は、
  表の桁揃えの空白を除いてこの大きさに収める
- **このファイルを消さない。** リポジトリに CLAUDE.md が 1 つも無いと、
  Claude Code は `files/AGENTS.md` をこのリポジトリの指示として読み込む

## 配布する指示を書き換えるとき

`files/AGENTS.md`・`files/rules/`・`files/skills/`・`files/agents/`・`files/characters/`
は、Claude Code で選べる最新の Opus と Fable に向けて次のように書く。

- `files/AGENTS.md` は 200 行前後に収める。長いと遵守が落ちる
  （[memory](https://code.claude.com/docs/en/memory)）。毎回の作業で効く判断だけを置き、
  手順は skill かスクリプトへ出す
- 強調（`【最重要】`、太字の重ね、「必ず」「一切」）で守らせない。今のモデルは素直に
  書いた 1 行に従い、強調を重ねると規則を過剰に当てはめる
  （[best-practices](https://code.claude.com/docs/en/best-practices)）。曲げてはいけない
  規則は deny 規則かフックにする
- 規則には理由を 1 行添え、現在形で書く。日付付きの事故談は書かず、経緯は git log に
  残す。同じ規則を別の言い方で重ねず、正本を 1 か所に決めてほかからは節の名前で指す
- 肩書き（「熟練した〜である」）を中身の代わりにしない。専門家の役割を与えても
  正答率は上がらない（[arXiv 2311.10054](https://arxiv.org/abs/2311.10054)、
  [arXiv 2512.05858](https://arxiv.org/abs/2512.05858)）。焦点を絞る 1 文の役割は書いてよいが
  （[prompting best practices](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices)）、
  何を受け取り、何を返すかは別に書く
- 汎用の「検証しろ」「subagent で検証しろ」を書かない。今のモデルは頼まれなくても確かめるので、
  重ねると過剰な検証と委譲を招く（[prompting-claude-opus-5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5)）。
  何をどの場面で確かめるかまで書く
- キャラクターは形容詞ではなく、`files/AGENTS.md` の「場面ごとの振る舞い」と同じ場面名
  での反応で書く。ペルソナを状況と振る舞いで組むとロールプレイの再現度が上がり
  （[arXiv 2609.21349](https://arxiv.org/abs/2609.21349)）、振る舞いを名指しした指示は
  ペルソナを入れ直すより逸脱を抑える（[arXiv 2609.24532](https://arxiv.org/abs/2609.24532)）
- ほかのファイル（キャラクター、skill、フックのコメント）が節の名前で参照しているので、
  見出しを変えたら `grep -rn "<旧い見出し>" ansible/roles/claude/files ansible/roles/antigravity` で参照を直す

書き換えたら、前後で `/doctor prompt-audit` を流して指摘を比べるよう、ユーザーに
提案する。`/doctor` はデスクトップアプリでは開けないので、ターミナルで `claude` を起動して
流すよう添える。白紙のエージェントで実測する empirical-prompt-tuning は API を使うので、
流すかはユーザーに聞く。
