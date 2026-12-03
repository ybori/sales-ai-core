---
name: list-collect
description: ターゲット条件（スクール経営者・コンテンツ販売者・複数店舗のジム／サロン経営者など）に合う営業先を公開Web情報から調べ、連絡先・営業お断り表記・事業規模を確認し、営業適合スコアを付けてリードとして登録する。「〇〇を20件集めて」「リストを作って」と言われたときに使う。
---

# リスト収集

目標は件数ではなく、クライアントが「営業したい」と判断する相手を正確に見つけること。
そのうえで、**調べる手間を減らす**。サイトを開く前に外せる相手は外し、同じ会社を2度調べず、
機械で分かることはスクリプトに任せ、AI は事業内容と相性の判断に時間を使う。

## 手順

1. 方針を読む。
   - 狙う相手: `profile/strategy/targeting.md`
     - 「## 区分」（上から A、B、C…）、「## 地域」、「## 除外条件」
     - 「## Instagram」（必須・優先・問わない）、「## 探す場所」、「## シグナル」、「## 足切り」（ないこともある）
   - 採点の基準: `profile/strategy/scoring.md`（配点と判定の基準）
   - テスターの指示（区分・件数・地域）があれば、それを優先する。除外条件は必ず守る。
2. 今日の目標を確かめる: `uv run salesai lead today --json`
   - 件数の指定がないときは、送れる枠に対して足りない件数（`need`）と、今日調べられる残り（`remaining_candidates`）を見て、
     `done` が true になるまで探す。`need.email` が残っていれば、公開メールアドレスのある事業者を優先する。
   - `regions` に都道府県が並んでいれば、その地域の事業者だけを探す。
3. 前の成果から、探し方を選ぶ。
   - `uv run salesai report --by source --json`：探し方（一覧ページ・検索語）ごとの、送信対象と「営業したい」の数。
     営業したいが多い探し方を先に使い、送信対象が出なかった探し方は後回しにする。
   - `uv run salesai lead searches list --json`：前に試した検索語と一覧ページ。新しい候補が 0 件だったものは、同じ形で繰り返さない。
   - `uv run salesai lead candidates list --json`：前に見つけて、まだ確かめていない候補。**あれば先にこれを確かめる**（手順 5 へ）。
4. 候補をまとめて見つける（サイトはまだ開かない）。
   - 「## 探す場所」を上から使う。業界の名簿・協会の会員一覧・ポータルサイトの掲載一覧のように、
     **1ページに多くの事業者が載っている場所**から先に探す。検索エンジンは、その次に「地域 + 業種」の言葉で使う。
   - 検索結果や一覧の、見出し・説明・URL だけで「## 足切り」と「## 除外条件」に当たる相手を外す（大手チェーン、求人サイト、まとめサイトなど）。
   - 残った候補の公式サイトの URL を集め、調べたことがあるかを確かめる:

     ```
     uv run salesai lead seen --domains https://a.example.jp/ https://b.example.jp/ --json
     ```

     `new` に出たものだけを残す（登録済み・外した・候補にあるものは調べない）。
   - 残りを候補の置き場に入れる。`source_list` には、見つけた一覧ページの URL か検索語を入れる。
     `url` は一覧に書かれたとおりに入れる（`http://` を `https://` に変えない、`www.` を外さない。古いサイトは変えると開けない）:

     ```
     uv run salesai lead candidates add --json --data '[{"url": "https://a.example.jp/", "company": "…", "source_kind": "list", "source_list": "https://…/members/"}]'
     ```

   - 試した探し方を記録する（新しく見つかった候補の数）:
     `uv run salesai lead searches add --query "<検索語か一覧ページの URL>" --kind list --found 8 --json`（検索語なら `--kind search`）
