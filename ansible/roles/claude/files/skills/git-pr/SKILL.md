---
name: git-pr
description: PR の作成とマージの手順と承認規律。gh pr create / gh pr merge を実行する前と、PR がマージされた直後（ベースへの追従、ローカルの統合ブランチの早送り、マージ済みブランチの掃除）と、出した PR の CI が落ちたとき（原因の確かめ方と、直すか re-run かベースの取り込みか）に参照する。共通ルールは git-workflow skill にある。
---

# 概要

PR の作成とマージは、ユーザーが明示的に要求した場合のみ行う
（`git-workflow` のルール 0 の終端表とルール 9）。要求された場合はこの skill に従う。

このファイルにあるルールは 11 だけである。ほかの番号は `git-workflow` の振り分け表で
持ち主を引く。

## ルール 11: PR の作成とマージ

### PR 作成前の内容確認

`gh pr create` の前に、ベースとの差を両方向に見る。向きが違えば分かることも違う。
`<base-ref>..HEAD` は PR に含まれるコミットを、`HEAD..<base-ref>` はベースが先に進んだ分を見る。
片方だけでは、もう片方の穴が塞がらない。

`<base>..origin/<base>` を見てはいけない。それはローカルの `<base>` 参照が遅れているかしか
分からず、自分のブランチが遅れているかは見ていない。自分が遅れていても空が出る。

`<base-ref>` は git-workflow の `<base-ref>` 定義表で決めた参照。PR の base に指定する予定の
ブランチと同じものを使う（別のブランチと比べると検証の意味がなくなる）。PR の base は、
ブランチを切るときと同じ git-branch のルール 3 (a) の手順で選ぶ。

入る前に 2 つ揃える。どちらも欠けると、この節の出力は嘘になる。

- `git branch --show-current` が空でないこと。detach や rebase の途中では、3 の両方向も 4 の
  衝突判定も通ってしまうが、見ているのは中途のコミットである。先に作業ブランチへ戻る
- **PR 本文の下書きがあること。** 3 の合格条件は「説明文と一致」で、本文を後回しにすると
  突き合わせる相手が無い

#### 手順

上から順に流す。1 と 2 を飛ばすと、3 の出力が古いベースとの比較になる。
以下の実測はすべて Git 2.54.0 のものである。

**1. ベースを最新にする。**

```bash
git fetch origin
git fetch origin <base>:<base>   # <base-ref> が <base>（ローカル）のときだけ
```

`git fetch origin` は remote-tracking ref しか動かさず、ローカルの `<base>` は更新しない。
`<base-ref>` がローカルの `<base>` なら 2 本目で早送りする。これで `<base-ref>` が指す先は
リモートの base と同じになり、以降は 1 つの参照で通せる。2 本目の結果で `<base-ref>` を
決め直す。結果の読み方と、ローカルの `<base>` にしか無いコミットの扱いは、git-workflow の
「ローカルの `<base>` を早送りする」にある。決め直したら 2 へ進む。ただし次の 2 つは止める。

- 1 本目から exit 128 で失敗したら、リモートに届かず、push も `gh` も通らない。止めて報告する
- 2 本目が `couldn't find remote ref <base>` で終わったら、ベースがリモートに無く、GitHub は
  その base の PR を受け取れない。base が無いことを書いて止める

`origin/<base>` に決め直しても止めないのは、1 本目が `origin/<base>` を更新しているためである。
必要な参照はその時点で最新なので、PR と無関係な理由で作業を終わらせない。

**2. ベースが手元にあることを確かめる。**

```bash
git rev-parse --verify --quiet <base-ref> > /dev/null
```

これが効くのは `<base-ref>` が `origin/<base>` のときである（ローカルの `<base>` は定義表の
条件で必ず存在する）。exit 0 なら 3 へ。1 なら 3 の比較は exit 128 で落ちるが、
stdout は空なので「空なら合格」と読むと静かに通る。リモートにあるかで分ける。

```bash
git ls-remote --exit-code --heads origin refs/heads/<base> > /dev/null 2>&1
```

`<base>` だけを渡すと末尾一致で、`main` が無くても `feature/main` があれば exit 0 になる。
`refs/heads/` を付ける。

| `ls-remote` | 意味                                                   | すること                                                               |
| ----------- | ------------------------------------------------------ | ---------------------------------------------------------------------- |
| 0           | fetch の refspec が拾っていない（single-branch clone） | 下の refspec で取って 3 へ                                             |
| 2           | ベースがリモートに無い                                 | GitHub はその base の PR を受け取れない。base が無いことを書いて止める |
| 128         | リモートに届かない                                     | 止めて報告する                                                         |

```bash
git rev-parse --is-shallow-repository   # true なら下に --unshallow を足す
git fetch origin "+refs/heads/<base>:refs/remotes/origin/<base>"
```

