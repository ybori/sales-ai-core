---
name: insta-similar
description: プロファイルに登録した参考 Instagram アカウントの事業内容を分析し、同じような事業を展開する経営者・事業者を公開Web情報から探して、類似度と理由を付けて登録する。「参考アカウントに似た人を探して」「Instagram の類似アカウントを20件集めて」と言われたときに使う。
---

# Instagram 類似アカウント発掘

フォロワー数や投稿ジャンルではなく、**事業内容・販売商品・経営者としての活動・提供サービスの共通性**で似ているかを判断する。

## 手順

1. 参考アカウントと方針を読む: `profile/strategy/references.md` と `profile/strategy/targeting.md`
   - 「## 参考アカウント」が「（まだ決めていない）」のままなら、この手順は使わない。テスターに
     「管理画面の『AI と決める』の『探し方』で、参考アカウントを AI と決められます」と伝え、list-collect の手順で探す。
   - 「## 共通する特徴」がまだ「初期調査で記入する」のままなら、先に手順2を行う。
   - targeting.md の「## Instagram」が必須なら、Instagram がある相手だけを登録できる（`instagram_url` が必要）。
2. 参考アカウントを分析する（公開情報の範囲で）。
   - 確認する項目: アカウント名、活動名・事業者名、公式サイト、主な活動地域、トレーナー活動、ジム・スタジオ経営、開業コンサル、養成講座、オンラインスクール、その他の有料サービス、発信テーマ、投稿頻度、確認できるフォロワー数、商品・サービスへの導線
   - 検索エンジンに出る公開ページ、本人や事業の公式サイト、講座の紹介ページを使う。
   - 取得できない項目は「未確認」と書く。推測で補わない。
   - 分かった共通点を `profile/strategy/references.md` の「## 共通する特徴」に書き、`uv run salesai strategy validate --json` → `uv run salesai strategy commit --note "参考アカウントの分析" --json` で確定する。
3. 共通点をもとに候補を探す。情報源は次の組み合わせだけを使う:
   - 検索エンジンに公開されている Instagram 関連のページ
   - スクール・ジム・サロンの公式サイト、講師や認定トレーナーの紹介ページ
   - 協会・団体の公開講師一覧、事業者の公開プロフィール
   - 候補の公式サイトが分かったら、先に `uv run salesai lead seen --domains <URL> --json` で調べたことがあるかを確かめ、
     `new` のものだけを調べる。公式サイトは `uv run salesai lead precheck <URL> --json` で下調べし、
     サイトからリンクされた Instagram（`sns.instagram`）・連絡先・営業お断りの表記を確かめる（list-collect の手順 5）。
   - 試した検索語は `uv run salesai lead searches add --query "<検索語>" --kind instagram --found <新しい候補の数> --json` で記録する。
4. 候補ごとに、類似度（`similarity_score`、0〜100）と理由（`similarity_reason`）を付ける。評価する項目:
   - 事業内容が参考事例と似ているか
   - 経営者・事業責任者本人か
   - 養成講座・開業支援などの商品があるか
   - 経営者自身が発信しているか
   - `profile/strategy/targeting.md` のターゲット条件に合うか
   - あわせて `profile/strategy/scoring.md` で `fit_score` と `fit_reason` も付ける。
5. 登録する。公式サイトがあれば `url` に公式サイト、なければ Instagram のプロフィール URL を入れる:

   ```
   uv run salesai lead add --json --data '{"company": "…", "url": "https://www.instagram.com/…/", "source_url": "…", "source": "instagram", "source_kind": "instagram", "source_list": "<見つけた検索語>", "instagram_url": "https://www.instagram.com/…/", "category": "A", "business": "…", "similarity_score": 78, "similarity_reason": "ジム経営＋トレーナー養成講座。参考アカウントと同じく開業支援を販売", "fit_score": 65, "fit_reason": "…", "evidence_urls": ["…"]}'
   ```

   - 同じ事業者が営業リストにすでにあれば、自動で1件にまとめられる。
   - メールアドレスは、本人のサイトに文字で載っているものだけを使い、そのページを `email_source_url` に入れる。Instagram のプロフィールはログインが必要で掲載を確認できないため、プロフィールのリンク先（公式サイトなど）で探す。
   - `business`（事業内容）は必ず書く。空のリードには送信できない。
   - 連絡先（公開メール・問い合わせフォーム）が見つからなければ、`uv run salesai lead reject --json --data '{"url": "…", "reason": "連絡先なし"}'` で外す（次から調べ直さない）。
6. 初期検証では20〜30件を目安にする。結果を類似度の高い順に伝え、シートに書き出してクライアントに「営業したい／条件次第で営業したい／営業対象外」を付けてもらうよう提案する（sheet-sync）。

## してはいけないこと

- Instagram にログインして読み込んだり、画面を自動で大量に読み込んだりしない。アクセス制限や CAPTCHA を回避しない。
- 非公開アカウントや個人的な投稿の内容を記録しない。事業に関する公開情報だけを記録する。
- 似ているかどうかを推測で決めない。根拠にした URL を必ず `evidence_urls` に入れる。