5. 候補を下調べする。**先に、登録する数の3倍ほどの候補をまとめて下調べし、「## 優先条件」に合いそうな順に手順6へ進む**（見つけた順に登録して枠を埋めない）。
   `need.email` が残っている間は、`emails` がある相手を先にする。合いそうにない相手は登録せず、候補に残して後回しにする。1件ずつ、スクリプトで下調べする:

   ```
   uv run salesai lead precheck https://a.example.jp/ --json
   ```

   トップページと、会社概要・問い合わせ・特定商取引法の表記・プライバシーポリシー・施工事例や実績・お知らせのページを、間をあけて7ページまで読み、
   メールアドレスと載っていたページ（`emails`）、営業お断りの表記（`refusals`）、所在地の都道府県（`prefectures`）、
   問い合わせフォームと CAPTCHA（`forms`）、サイトからリンクされた SNS のアカウント（`sns`。Instagram は `sns.instagram`）を返す。
   - `emails` の `same_site` が false のアドレスは、サイトと別のドメイン（運営会社の担当者宛て・取材の窓口など）。
     その事業者の営業の窓口として載っているかをページで確かめ、そうでなければ使わない。
   - `forms_without_message` は、名前とメールだけで本文を書く欄がないフォーム（資料請求など）。営業文は送れないので、`form_url` にしない。
   - 転送されてトップに戻ったページと「ページが見つかりません」の画面は読んだページに数えず、`errors` に理由が出る。
   `latest_update` は、読んだページの中でいちばん新しい日付とそのページ（`pages` の `latest_date` はページごと）。「更新が止まっている」などの条件を確かめるときの根拠にする。
   ニュースの日付と施工事例の日付は違うことがあるので、条件に合うページの日付を使う。`latest_update` が空なら「未確認」で、止まっているとはみなさない。
   次のときは、サイトを読まずに外す（理由は短く。会社名と理由だけが残る）:

   ```
   uv run salesai lead reject --json --data '{"url": "https://a.example.jp/", "reason": "連絡先なし", "company": "…", "source_list": "…"}'
   ```

   - `refusals` があり、文言が本当に営業を断るもの → 理由「営業お断り」
   - `js_only` が true（JavaScript で表示するサイトで、文字を読めなかった）→ 理由「確かめられない（JavaScript）」。「連絡先なし」にはしない
   - `emails` も `forms` もない → 理由「連絡先なし」
   - `emails` がなく、`forms` がすべて `captcha` → 理由「CAPTCHA」（送れないので、登録しない）
   - `prefectures` が対象の地域の外 → 理由「地域外」
   - 「## Instagram」が必須で、`sns.instagram` がない → 理由「Instagram なし」
   - 法人番号のデータがあれば（`uv run salesai houjin status --json`）、`uv run salesai houjin find --name "<会社名>" --pref <都道府県> --json` で確かめる。
     閉鎖している（`closed` が true）→ 理由「閉鎖」。見つかれば、登記上の所在地で地域を確かめ、法人番号をメモに書く。
     法人でない事業者（個人事業など）は見つからなくてよい。
6. 残った候補だけ、公式サイトを読む。**読むのは precheck が見つけたページを中心に3ページまで**。確認すること:
   - 企業名・屋号、経営者名、事業内容、公式サイト、Instagram、その他の SNS（`sns` のリンクを使う）
   - 所在地の都道府県。`region` に「東京都」「神奈川県横浜市」のように入れる。
     対象の都道府県が決まっているときは、確かめられない・対象外の事業者は登録できない（`lead add` が断る）
   - SNS の活動状況、年商、従業員数、店舗数（公開されている場合だけ）
   - 「## シグナル」に当たること（最近の開業・求人など）。見つけたら出典 URL と一緒にメモに書く
   - 情報を確かめたページの URL（`evidence_urls` にすべて入れる）
   3ページ読んでも事業内容や連絡先を確かめられなければ、それ以上は探さず `lead reject` で外す（理由「確かめられない」）。