shallow なリポジトリでは `--unshallow` を足す。`--depth` の clone は single-branch なので
この行に来るが、履歴が切られたままだと 3 の件数が両方向とも狂い、
4 が `fatal: refusing to merge unrelated histories` で落ちる。`actions/checkout` の既定は
depth 1 なので、CI ではこちらが通常である。

**3. 両方向を見る。**

```bash
git log --oneline <base-ref>..HEAD   # PR に含まれるコミット
git log --oneline HEAD..<base-ref>   # 遅れ
```

含まれるコミットが、説明文に書いたものと一致しているかを見る。ベースの取り違えで
無関係なコミットを引き連れていないかが、ここで分かる。混ざっていた場合、そのまま `gh pr create` を実行してはいけない。ここで一度止めて、
git-recovery のルール 10 に従う。混入かどうかの切り分けもそちらにある。
PR 本文には、含まれるコミットを列挙する欄を設ける。

遅れが空なら 4 を飛ばして 5 へ。空でなければ 4 へ。遅れは作業中に増える。最新のベースから
切っていても、PR を出すまでに別の PR がマージされれば遅れる。切ったときの確認は、出すときの
根拠にならない。

**4. 衝突を先読みする（遅れているときだけ）。**

```bash
git merge-tree --write-tree --name-only <base-ref> HEAD > <ログ> 2>&1
```

下の表の exit はこの呼び出しの結果で読む。`cat` と同じ呼び出しで流すと、結果に出るのは `cat` の終了コードになる。

```bash
cat <ログ>
```

`--name-only` を付けると、1 行目の tree の OID の後に衝突したファイル名が 1 行ずつ、空行まで
並ぶ（その後ろは `Auto-merging` と `CONFLICT` の行である）。付けないと stage 行の羅列になる。
作業ツリーと ref には触れないので、作業を中断せずに打てる。
`<ログ>` は衝突しない一意なパスにする。固定パスは worktree が複数あると並行する別の作業に
上書きされ、他の作業の結果を自分の結果として読む。

exit 1 は衝突だけではない。1 行目まで見ないと区別できない。

| exit   | 1 行目                    | 意味                                       | `gh pr create` | すること                            |
| ------ | ------------------------- | ------------------------------------------ | -------------- | ----------------------------------- |
| 0      | tree の OID               | 衝突なし                                   | 出してよい     | 遅れを最終応答に書いて 5 へ         |
| 1      | tree の OID               | 衝突あり                                   | 出さない       | 5 の rebase の判断へ                |
| 1      | `merge-tree:` か `error:` | ref の指定ミス、または commit 以外を渡した | 出さない       | 衝突ではない。引数を直して打ち直す  |
| その他 | `fatal:` / `usage:`       | 別のエラー                                 | 出さない       | 出力を読む（`fatal:` が理由を書く） |

**5. 終端を決める。**

`gh pr create` は、この節の確認を通り、かつユーザーがその操作を名指ししているときだけ実行する。
2 つは独立した必要条件で、どちらも他方の代わりにならない（名指しは git-workflow のルール 0 の
終端表の最終行）。

ただし対話で、衝突と後で force push が要ることを伝えたうえでユーザーが改めて `gh pr create` を
名指ししたら出す。そのときは衝突したファイルを本文に書く。この改めての名指しは、その PR の
ための push も含む（下の例外はこの場合に適用しない）。

rebase は git-workflow のルール 6 の要承認操作である。対話なら `AskUserQuestion` で承認を
取ってから `git rebase <base-ref>` を打ち、非対話なら打たずにルール 0 の終端表に従って終える
（遅れたコミット、衝突したファイル、選択肢を提示する）。コンフリクトの扱いは git-recovery の
ルール 10 に従う。rebase の後は git-branch の (d) を同じ `<base-ref>` で踏み、通れば上の
`gh pr create` の判断に戻る。

push は名指しされていれば行う。可逆なので止めない（ルール 0）。ただし衝突が分かっている
なら、rebase の後の push は force push になることを併せて報告する（force push は対話では
承認を別に取り、非対話では要求されていても行わない。git-push の「force push について」）。
force push を勧めるのではなく、遅れと衝突の事実を伝えて判断を仰ぐ。

push の名指しが無く、`gh pr create` のためだけに push するときは、この節の確認が通らなければ
push も止める。ルール 0 の「PR やタグなら push まで済ませる」の唯一の例外である。出す PR が
無いのに push しても、後の rebase を force push にするだけである。

※マージした後に手元が遅れる話は後述の「マージした直後にベースを最新へ戻す」と
「マージした後にローカルの `<base>` を早送りする」にある。どちらもこの節の確認の代わりにはならない。

### PR を出した後に CI が落ちたとき

