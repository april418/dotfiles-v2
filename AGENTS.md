# dotfiles-v2

`install` が Ansible を入れ、`ansible/playbook.yml` で各ツールの設定を
ホームディレクトリへ配置する。ツールごとに `ansible/roles/<tool>/` を持つ。

## Agent への指示や skill は agent-config にある

`~/.claude/` などに配る指示・skill・フック・設定と、その配置処理は `april418/agent-config` が持つ。直すときは
そちらに PR を出す。このリポジトリの `agents` ロールは、`~/.agent-config` に clone して配置処理を呼ぶだけである。

- `claude`・`codex`・`antigravity` ロールは CLI の本体だけを入れる
- `agents` ロールは agent-config の `ansible/` 直下の `select.yml`・`deploy.yml`・`character.yml` を取り込み、
  `agent_config_dir` と `claude_yomiyasu_version` を渡す。渡す変数を変えるときは agent-config の README も直す
- `dotfiles` コマンドは、`ansible/` と agent-config の両方の遅れと未適用を見る。agent-config のうち何を見るかは
  `ansible/roles/dotfiles/files/dotfiles` の `AGENT_PATHS` にあり、agent-config の最上位の構成と揃える

## この指示の置き場所

このリポジトリ向けの指示は、この `AGENTS.md` に書く。`CLAUDE.md` はこれを取り込む 1 行だけにする。Codex や
Antigravity CLI は `CLAUDE.md` を読まないので、そちらに書くと Claude Code にしか届かない。