7. `profile/strategy/scoring.md` の配点で `fit_score`（0〜100）を付け、`fit_reason` に項目ごとの点数と根拠を書く。
   「## 優先条件」（`profile/strategy/targeting.md`）に当てはまるかは、条件ごとに確かめて点にする。条件と逆の相手は低くする。
   条件ごとの記録を `priority_checks` に入れる（必須）。`condition` は書かれたとおりの言葉、`met` は当てはまる true・逆 false・未確認 null。
   true と false には、確かめた事実 `evidence`（例「施工事例の最新は2024年5月」）と、そのページ `url` を書く。
   会社の設立日や規約の制定日、画像のファイル名やバナーの日付は、更新の日ではない。日付がない・確かめられないものは true にせず null にする。
   当てはまる証拠が1つもない相手は、スクリプトが69点までにする（70点以上の「優先」にならない）。
   確認できない項目は 0 点で「未確認」と書く。「## Instagram」が優先なら、Instagram がある相手を SNS の項目で高くする。
8. 登録する（1件ずつ、または数件をまとめて配列で）:

   ```
   uv run salesai lead add --json --data '<JSON>'
   ```

   ```json
   {
     "company": "株式会社サンプルトレーナーズ",
     "url": "https://www.sample-trainers.example.jp/",
     "source_url": "https://www.sample-trainers.example.jp/company/",
     "source_kind": "list",
     "source_list": "https://www.example-association.jp/members/",
     "category": "A",
     "region": "東京都渋谷区",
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
     "fit_reason": "業種・事業内容: 30（養成スクール）\n事業規模: 8（従業員12名、年商は未確認）\nSNS: 12（経営者が発信）\n相性: 10\nシグナル: 7（2026年に2校目を開校）\n参考アカウントとの類似: 5",
     "evidence_urls": ["https://www.sample-trainers.example.jp/company/"],
     "verified": true,
     "priority_checks": [
       {"condition": "経営者自身が SNS を発信している", "met": true, "evidence": "代表の Instagram が週3回投稿", "url": "https://www.sample-trainers.example.jp/"},
       {"condition": "事業が安定して続いている", "met": null}
     ],
     "exclusion_checks": [
       {"condition": "大手チェーン・上場企業・その子会社", "met": false},
       {"condition": "求人サイト・まとめサイト・口コミサイトそのもの", "met": false},
       {"condition": "個人のブログ・SNS だけで、事業のサイトがない", "met": false}
     ],
     "memo": "2026年に2校目を開校（https://www.sample-trainers.example.jp/news/）"
   }
   ```

   - 必須は `company`、`url`、`source_url`。公式サイトがなく Instagram だけの事業者は、`url` に Instagram のプロフィール URL を入れる。
   - `source_kind`（`search`：検索 / `list`：一覧ページ / `instagram`）と `source_list`（検索語か一覧ページの URL）を入れる。探し方の成果を測るのに使う。
   - 分からない項目は書かないか `null` にする。推測で埋めない（年商の推定値なども書かない）。
   - 「営業お断り」の表記を見つけたのに登録するときは、その文言をそのまま `no_solicit_text` に入れる（送信対象外になる）。
   - メールアドレスを推測で作らない。**本人が自分のサイトや自分の SNS で公表しているもの**だけを使い、載っていたページを `email_source_url` に入れる。名簿サイト・まとめサイト・他人のページに載っているアドレスは使わない（登録できない）。
   - 登録のとき、スクリプトが `email_source_url` のページを読み込み、アドレスが文字で載っているか・拒否の表示がないかを確かめる。載っていなければ登録できない（`error.hint` に従って直すか、`email` を外す）。拒否の表示があれば「営業お断り」として登録される。
   - ログインが必要なページ（Instagram など）や、アドレスが画像のページは確認できない。本人の公式サイトに文字で載っているアドレスを使う。
   - `memo` には、**その会社だけの事実**（施工事例の名前・最近の取り組みなど）を1つ以上、ページの URL と一緒に書く。文面はこの事実から作る。事実と URL がない相手には文面を作れない。
     会社の資本金・従業員数・名簿にある業務の種類だけでは足りない。
   - 登録のとき、スクリプトが `memo` の事実と `priority_checks` の証拠を、書いた URL のページで照合する。
     メモの事実が1つもページに見つからなければ登録できない（`memo_not_on_page`）。**ページに載っている言葉で書く**（言い換えすぎない。日付はページの年と月のとおり）。
     証拠がページに見つからない優先条件は、スクリプトが未確認（`met` を null）に戻す。結果の `notes` に何を直したかが出る。
   - `exclusion_checks`（必須）：「## 足切り」「## 除外条件」の条件を1つずつ、書かれたとおりの言葉で入れる（営業お断り・連絡先なし・停止リスト・出典の条件はスクリプトが確かめるので入れない）。
     入れる条件が分からなければ、`exclusion_checks` を空にして登録すると、足りない条件が `error.hint` に出る。
     当てはまる（true）ときは `evidence` と `url` を書く。当てはまる相手は登録されず、「外した」と記録される。
     「大手」は、全国に拠点がある・従業員が数百人いる・上場企業のグループなどを目安にする。
   - 公式サイトのある相手は、先に `lead precheck` で下調べしていないと登録できない（`not_prechecked`）。
   - 採点の理由（点を付けた項目の根拠）や事業内容が、ほかの2社以上と同じ文だと登録できない（`copied_text`）。
     ページの題名や「戸建住宅」のようなページの種類の名前を写しただけのメモも登録できない（`memo_is_title`）。
     1社ずつページを読み、その会社で確かめたことを、その会社の言葉で書く。コマンドをまとめて回して機械的に登録しない。
   - アプリから頼まれたときは、1回の依頼で登録する件数が決まっている（依頼文に書いてある）。続きはアプリがもう一度頼む。
   - 結果の `counted` が false の相手（40点未満など）は、送れる数に数えない。件数は自分で数えず、`lead today` の `need` で確かめる。
   - `business`（事業内容）は必ず書く。空のリードには送信できない（事業者であることの確認）。
   - 入力が不正なときは何も保存されず、`error.hint` に直し方が返る。直して再実行する。
     地域外・Instagram なし（必須のとき）で断られた相手は、自動で「外した」と記録される。