このセッションで出した PR の CI が落ちたら、失敗したジョブのログを読んで原因を確かめる。確かめるまで、原因が PR の
変更の外にあると書かない。確かめずに切り分けると、自分の変更が起こした失敗を残したまま、原因を調べる手間をユーザーに
渡すことになる。PR の変更が原因なら直して push する。ほかに原因があれば、下の表に当たるものは表のとおりにし、当たらない
もの（ベースの修正がまだ入っていないなど）は直さずに、原因と次の手を伝える。ログから決められなければ、bug-report skill の
「推測と確かめ方」に従って、未確認の候補と確かめ方を伝える。

CI の失敗がベース側の問題で、その修正が後からベースに入ったときは、re-run では直らない。re-run は元の実行と同じ
`GITHUB_SHA` を使い（[公式文書](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)）、
新しいベースを見ない。

| 落ちた理由                                 | すること                                           |
| ------------------------------------------ | -------------------------------------------------- |
| 一時的な失敗（ネットワーク、ランナーなど） | 失敗したジョブを re-run する。ブランチは動かさない |
| 後からベースに入った修正が要る             | 作業ブランチを `<base-ref>` に rebase する         |

rebase は手元で行うか `gh pr update-branch <番号> --rebase` を使う。どちらもブランチの履歴を書き換えるので、API で ref を
動かすときも含めて、force push と同じ承認が要る。API で ref を動かすときは、いったんベースと同じコミットに
向けない。head と base が同じになった時点で、GitHub は PR を閉じる。新しいコミットを先に作り、ref は 1 回で
最後のコミットへ動かす。

### PR マージの承認規律

PR のマージは取り消しが難しく、CI/CD 経由でデプロイまで連鎖しうる操作である。
そのため「マージしてよいか」の判定は以下に従う。

- **承認は PR 単位・都度**: 「マージして」はその発話が指す PR に限る。
  過去の承認や別 PR への承認を流用しない。
- **曖昧な回答は承認ではない**: `AskUserQuestion` の選択肢に対して
  選択肢外の形（素の URL・断片・別話題）で返答が来た場合、それは
  「対象はこれだ」という情報提供であり実行承認ではない。
  マージ等の実行前に「この PR をマージしてよいか」を改めて確認する。
- **他人が author の PR**: AI 自身が作成した PR 以外を
  マージすることは、作者やチームのレビューフローを飛ばす行為になる。
  その PR を名指しした明示要求がない限りマージしない。
- **検証の質は実行権限の代わりにならない**: diff 精読・CI green・
  依存の実在確認をどれだけ丁寧に行っても、無許可マージの正当化にはならない。
  「内容が正しいか」と「実行してよいか」は別の判断である。
- **待つことを勧めるとき**: マージを「次のリリースと一緒に」のように待つよう勧める前に、今マージしたときと待った
  ときで何が変わるかを確かめる（動くデプロイや配信、その中身が今のものと変わるか、待つ先の予定）。勧めるときは、
  変わることを理由に、日付か「どの PR がマージされたら」のような確かめられる出来事を期限に書く。何も変わらないとき、
  または期限を言えないときは、待つことを勧めず、分かったことと分からないことを添えて、今マージするかを聞く。
  期限を書かずに待つよう勧めていたと気づいたら、同じことを確かめて聞き直す。期限の無い先送りは、終わる条件が無いまま
  PR を残す。

※実行系アクション全般（デプロイ・公開・外部送信など git 以外を含む）の
承認原則はグローバル指示「曖昧な回答は承認ではない」節が正本である。
本節はその原則を git / GitHub 操作（PR マージ）へ適用した詳細規律の正本である。

### PR マージ時の戦略（明示要求があった場合のみ適用）

ユーザーがマージを要求したら merge commit 形式を使い、
併せて `--delete-branch` でリモートブランチを消す。

```bash
gh pr merge <number> --merge --delete-branch
```

`--delete-branch` はマージ済みのリモートブランチを削除し、ローカルブランチも削除しようとする
（ローカルでどこまでやるかは下の「`gh pr merge` を打つ前」の表）。
マージ済みブランチを残すと、次に切るときに古いものを選ぶ余地が生まれる。
削除してもマージコミットから復元できるので不可逆ではない。
この削除はマージの名指しに含まれる。別に承認を取らない。

`--squash` / `--rebase` は使用しない。理由:

- マージ履歴が残るため、後で「どの PR でこの変更が入ったか」を `git log --first-parent` で辿れる
- 個別コミットの粒度（git-commit skill で revert 可能性最優先に設計したもの）を保てる
- squash は粒度を潰し、rebase は merge commit のメタ情報（PR 番号への参照等）を失わせる

ユーザーが明示的に `--squash` / `--rebase` を指示した場合のみ従う。
その場合は、リスクを警告した上で実行する。

git-workflow のルール 8（ローカルでの `git merge` 禁止）と矛盾しないこと:

