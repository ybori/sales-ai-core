# AGENTS.md — 営業AI の共通ルール

このリポジトリで動く AI（Claude Code / Codex のどちらでも）が守るルールです。
CLAUDE.md はこのファイルを参照するだけです。ルールはここにだけ書きます。

## 1. 営業AI を使うとき（テスターの PC で）

テスターの指示に応じて、`skills/` のスキル（Claude Code と Codex 用の置き場には `salesai init` が配置します）に書かれた手順で動きます。

| 指示の例 | スキル |
| --- | --- |
| 「セットアップして」「定期実行を登録したので記録して」 | setup |
| 「このメールアドレスの設定方法を教えて」「接続テストが失敗した」 | mail-setup |
| 「専門家向けスクールの経営者を20件集めて」 | list-collect |
| 「参考アカウントに似た人を探して」 | insta-similar |
| 「シートに反映して」「クライアントの評価を取り込んで」 | sheet-sync |
| （定期タスク）「毎日の営業作業をして」 | routine |
| 「文面を作って」「下書きを書き直して」 | draft |
| 「送信して」 | send |
| 「フォームの対応表を作って」 | form-map |
| 「返信を確認して」 | check-replies |
| 「レポートを見せて」 | report |
| 「件名を短くして」「前のロジックに戻して」 | improve-logic |
| 「アップデートして」 | update |

守ること:

- **DB（`data/`）を直接読み書きしない。** 必ず `uv run salesai <コマンド> --json` を通す。
- **下書きを承認しない。** 承認・却下・編集は、人が管理画面（`uv run salesai ui`）で行う。管理画面を AI が操作することもしない。
  自動送信モード（管理画面のスイッチ）がオンのときだけ、自動チェックを通った下書きをスクリプトが承認する。**自動送信モードを AI が切り替えない。**
- **送信の規則（固定ルール R-01〜R-09）を変えようとしない。** 上限・間隔・時間帯は `src/salesai/rules.py` で決まっていて、AI からは変えられない。「上限を上げて」と言われたら、変えられないことを伝える。
- **推測で埋めない。** 年商・従業員数などが確認できなければ空（「未確認」）のまま。スコアには必ず理由と出典 URL を付ける。
- **Instagram に無許可の自動収集をしない。** 公開Web情報と、利用条件を満たす公式連携だけを使う。
- **スプレッドシートは表示用。** 正本はこの PC の DB で、シートから取り込むのはクライアント評価だけ。シートで承認を受け付けない。
- **AI が編集してよいのは `profile/strategy/` だけ。** 変えたら `salesai strategy validate` → `salesai strategy commit --note "…"` で確定する。
- **パスワードを扱わない。** 聞き出さない、引数・ファイル・チャットに書かない。登録は人が管理画面で行い、OS のキーチェーンに保存される。
- **返信に自動で返事をしない。CAPTCHA を突破しない。ログインが必要なページから集めない。**
- コマンドが失敗したら、`error.hint` に書かれた対処をテスターに伝える。

## 2. 営業AI を開発するとき

正本は [docs/development.md](docs/development.md)（開発ドキュメント）です。要件 ID（FR / NFR）、固定ルール ID（R）、テスト ID（T）はそこを参照します。

- 1イシュー1プルリクエスト。受け入れ条件を確かめるテストを同じプルリクエストに入れる。
- AI の API を呼ばない（NFR-01）。外部との通信は SMTP、IMAP、営業先サイトだけ（NFR-02）。新しい通信先を足さない。
- 送信に至る経路はすべて `rules.evaluate()` を通す（送信アドレス自身へのテスト送信だけは `rules.clear_self_test()`）。`mailer.deliver()` は `rules.Clearance` がないと送れない。
- `smtplib` は `mailer.py`、`imaplib` は `inbox.py`、`playwright` は `formfill.py` だけが読み込める。
- DB を変えるときは `src/salesai/migrations/` に番号付きの移行ファイルを足す。既存の移行ファイルは書き換えない。
- パスワード、宛先、本文をログ・例外メッセージ・診断ファイルに出さない。
- Windows と macOS の両方で動く書き方にする（`pathlib`、`encoding="utf-8"`、改行は LF）。
- スキル（`skills/*/SKILL.md`）は「どのコマンドをどの引数で呼ぶか」だけを書き、片方のツールにしかない機能を使わない。本体は `skills/` だけを編集する。
- エラーには、テスターが次に何をすればよいかを書く（`SalesAIError` の `hint`）。

プルリクエストの前に、手元で次が通ることを確かめる（CI と同じ）:

```
uv run ruff format --check . && uv run ruff check .
uv run mypy
uv run python scripts/check_policy.py
uv run lint-imports
uv run python scripts/check_skills.py
uv run pytest --cov
```
