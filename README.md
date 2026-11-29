# 営業AI（sales-ai）

テスターが **自分のPC** と **自分のAIサブスク（Claude Code または Codex）** だけで、
リスト収集 → 文面作成 → 承認 → メール送信 → 返信と配信停止の検知 → レポート → 営業ロジックの改善
までを回せるツールです。外部サーバーも AI の API も使いません。

- AI は「調査・判定・文面作成」だけを行い、送信や集計はスクリプトが行います。
- 送信の前に、必ず人が管理画面で承認します。
- 送信の可否は固定ルール（上限・間隔・時間帯・停止リストなど）をスクリプトが判定し、AI からは変えられません。

> 名称は仮です。開発ドキュメントの正本は [docs/development.md](docs/development.md) です。
> **これから（2026-11-29 決定）**：導入を簡単にするため、**デスクトップアプリ（macOS・Windows）**にして、このリポジトリの**公開リリース**から配ります。
> GitHub のアカウントや Git は不要になり、アプリが AI ツールを裏で呼び出し、定期実行（夜に収集・文面作り、朝に確認）も受け持ちます。
> 計画は開発ドキュメントの M7〜M12（[画面案](https://claude.ai/artifact/EPz5bodgwyBuZ1XDnihAQc)）。アプリができるまでは、下の方法で使えます。
**利用者ごとの内容はプロファイルに置きます。** 狙う相手の区分、採点の基準、参考 Instagram アカウント、文面の方針は `profile/`（リポジトリに含めない）にあり、
初回は汎用の見本 [`profile.example/`](profile.example/) から作られます。コードは共通なので、同じリポジトリを別の利用者にも使えます。
参考アカウントに似た事業者の発掘と、100点満点の営業適合スコアで優先順位を付けます。

## はじめかた（今の方法）

受け取った方向けの1枚の手順は [docs/quickstart.md](docs/quickstart.md) にあります。流れは次の4つです。

1. リポジトリを PC に取得する（GitHub Desktop の「Clone」が簡単です）。
2. そのフォルダを Claude Code か Codex で開き、**「セットアップして」** と伝える。
   必要なソフトの導入・初期設定・診断・毎日の作業（定期実行）の登録・管理画面の起動まで、AI が自動で行います。
3. 開いた管理画面で、送信者情報と、送信アドレスのパスワードだけを入れる（メールの設定は自動で入ります）。
4. 次からは、フォルダの中の **`はじめる-Mac.command`**（Mac）または **`はじめる-Windows.bat`**（Windows）をダブルクリックし、メニューで番号を選ぶ。

| 番号 | できること |
| --- | --- |
| 1 | デモを見る（架空のデータ・送信しません） |
| 2 | 営業AI を使う（初回はセットアップ画面が開きます。定期実行が未登録なら、そのことを案内します） |
| 3 | 最新版に更新する（データは消えません。取得できないときは GitHub Desktop の Pull を案内します） |
| 4 | 困ったとき（診断と、伏せ字済みの診断ファイルの書き出し） |
| 5 | デモのデータを作り直す |

コマンドを使う場合や、AI に「セットアップして」と頼む方法は、以下の「使い方」を参照してください。

## しくみ

```
テスター
  │ 自然文で指示                 │ ブラウザで操作（承認・設定）
  ▼                              ▼
Claude Code / Codex            管理画面（127.0.0.1 のみ）
  │ skills/ の手順を読んで実行    │
  ▼                              ▼
salesai コマンド（入力の検証・固定ルール・記録）
  │
  ├─ SQLite（data/salesai.db、git 管理外。正本）
  ├─ Google スプレッドシート（書き出しとクライアント評価の取り込み。AI のコネクタ経由）
  ├─ profile/strategy/（営業ロジック。AI が編集し、版ごとの写しを profile/versions/ に残す）
  ├─ OSのキーチェーン（パスワード）
  └─ 外部：SMTP / IMAP / 営業先サイト だけ
```

アプリ版の構成（アプリ → AI ツールの呼び出し → salesai）は、開発ドキュメント 3.1 を参照してください。

AI は DB を直接触らず、必ず `salesai` コマンドを通します。入力の検証と固定ルールの判定が1か所に集まるので、
Claude Code と Codex のどちらから呼んでも同じ結果になります。

## 使い方（テスター向け）

詳しくは [docs/tester-guide.md](docs/tester-guide.md)（草案）を参照してください。

1. リポジトリを取得し、そのフォルダで AI に「このリポジトリをセットアップして」と伝える
   （中身は `scripts/install.sh` / `scripts/install.ps1` → `salesai init` → `salesai doctor` → `salesai ui`）。
2. 開いた管理画面の「初回セットアップ」で、送信者情報・送信アドレス・上限と時間帯を登録する。
3. AI に「都内の製造業を10社集めて文面を作って」と伝える。
4. 管理画面の「承認待ち」で文面を確認・編集し、承認する。
5. AI に「送信して」「返信を確認して」「レポートを見せて」「件名を短くして」と伝える。

| AI への指示の例 | スキル（`skills/`） | 呼ぶコマンド |
| --- | --- | --- |
| セットアップして | setup | `init` `doctor` `routine register` `ui`（定期実行の登録まで一括） |
| このアドレスの設定方法を教えて | mail-setup | `account detect` |
| 〇〇を20件集めて | list-collect | `lead add` `lead update` |
| 参考アカウントに似た人を探して | insta-similar | `lead add`（`source: instagram`） |
| シートに反映して / 評価を取り込んで | sheet-sync | `sheet export` `lead feedback` |
| （定期タスク）毎日の営業作業をして | routine | `routine start` → 上のスキルを順に → `routine finish`。管理画面でオフなら何もしない。承認と本番送信はしない |
| 文面を作って / 書き直して | draft | `lead list` `draft list` `draft put` |
| 送信して | send | `send --preview` → `send`（`--channel email/form`） |
| フォームの対応表を作って | form-map | `form map-put` |
| 返信を確認して | check-replies | `replies sync` `deal set` |
| レポートを見せて | report | `report` |
| 件名を短くして / 前に戻して | improve-logic | `report` `strategy validate/commit/rollback` |
| アップデートして | update | `backup` `init` `doctor`（`scripts/update.*`） |

コマンドの一覧と `--json` 出力・終了コードの規約は [docs/cli.md](docs/cli.md) にあります。

## 固定ルール（AI からは変えられない）

`src/salesai/rules.py` が送信の直前に毎回判定し、送らなかった理由を記録します。

| ID | ルール |
| --- | --- |
| R-01 | 承認済みの下書きだけを送る （人が管理画面で承認したもの。自動送信モードがオンなら、自動チェックを通ってスクリプトが承認したものも） |
| R-02 | 停止リスト（アドレス・ドメイン）には送らない |
| R-03 | 適格判定が ok 以外のリードには送らない。メールは本人が自分のサイトや SNS で公表している事業用アドレス（掲載ページを記録し、登録時にスクリプトが掲載と拒否表示の有無を確認したもの）にだけ送る。事業内容が未記録のリードには送らない |
| R-04 | 1日上限を超えない。1アドレス最大50通（新しいアドレスは10通から段階的に）、全体は「有効なアドレス数 × 50通」で最大600通（月1万件の目安は10アドレス以上）。設定で下げられるが上げられない |
| R-05 | 送信時間帯の外では送らない |
| R-06 | 固定フッター（送信者名・住所・連絡先・停止方法・配信停止の受付先アドレス）を必ず付ける。未設定なら送らない |
| R-07 | 同じ相手に2通目を送らない。相手は会社のドメインで判定する（Gmail・Yahoo!メールなどのフリーメール、携帯会社・プロバイダーのアドレスは、アドレス単位で判定する） |
| R-08 | 送信間隔の下限（60秒以上）を守る |
| R-09 | フォームは、対応表がない・CAPTCHA・営業お断り・文字数超過なら送らない（ページを開いた時点でも確認）。フォームの1日上限は最大20件 |

二重送信は、送信直前に `sends` へ `pending` 行を作る（`draft_id` が一意）ことで防ぎます。
途中で止まって `pending` のまま残った送信は自動で再送せず、管理画面のレポートに「要確認」として出ます。

## 開発

```bash
uv sync                                   # 開発用の依存も入る
uv run pytest --cov                       # テスト（網羅率 80% 以上、rules.py と mailer.py は 100%）
uv run ruff format --check . && uv run ruff check .
uv run mypy                               # strict
uv run python scripts/check_policy.py     # AIのAPI・0.0.0.0・パスワードのログ出力・読み込み規約
uv run lint-imports                       # モジュール間の依存の規約
uv run python scripts/check_skills.py     # スキルの形式・実在するコマンドか・ツール固有の語
```

CI（`.github/workflows/ci.yml`）は Ubuntu / macOS / Windows × Python 3.11 / 3.12 で上記に加え、
`uv.lock` の整合、空の状態からの `salesai init` と `salesai doctor`、gitleaks、pip-audit を実行します。
AI 向けの開発ルールは [AGENTS.md](AGENTS.md) にあります。

### ディレクトリ

```
AGENTS.md / CLAUDE.md   AI の共通ルール（CLAUDE.md は AGENTS.md を参照するだけ）
skills/                 スキルの本体（ここだけ編集する。salesai init が各ツールの置き場へ配置）
src/salesai/
  cli.py, cli_extra.py  全操作の入口
  db.py, migrations/    スキーマと番号付きの移行
  rules.py              固定ルール（純粋な判定のみ）
  sender.py             salesai send の本体（固定ルールを通して mailer を呼ぶ唯一の経路）
  mailer.py, inbox.py   SMTP 送信 / IMAP 取り込みと分類
  leads.py, drafts.py   リード・下書き（状態遷移）
  strategy.py           営業ロジックの検査と版管理（写しで持つ。Git 不要）
  report.py, export.py  集計 / 伏せ字済みの診断ファイル
  web/                  管理画面（FastAPI + Jinja2 + htmx。htmx は同梱）
profile/strategy/               targeting.md / messaging.md / templates/
scripts/                install / update（sh・ps1）、check_policy.py、check_skills.py
tests/                  pytest（ダミーの SMTP / IMAP サーバーは tests/support/）
docs/                   開発ドキュメント、コマンド規約、受け入れ試験、テスター向け手順書
```

## 進捗

マイルストーンは開発ドキュメント 4章・8章のとおりです。

| 段階 | 内容 | 状態 |
| --- | --- | --- |
| M0 土台 | リポジトリ、CI、DB、コマンドの骨格、ポリシー検査 | 実装済み。main の保護設定はリポジトリ設定で行う |
| M1 送信の核 | 固定ルール、アカウント、メール送信、上限と間隔 | 実装済み（T-01〜T-06、T-17、T-20 が通る） |
| M2 AIの仕事 | リード・下書き・営業ロジックのコマンド、収集と文面のスキル | コマンドとスキルは実装済み。スキルは両ツールでの受け入れ試験待ち |
| M3 管理画面 | 土台、初回セットアップ、承認待ち、設定、リスト | 実装済み（T-07、T-14 が通る） |
| M4 結果と改善 | 返信取り込み、レポート、ロジック改善 | 実装済み（T-08、T-10、T-12、T-19 が通る）。improve-logic は受け入れ試験待ち |
| M5 テスター提供 | 導入、更新、ログ書き出し、手順書、提供前の確認 | スクリプト・スキル・ログ書き出しは実装済み。実機での確認、法令・規約の確認が残る |
| M6 フォーム営業 | 項目対応表、フォーム送信 | 実装済み（T-09、T-16 が通る。試験用フォーム5種類に実際のブラウザで送るテストあり） |
| 追加機能 | 収集項目・適合スコア・Instagram 類似発掘・シート連携・商談管理・定期実行・上限連動・プロファイル・文面の型と署名・メール接続の案内・自分宛てのテスト送信・リンクの計測・自動更新 | 実装済み |
| M7 Git なし化と更新 | 営業ロジックの版管理を Git なしに、作業フォルダで完結、公開リリースからの取得と更新 | 計画（2026-11-29） |
| M8 アプリの土台 | Tauri のアプリ、初回の準備、利用条件、アンインストール | 計画 |
| M9 AI 接続 | AI ツールとの接続、作業のボタン、AI アイコン | 計画 |
| M10 定期実行 | アプリのスケジューラ（夜の作業・朝の送信） | 計画 |
| M11 営業の設定 | 営業の設定の画面、書き出し・読み込み | 計画 |
| M12 配布 | 手順書と配布のページ、提供前の確認 | 計画 |

受け入れ試験（人が Claude Code と Codex で実行する）のチェックリストは [docs/acceptance.md](docs/acceptance.md) にあります。

## リリースの作り方

1. `pyproject.toml`・`src/salesai/__init__.py`・`app/src-tauri/tauri.conf.json`・`app/src-tauri/Cargo.toml` の版（例 `0.2.0`）を上げて、プルリクエストで main にマージする。
2. main のその版に、タグを付けて送る：`git tag v0.2.0 && git push origin v0.2.0`
3. GitHub Actions（`release.yml`）が検査を通してから、営業AI 本体の配布物と、アプリ（macOS・Windows）と、アプリの更新用の配布物（`latest.json`）を公開リリースに置く。配布物に利用者ごとの内容や秘密情報らしいファイルが入っていたら、作らずに止まる。
4. アプリの更新用の配布物には、更新の鍵（リポジトリのシークレット `TAURI_SIGNING_PRIVATE_KEY`）が要る。鍵の扱いは開発ドキュメント 3.11。

## プロファイル（利用者ごとの内容）と公開

| 場所 | 中身 | リポジトリ |
| --- | --- | --- |
| `profile.example/` | 汎用の見本（区分・採点・参考アカウント・文面の方針） | 含める（公開してよい） |
| `profile/` | 実際に使うプロファイル。初回に見本から作られ、営業ロジックの版ごとの写し（`profile/versions/`）もここに置く | 含めない |
| `profiles/<名前>/` | 利用者ごとのプロファイル（非公開のリポジトリでだけ使う）。1つだけあれば、初回にそれが `profile/` になる | 公開用には含めない |

- **2026-11-29 以降、非公開の配布用リポジトリは使いません。** 利用者ごとの内容は、アプリの「営業の設定」で入れます（M11）。`profiles/` と `scripts/export_public.py` は、移行が済むまで残します。
- 別の場所のプロファイルを使うときは、環境変数 `SALESAI_PROFILE` でフォルダを指定します。
- 公開用のリポジトリに入れる内容は `python scripts/export_public.py <空のフォルダ>` で書き出します。
  `profiles/` を除き、`profiles/*/private-terms.txt` の語（顧客名など）がどこにも残っていないことを確かめます（CI でも検査）。

## デモ

```bash
uv run salesai --db data/demo.db demo seed   # 架空の事業者でデモ用のデータを作る（試験モード・送信しない）
uv run salesai --db data/demo.db ui          # 管理画面で見る
```

クライアントへのデモの手順は [docs/demo.md](docs/demo.md) にあります。本番の DB（data/salesai.db）には影響しません。

## 決定事項と未決事項（開発ドキュメント 9章）

- 決定（2026-11-29）：core（このリポジトリ）だけで開発し、デスクトップアプリを公開リリースで配る。対応は macOS と Windows、Claude Code と Codex の両方。最初は署名なし。
- 法令の扱いは [docs/compliance.md](docs/compliance.md)、上限の値は `rules.py` のとおり。
- 残っていること（作業フォルダの場所、AI ツールの呼び出し方、夜と朝の時刻、サブスクの規約の確認など）は、開発ドキュメント 9章を見てください。

## 作らないもの

SNS 自動化、開封の計測（クリックは、リンクの目印でクライアントのアクセス解析で見る）、返信への自動応答、CAPTCHA の突破、外部の送信サービス連携、利用者を限る仕組み（ライセンス）、プラグイン化。