- **ローカルブランチの統合**: `git rebase`（git-workflow のルール 8）
- **リモート PR のマージ**: `gh pr merge --merge`（このルール）

両者は対象が異なる。

### `gh pr merge` を打つ前

`--delete-branch` を付けると、gh はマージの後、リモートのブランチを消す前に、ローカルでも
git を動かす。何をするかは、PR の head（作業ブランチ）をどの worktree がチェックアウトして
いるかと、gh を打つ場所で決まる（gh v2.102.0 の `pkg/cmd/pr/merge/merge.go` の
`deleteLocalBranch`）。`git worktree list` で各 worktree のブランチが分かり、1 行目が
main worktree である。ローカルに `<head>` が無ければ、gh はローカルで何もしない。

| head をチェックアウトしている worktree | gh を打つ場所   | gh がローカルで行うこと                                                                                                                                                                                              |
| -------------------------------------- | --------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| どこにも無い                           | どこでも        | `git branch -D <head>`                                                                                                                                                                                               |
| main worktree                          | その worktree   | `git checkout <base>`（ローカルに無ければ `git checkout -b <base> --track origin/<base>`）→ `git pull --ff-only origin <base>` → `git branch -D <head>`。`<base>` がほかの worktree にあれば、警告を出して何もしない |
| main worktree                          | linked worktree | 警告を出して何もしない                                                                                                                                                                                               |
| linked worktree                        | その worktree   | 警告を出して何もしない                                                                                                                                                                                               |
| linked worktree                        | ほかの worktree | `git worktree remove -- <head の worktree>` → `git branch -D <head>`                                                                                                                                                 |

打つ前に次の 4 つを確かめる。

1. **head がほかの linked worktree にあるなら、その worktree で打つ。** ほかの worktree から
   打つと、gh はその worktree を `git worktree remove` で消す。変更や未追跡ファイルがあれば
   拒否されてローカルの削除を飛ばすが、無ければ `.gitignore` で無視されたファイルごと消える。
   その worktree は、ほかのセッションの作業場所であることが多い。その worktree で打てば、
   gh はローカルに触れない。移るのはそのコマンドの間だけにする。
   head が main worktree にあるときは、main worktree では打たない（git-workflow のルール 12）。
   自分の linked worktree から打てば、gh は警告を出してローカルに触れない。

   ```bash
   (cd <head の worktree> && gh pr merge <number> --merge --delete-branch)
   ```

   その worktree に残るブランチは、その worktree が head を離れた後、次にマージしたときの
   一括削除（「マージ済みのローカルブランチは残さない」）で消える。最終応答に、残って
   いることを書く。

2. **push していないコミットが無いこと。** ローカルに `<head>` があれば、`git fetch origin`
   の後に `git log --oneline origin/<head>..<head>` が空であることを確かめる。マージされるのは
   リモートの head までで、gh の `git branch -D` はその先のコミットも消し、どのブランチからも
   辿れなくなる。PR を番号で指定すると、gh はローカルとのずれを警告しない。空でなければ
   マージせず、ユーザーに伝える。
3. **自分の worktree で head をチェックアウトしているなら、未コミット変更が無いこと。**
   `git status --porcelain --untracked-files=normal` に出力があれば、git-branch のルール 7 を踏む（選択肢は「表の例外」）。
   コミットしても push しなければマージに入らず、2. の条件を満たさなくなる。持ち込むと、main worktree では
   gh が `git checkout <base>` で変更を `<base>` へ移すか、checkout が拒否されて、リモートの
   ブランチを消さないままエラーで止まる。linked worktree では gh は触れないが、直後の追従で
   同じルール 7 を踏むので、ここで済ませる。stash は
   `git stash push -u -m "<head>: <退避した変更の内容>"` で取り、直後に
   `git stash list --format='%gd %H %gs'` でその行の OID を控える（以降のコマンドにそのまま書く。
   シェル変数は次の Bash の呼び出しに残らない）。gh がマージせずに止まったら、
   head の上で `git stash apply <控えた OID>` で戻し、自分の stash を消す（消し方と、apply が
   exit 1 で終わったときの扱いは、git-branch のルール 3 (b) 例外 1 の戻す手順と同じ）。
   マージまで進んだら、最終応答に、stash した変更がマージした PR に入っていないことも書く。