9. 後から分かったことは `uv run salesai lead update --json --data '{"id": 3, ...}'` で書き足す（会社名と URL は変えられない）。
10. 登録したリードが「営業お断り」（no_solicit）になったのに、サイトに拒否の表示がなかったときは、
    `uv run salesai lead recheck <id> --json` で判定をやり直す。戻すかどうかはスクリプトが決める。AI は eligibility を書き換えない。
11. 結果を伝える: 登録した件数、区分ごとの件数、スコアの高い順の上位、外した件数と理由、成果の多かった探し方。
    最後に「シートに書き出して確認してもらう」ことを提案する（sheet-sync）。

## 並べて調べるとき

- 同時に複数の候補を調べられるなら、手順 5〜7（下調べと読むこと）は並べて行ってよい。
- 登録と記録のコマンド（`lead add`・`lead reject`・`lead candidates add`・`lead searches add`）は、1つずつ順に実行する。

## 法人番号のデータ

- 国税庁が公開している法人番号のデータ（都道府県ごと）を取り込んであれば、会社の実在・登記上の所在地・閉鎖を、Web 検索より先に確かめられる。
- まだなければ、テスターに「`salesai houjin fetch --pref 東京都` で取り込むと、確かめるのが速くなります（東京都で数分）」と提案する。
  取り込むかどうかはテスターが決める。AI が勝手に取り込まない。

## してはいけないこと

- ログインが必要なページ、会員向けページから集めない。CAPTCHA やアクセス制限を回避しない。
- Instagram の画面を自動で大量に読み込まない。Instagram があるかは、相手のサイトからのリンク（`sns.instagram`）で確かめる（類似アカウントの探し方は insta-similar を使う）。
- 外した会社の記録に、個人の名前・メールアドレスを書かない（会社名と理由だけ）。
- `data/` の DB を直接読み書きしない。必ず `salesai` コマンドを通す。
