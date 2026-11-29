---
name: list-collect
description: ターゲット条件（スクール経営者・コンテンツ販売者・複数店舗のジム／サロン経営者など）に合う営業先を公開Web情報から調べ、連絡先・営業お断り表記・事業規模を確認し、営業適合スコアを付けてリードとして登録する。「〇〇を20件集めて」「リストを作って」と言われたときに使う。
---

# リスト収集

目標は件数ではなく、クライアントが「営業したい」と判断する相手を正確に見つけること。

## 手順

1. 方針を読む。
   - 狙う相手: `profile/strategy/targeting.md`（区分 A=school、B=content、C=multi_store、その他=other）
   - 採点の基準: `profile/strategy/scoring.md`（配点と判定の基準）
   - テスターの指示（区分・件数・地域）があれば、それを優先する。除外条件は必ず守る。
2. 登録済みの事業者を確かめる: `uv run salesai lead list --json --limit 1000`
   - 件数の指定がないときは、`uv run salesai lead today --json` で、送れる枠に対して足りない件数（`need`）と、
     今日調べられる残り（`remaining_candidates`）を見て、`done` が true になるまで探す。
     `need.email` が残っていれば、公開メールアドレスのある事業者を優先する。
   - `lead today` の `regions` に都道府県が並んでいれば、その地域の事業者だけを探す。
3. 検索エンジン、公式サイト、講師・認定トレーナーの紹介ページ、協会や団体の公開講師一覧などから候補を探し、1件ずつ公式サイトを読む。確認すること:
   - 企業名・屋号、経営者名、事業内容、公式サイト、Instagram、その他の SNS
   - 所在地の都道府県（会社概要・特定商取引法の表記・店舗一覧などで確かめる）。`region` に「東京都」「神奈川県横浜市」のように入れる。
     対象の都道府県が決まっているときは、確かめられない・対象外の事業者は登録できない（`lead add` が断る）
   - SNS の活動状況、年商、従業員数、店舗数（公開されている場合だけ）
   - 公開されている営業用メールアドレスと、**それが載っているページの URL**、問い合わせフォームの URL、CAPTCHA の有無
   - 「営業お断り」「セールスお断り」「営業目的のご連絡はご遠慮ください」などの表記
   - 情報を確かめたページの URL（`evidence_urls` にすべて入れる）
4. `profile/strategy/scoring.md` の配点で `fit_score`（0〜100）を付け、`fit_reason` に項目ごとの点数と根拠を書く。確認できない項目は 0 点で「未確認」と書く。
5. 登録する（1件ずつ、または数件をまとめて配列で）:

   ```
   uv run salesai lead add --json --data '<JSON>'
   ```

   ```json
   {
     "company": "株式会社サンプルトレーナーズ",
     "url": "https://www.sample-trainers.example.jp/",
     "source_url": "https://www.sample-trainers.example.jp/company/",
     "category": "A",
     "owner_name": "山田 太郎",
     "business": "パーソナルトレーナー養成スクール、開業支援",
     "instagram_url": "https://www.instagram.com/sample_trainers/",
     "other_sns": "https://www.youtube.com/@sample",
     "sns_activity": "Instagram 週3回投稿（2026年11月確認）",
     "revenue": null,
     "employees": "12名（会社概要）",
     "stores": "2校",
     "email": "info@sample-trainers.example.jp",
     "email_source_url": "https://www.sample-trainers.example.jp/contact/",
     "form_url": "https://www.sample-trainers.example.jp/contact/",
     "captcha": false,
     "no_solicit_text": "",
     "fit_score": 72,
     "fit_reason": "業種・事業内容: 30（養成スクール）\n事業規模: 10（従業員12名、年商は未確認）\nSNS: 15（経営者が発信）\n相性: 10\n参考アカウントとの類似: 7",
     "evidence_urls": ["https://www.sample-trainers.example.jp/company/"],
     "verified": true,
     "memo": "2026年に2校目を開校"
   }
   ```

   - 必須は `company`、`url`、`source_url`。公式サイトがなく Instagram だけの事業者は、`url` に Instagram のプロフィール URL を入れる。
   - 分からない項目は書かないか `null` にする。推測で埋めない（年商の推定値なども書かない）。
   - 「営業お断り」の表記を見つけたら、その文言をそのまま `no_solicit_text` に入れる。登録はするが送信対象外になる。
   - メールアドレスを推測で作らない。**本人が自分のサイトや自分の SNS で公表しているもの**だけを使い、載っていたページを `email_source_url` に入れる。名簿サイト・まとめサイト・他人のページに載っているアドレスは使わない（登録できない）。
   - アドレスの近くや、問い合わせページ・サイトポリシーなどに「広告・宣伝メールお断り」「営業目的の送信を禁じます」のような表示がないかを確かめる。あれば `no_solicit_text` に入れる。
   - 登録のとき、スクリプトが `email_source_url` のページを読み込み、アドレスが文字で載っているか・拒否の表示がないかを確かめる。載っていなければ登録できない（`error.hint` に従って直すか、`email` を外す）。拒否の表示があれば「営業お断り」として登録される。
   - ログインが必要なページ（Instagram など）や、アドレスが画像のページは確認できない。本人の公式サイトに文字で載っているアドレスを使う。
   - `business`（事業内容）は必ず書く。空のリードには送信できない（事業者であることの確認）。
   - 入力が不正なときは何も保存されず、`error.hint` に直し方が返る。直して再実行する。
6. 後から分かったことは `uv run salesai lead update --json --data '{"id": 3, ...}'` で書き足す（会社名と URL は変えられない）。
7. 登録したリードが「営業お断り」（no_solicit）になったのに、サイトに拒否の表示がなかったとき（メモに「お断りの表記はない」と書いたものなど）は、
   `uv run salesai lead recheck <id> --json` で判定をやり直す。戻すかどうかはスクリプトが決める。AI は eligibility を書き換えない。
   メモには、表示が「ない」ことを書かなくてよい（あったときだけ `no_solicit_text` に書く）。
8. 結果を伝える: 登録した件数、区分ごとの件数、スコアの高い順の上位、送信対象外の件数と理由。最後に「シートに書き出して確認してもらう」ことを提案する（sheet-sync）。

## してはいけないこと

- ログインが必要なページ、会員向けページから集めない。CAPTCHA やアクセス制限を回避しない。
- Instagram の画面を自動で大量に読み込まない（類似アカウントの探し方は insta-similar を使う）。
- `data/` の DB を直接読み書きしない。必ず `salesai` コマンドを通す。