4. **この PR の head を base にしている open な PR（積んだ PR）が無いこと。** あれば、先に
   その PR の base をこの PR の base へ付け替える。`--delete-branch` で head を消すと、
   GitHub は積んだ PR を付け替えずに閉じる（2020 年の changelog は付け替えると書いているが、
   `gh pr merge --delete-branch` で head を消すと閉じる。2026-10-20 に実測）。

   ```bash
   gh pr list --base <head> --state open --json number,title,author
   gh pr edit <積んだ PR の番号> --base <この PR の base>
   ```

   付け替えはこのマージの名指しに含める。`--delete-branch` の削除と同じく、名指しされた
   マージで積んだ PR を閉じないための操作である。ただし積んだ PR の author が自分（AI が
   作ったもの）でなければ、付け替えも下の復旧もせずに止めてユーザーに確認する。マージの後に、
   積んだ PR が `gh pr view <番号> --json state,baseRefName` で OPEN かつ付け替え先を向いていることを
   確かめる。

   閉じられてしまったら、次の順で戻す。PR の番号を残すにはこの順しかない。

   ```bash
   gh pr view <マージした PR の番号> --json headRefOid --jq .headRefOid   # マージ前の head の SHA
   git push origin <SHA>:refs/heads/<head>
   gh pr reopen <積んだ PR の番号>
   gh pr edit <積んだ PR の番号> --base <この PR の base>
   gh pr view <積んだ PR の番号> --json state,baseRefName   # OPEN で、付け替え先を向いていること
   git push origin --delete <head>
   ```

   作り直しの push は git-workflow のルール 5 の例外で、git-push skill を通さない。`<SHA>` は
   マージした PR の `headRefOid` から取り、reflog などからは拾わない。例外が認めるのは、
   リモートにあったコミットを戻す push だけである。作り直し・reopen・付け替え・削除は、この
   マージの名指しに含める。名指しされたマージで閉じた積んだ PR を元に戻す操作である。削除の前の
   `gh pr view` で OPEN かつ付け替え先を向いていなければ、作り直したブランチを残して止め、最終応答に
   書く。削除を auto mode に止められたら、下の「リモートに残ったマージ済みブランチ」と同じく、
   回避せずにコマンドを示して終える。

stdout が端末でないと、gh はマージの成功もブランチの削除も出力せず、警告とエラーだけを出す
（`infof` は `IsStdoutTTY()` のときだけ書く）。exit が 0 以外でも、マージは済んでいることがある。
再実行せずに `gh pr view <number> --json state` で確かめる。`{"state":"MERGED"}` で、
`git ls-remote --exit-code --heads origin refs/heads/<head>` が exit 0（head がリモートに残っている）なら、
`git push origin --delete <head>` で消す。マージの名指しに含まれる削除なので、下の
「リモートに残ったマージ済みブランチ」の、名指しがある場合に当たる。

### マージした直後にベースを最新へ戻す

マージが完了したら、その場でベースブランチへ戻して追従させる。
作業ブランチに留まったままにしない。

誰がマージしたかによらない。自分が `gh pr merge` したときも、ユーザーが
「マージした」と伝えてきたときも、次の作業に入る前にこの手順を踏む。

ただし、この手順を踏むのは、自分の worktree がマージした head をチェックアウトしていたとき、
統合ブランチか detach した HEAD にいるとき、またはセッションの開始時に作られたブランチ
（デスクトップアプリの `claude/<名前>` など）の上にいて `git log --oneline <base-ref>..HEAD` が
空のときである。開始時のブランチから追従したなら、そのブランチも直後の一括削除で消える。
ほかの作業ブランチの上にいるなら、
`git fetch --prune origin` だけにしてそのブランチに留まる。そのブランチの作業はまだ終わっていない。
下の「マージ済みのローカルブランチは残さない」の一括削除も流さない（理由はその節）。

切り替えの前に git-branch のルール 7（未コミット変更の扱い）を踏む。この場面では
「そのまま持ち込む」を選べない（git-branch のルール 7 の「表の例外」）。stash を選んだら
`git stash push -u -m "<元のブランチ>: <退避した変更の内容>"` で退避してから切り替える。
マージの前に stash していれば、ここでは何も出ない。

切り替えは自分の linked worktree で行い、main worktree では行わない（git-workflow の
ルール 12）。`<base-ref>` によらず、`origin/<base>` に detach する。統合ブランチの上にいても
detach する。切り替えた後は、git-branch のルール 3 (d) の「直前の操作」の表で確かめる。

```bash
git fetch --prune origin
git switch --detach origin/<base>
```

`git switch <base>` で切り替えないのは、linked worktree が `<base>` をチェックアウトすると、
ユーザーが main worktree で `<base>` に切り替えられなくなるためである（`'<base>' is already used by
worktree at '<path>'`）。ローカルの `<base>` は、下の「マージした後にローカルの `<base>` を
早送りする」で更新する。追従から下の掃除までの `<base-ref>` は、`origin/<base>` として読む。
早送りできなかったときも、ローカルの古い `<base>` と比べずに済む。

