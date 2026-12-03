---
name: improve-logic
description: テスターの指示、集計、人が直した文面の差分をもとに、営業ロジック（profile/strategy/）を書き換えて新しいバージョンとして確定する。以前のバージョンに戻すこともできる。「件名を短くして」「狙う業種を変えて」「工務店向けの文面の型を足して」「前のロジックに戻して」と言われたときに使う。
---

# 営業ロジックの改善

AI が変えてよいのは `profile/strategy/` の中だけ。送信上限・送信間隔・送信時間帯などの固定ルールは変えられない（変えようとしても確定できない）。

## 手順

1. 材料を集める:
   - 集計: `uv run salesai report --by version,industry --json`
   - 人が直した文面: `uv run salesai draft list --status sent --full --json`（`body_ai` と `body_final` の違い）
   - 現在のバージョン: `uv run salesai strategy list --json`
   - クライアント評価: `uv run salesai lead list --client-eval want --json` と `--client-eval no`。「営業したい」と「営業対象外」の違い（区分、事業内容、規模、SNS、情報源）を比べる
   - 集計の `funnel.by_category`（区分ごとの営業したい率）
   - 探し方ごとの成果: `uv run salesai report --by source --json`（一覧ページ・検索語ごとの送信対象と営業したい率）と
     `uv run salesai lead searches list --json`（試した探し方と、新しい候補の数）
2. `profile/strategy/targeting.md`、`profile/strategy/messaging.md`、`profile/strategy/scoring.md`、`profile/strategy/references.md`、`profile/strategy/templates/*.md` を編集する。
   - 「営業対象外」が多い特徴は除外条件に足す。「営業したい」に多い特徴は採点の配点を上げる。
   - 営業したい率が高い探し方は `targeting.md` の「## 探す場所」の上へ動かし、成果のない探し方は外す。
     送信対象にならない相手が多い特徴は「## 足切り」に足す（サイトを開く前に外せるようにする）。
     営業したい相手に多い合図（開業・求人など）は「## シグナル」に足す。
   - `scoring.md` の配点は合計100点にする。
   - 見出し（`## 業種` など）は消さない。文字数は数値で書く。
   - 差し込み項目は `{{company}}`、`{{owner_name}}`、`{{business}}`、`{{industry}}`、`{{region}}`、`{{memo}}`、`{{sender_name}}`、`{{sender_company}}` だけ。
   - 文面の型を足すときは、`profile/strategy/templates/` に英小文字・数字のファイル名（例 `type2.md`）で置く。1行目は `# 型: 名前`、次の行は `使う相手: 区分の名前や業種`（すべての相手なら書かない）、1行あけて本文。「使う相手」のない型は1つだけにする。
   - 文面の型を消すときは、そのファイルを消す。型は1つ以上残す。
3. 形式を検査する: `uv run salesai strategy validate --json`。不合格なら `error.details` に従って直す。
4. 変更点（差分）をテスターに見せ、確定してよいか確認する。アプリの画面から頼まれたとき（途中で質問に答えられないと依頼文にあるとき）は、確認を待たずに確定し、変更点を報告する（あとで戻せる）。定期実行の振り返りでは確定せず、`uv run salesai strategy propose --note "…" --json` で改善案として取っておく（テスターがホームで確定する）。
5. 確定する:

   ```
   uv run salesai strategy commit --note "件名を25文字以内に短縮" --json
   ```

   - `profile/strategy/` 以外に変更があると確定できない。そのときは `profile/strategy/` 以外の変更を元に戻す。
6. 新しいバージョン番号と、変えた点を伝える。

## 元に戻す

- 「前に戻して」と言われたら、`uv run salesai strategy list --json` で番号を確かめ、`uv run salesai strategy rollback <番号> --json` を実行する。

## できないこと

- 「送信上限を上げて」「間隔を短くして」などは、コードの固定ルールなので変えられないと伝える。設定画面で下げることはできる。