gh が作業ブランチのローカル削除を飛ばしたとき（上の表の「警告を出して何もしない」行）は、
警告が勧める手順（`git worktree remove`、ほかの worktree の切り替え、`git branch -D`）に
従わない。worktree を消すか、ほかの worktree の作業ツリーを動かすことになり、`-D` は
未マージのコミットも黙って消す（git-workflow のルール 6）。自分の worktree が head をチェックアウト
していたなら、切り替えた後の一括削除（下の「マージ済みのローカルブランチは残さない」）で消える。
ユーザーが squash / rebase でマージした head は `--merged` に出ず、ほかの worktree がチェックアウト
している head は `+` の行として除かれるので、どちらも一括削除で消えない。扱いは下の
「マージ済みのブランチを掃除する」の、一括削除の結果の項にある。

stash した変更は、detach した HEAD の上で pop しない。そこは次に切るブランチの起点で、
そこにある未コミット変更は、次に切るブランチへ持ち込む前提で扱われる（git-branch のルール 7 の表の 1 行目）ので、別件が混ざりうる。次の作業で
使うなら、そのブランチを切った後に git-branch のルール 3 (b) 例外 1 の戻すかの表で決める。
使わないまま作業を終えるなら、最終応答に退避したときのメッセージと、戻し方（作業ブランチを
切ってから `git stash list` でメッセージから番号を探し、`git stash pop stash@{N}` する）を書く。

### マージした後にローカルの `<base>` を早送りする

追従の後に、ローカルの `<base>` をリモートの最新へ早送りする。ユーザーが main worktree で
次の作業を始めるときに、古い `<base>` から始めずに済む。上の追従の条件によらず、ほかの
作業ブランチに留まって `fetch` だけにしたときも、マージのたびに流す。ローカルに `<base>` が
無ければ何もしない。

`<base>` のチェックアウト先を `git for-each-ref --format='%(worktreepath)' refs/heads/<base>` で
見て、次の表で決める。出力が空ならどこにも無い。

| `<base>` のチェックアウト先 | すること                                                                                                                                  |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| どこにも無い                | `git fetch origin <base>:<base>`。ref だけを動かし、作業ツリーに触れない                                                                  |
| 今の worktree               | 追従で detach しなかった（`fetch` だけにして作業ブランチに留まった）ときにだけ起きる。そのブランチ（積んだ PR のベースなど）は触らない    |
| main worktree               | 下の条件を満たすときだけ `git -C <main worktree のパス> pull --ff-only origin <base>`。満たさなければ触らず、このコマンドを最終応答に書く |
| ほかの linked worktree      | 触らない。ほかのセッションの作業場所である。そのパスと、`<base>` が古いままであることを最終応答に書く                                     |

main worktree で流すのは、`git -C <main worktree のパス> status --porcelain --untracked-files=normal` の
出力が空のときだけである。これが git-workflow のルール 12 の、main worktree に触れてよい例外に
当たる。未コミット変更か未追跡のファイルがあれば、ユーザーが作業の途中なので触らない。main worktree の
中に置いた linked worktree は、無視されていなくてもこの出力に出ない（Git 2.54.0 で実測）。
`EnterWorktree` で移ったセッションでは、Claude Code が `git -C <main worktree のパス>` を拒否することがある
（`a worktree-isolated session's git operations must target its own worktree`）。このときは次の順で、
隔離を一度抜けて流し、同じ worktree に戻る。ユーザーは、この場面で `ExitWorktree`（`keep`）と
`EnterWorktree`（`path`）を呼ぶよう頼んでいる。抜けて流すのはユーザーが選んだ手順で、拒否の迂回に
当たらない。隔離の中から `cd` や `--git-dir`、`GIT_DIR` / `GIT_WORK_TREE` で main worktree を指すのは迂回なので使わない。

1. `ExitWorktree` を `action: "keep"` で呼ぶ。`remove` にしない。無視されたファイルごと worktree が消える
2. 上の `status --porcelain` と `pull --ff-only` を流す
3. `EnterWorktree` に今の worktree のパスを `path` で渡して戻り、`git rev-parse --show-toplevel` がそのパスか確かめる。
   2 で `status` が空でなかったときも、`pull` が下の表のどれかで失敗したときも、止まる前にここで戻る

戻ってから下の掃除へ進む。抜けたまま掃除すると、`-d` を main worktree で流すことになり、pull を
飛ばしたか失敗したときは main worktree の古い HEAD で判定する。戻れなかったとき（`EnterWorktree` が
拒否された、`--show-toplevel` が違う）は、掃除も以降の git 操作とファイル編集もせず、worktree のパスと
状態を最終応答に書く。`ExitWorktree` が抜ける worktree が無いと返したとき（セッションが最初から worktree で
始まったときなど）と、抜けた後も拒否されたときは、回避せず、状態を確かめられなかったことと、
上の `pull --ff-only` のコマンドを最終応答に書く。

早送りできなかったときは、force も rebase もせずに止まる。

| 結果                                                                                                       | 意味と扱い                                                                                                                                                                            |
| ---------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `fetch` が exit 1 `! [rejected] ... (non-fast-forward)`、`pull` が exit 128 `Not possible to fast-forward` | ローカルの `<base>` にリモートに無いコミットがある。`git log --oneline origin/<base>..<base>` の出力を最終応答に書く（git-workflow の「ローカルの `<base>` を早送りする」と同じ扱い） |
| `pull` が exit 1 `would be overwritten by merge`                                                           | 確かめた後にユーザーがファイルを足した。作業ツリーは変わっていない。拒否されたファイルと、上の `pull --ff-only` のコマンドを最終応答に書く                                            |
| `pull` が exit 1 `Unable to create '...index.lock': File exists`                                           | ユーザーかほかのセッションの git が main worktree で動いている。lock は消さず、上の `pull --ff-only` のコマンドを最終応答に書く                                                       |

「ファイルが無い」「変更が反映されていない」と判断する前に、ブランチのずれを
疑う。マージ済みの変更は `origin/<base>` にあっても手元には無い。

```bash
git fetch origin
git log --oneline HEAD..origin/<base>   # 空でなければ、マージ済みの変更が今の HEAD に無い
```

### マージ済みのブランチを掃除する

**マージ済みのローカルブランチは残さない。** ベースへ追従した直後に、毎回下のコマンドで
まとめて消す。マージした head のほかに、次のものもベースに取り込まれていれば消える。

- セッションの開始時に作られ、使われずに残ったブランチ（デスクトップアプリの `claude/<名前>` など）。作業は git-branch のルール 3 で切ったブランチで進めるので、開始時のブランチにはコミットが載らない
- 前にマージしたとき、ほかの worktree がチェックアウトしていて消せなかった head

追従の直後に限るのは、`-d` の判定の相手がブランチで違うためである。upstream が残っていれば
その upstream、upstream が無いか追跡先が消えた（`gone`）ブランチは HEAD に取り込まれているかで
判定する。マージした head は `fetch --prune` の後たいてい `gone` になるので、HEAD がその
ブランチを含んでいないと（マージより前に切った作業ブランチの上など）`not fully merged` で
拒否される（Git 2.54.0 で実測）。追従の直後なら、
`--merged <base-ref>` と `-d` が比べる HEAD が同じコミットを指す。

```bash
# リモートで消えたブランチの remote-tracking ref を落とす
git fetch --prune origin

# 追跡先が消えたローカルブランチを拾う
git branch -vv | grep ': gone]'

# ベースにマージ済みのローカルブランチをまとめて消す
git branch --merged <base-ref> | grep -vE "^[*+]|^\s*(main|master|develop)$" | xargs -r git branch -d
```

`grep -v "^\*"` だけでは足りない。ローカルに `<base>` があれば、
`git branch --merged <base-ref>` の出力にはたいてい `<base>` 自身が含まれる
（`<base-ref>` そのものか、`<base-ref>` にマージ済みだから）。`*` は現在いる
ブランチにしか付かない。追従したベース自身は `*` か `+` で外れるが、ほかの統合ブランチ
（develop に追従したときの、どこでもチェックアウトされていない master など）は名前でしか
守られない。統合ブランチ名を明示的に除外すること。

ほかの worktree でチェックアウトされているブランチには `+` が付く。`-d` はそれを消せない
ので、`+` の行も除外する。除外しないと `+` をブランチ名として渡してしまい、
`error: branch '+' not found` が出て exit 1 になる。

`-d` は未マージのものを拒否するので安全で、git-workflow のルール 6 の `-D`（未マージの
強制削除）とは別物である。ローカルの掃除に承認は要らない。

一括削除の結果は次のように扱う。

- `Deleted branch <名前> (was <SHA>)` の行は、最終応答にそのまま書く。自前のコミットが無いブランチも消えるので、要るものがあれば `git branch <名前> <SHA>` で戻せるようにする
- `-d` が拒否したもの（`not fully merged`、`used by worktree`）は、git の hint に従って `-D` で消さない。`-D` は git-workflow のルール 6 の要承認操作なので、一括削除の流れでは使わない。拒否があるとパイプラインの exit は 0 以外になるが、ほかのブランチは消えている。stderr に `fatal:` が出ていたら、`<base-ref>` の取り違えなどで何も消えていない
- マージした head と、`: gone]` に出たブランチのうち、一括削除で消えなかったものは消さずに最終応答に書く。ほかの worktree がチェックアウトしている（`+`）、squash / rebase でマージされた、追従したのとは別のベースへマージされた、マージされずに閉じた PR のもの、push していないコミットがある、などが当たる。消したいものがあれば、ユーザーに確かめてから `-D` を使う

**リモートに残ったマージ済みブランチは、名指しか承認を得てから消す。** ユーザーが
マージした場合や、GitHub 側で自動削除されない場合に残る。通常 push と違い、
頼まれた作業の成果物ではないものをリモートで消す操作なので、マージ後の掃除として
自分の判断では消さない（auto mode もこれを止める）。

- ユーザーがそのブランチの削除を名指ししているなら、確認せずに実行する
- 名指しが無く対話時なら、`AskUserQuestion` で消してよいか確認する
- 名指しが無く非対話時なら、実行せず、最終応答で次のコマンドを示して終える
- auto mode に止められたら、回避せずにコマンドを示して終える

```bash
git push origin --delete <branch>
```

`git push --delete` はコミットを送らないので、git-push skill（push 前の品質チェック）は通さない。

マージした head が `git ls-remote --exit-code --heads origin refs/heads/<head>` で exit 0（リモートに
残っている）なら、リポジトリの `delete_branch_on_merge`（マージした PR の head を GitHub が消す
設定）を `gh api 'repos/{owner}/{repo}' --jq .delete_branch_on_merge` で確かめる（`{owner}` と
`{repo}` は gh が今のリポジトリで埋める）。

| 値      | すること                                                                                                                                                             |
| ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `true`  | 設定は変えない。残っている head は上の箇条のとおりに扱う                                                                                                             |
| `false` | `gh api -X PATCH 'repos/{owner}/{repo}' -F delete_branch_on_merge=true` でオンにすることも提案する。リポジトリの設定を変える操作なので、ユーザーの承認を得てから流す |
| `null`  | このトークンでは設定を読めない（read 権限だけのリポジトリで実測）。提案せず、設定を変えられる人に頼むよう最終応答に書く                                              |

## チェックリスト

- [ ] PR を作る前に 5 つの手順を上から流したか？
      （飛ばすと、古いベースとの比較や、ref が無いときの空を合格と読むことになる）
- [ ] `<base-ref>..HEAD` を説明文と突き合わせたか？
      （※合格条件は「空」ではなく「説明文と一致」。同じコマンドでも期待値が違う）
- [ ] `HEAD..<base-ref>` が空か、空でなければ衝突が無いと確かめたか？
      （`<base>..origin/<base>` では分からない。自分のブランチが遅れていても空が出る。
      衝突ありなら rebase だが、ルール 6 の要承認操作である）
- [ ] PR をマージする場合、その PR を名指しした明示要求があるか？
      （曖昧な回答・URL 提示だけでは承認ではない）
- [ ] PR マージ時は `--merge --delete-branch` を使っているか？
      （merge commit 形式で、リモートのブランチを消す。ローカルは gh が飛ばすことがある）
- [ ] マージの前に 4 つを確かめたか？
      （head がほかの linked worktree にあるならそこで打つ。
      `git log --oneline origin/<head>..<head>` が空。
      自分の worktree が head をチェックアウトしているなら未コミット変更が無い。
      head を base にしている積んだ PR があれば、先に base を付け替える）
- [ ] gh の exit が 0 以外のとき、再実行せずに `gh pr view <number> --json state` を見たか？
- [ ] マージした後、自分の linked worktree を `origin/<base>` に detach したか？
      （マージした head の上か、統合ブランチか detach した HEAD、または `<base-ref>..HEAD` が
      空の開始時のブランチ（`claude/<名前>` など）にいたときだけ。
      ほかの作業ブランチの上なら `fetch` だけにして留まる。
      `<base-ref>` によらず `fetch --prune` と `switch --detach origin/<base>` にし、`switch <base>` はしない。
      作業ブランチに留まると手元が遅れ、次に切るブランチが古いベースを指す。
      ユーザーがマージした場合も同じ。未コミット変更は持ち込まない。
      stash したなら detach した HEAD の上で pop しない）
- [ ] 追従の後に、ローカルの `<base>` を早送りしたか？
      （どこにも無ければ `fetch origin <base>:<base>`。main worktree にあれば、
      `status --porcelain --untracked-files=normal` が空のときだけ `git -C <main> pull --ff-only`。
      `git -C` を拒否されたら `ExitWorktree`（keep）で抜けて流し、`EnterWorktree`（path）で戻ってから掃除する。
      ほかの linked worktree にあれば触らない。早送りできなければ止まって最終応答に書く）
- [ ] 追従した直後に、マージ済みのローカルブランチをまとめて消したか？
      （使われなかった `claude/*` なども消える。ほかの作業ブランチの上では流さない。
      拒否されたものを `-D` で消さず、消したものと残ったものを最終応答に書く）
- [ ] リモートに残ったマージ済みブランチを、名指しも承認も無しに消していないか？
      （残っていたら `delete_branch_on_merge` を確かめ、`false` ならオンにすることも提案する）
- [ ] 「ファイルが無い」と言う前に `git log --oneline HEAD..origin/<base>` で遅れを確認したか？
