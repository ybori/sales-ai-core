# salesai コマンドの規約

AI と人の操作はすべて `salesai` コマンドを通ります（開発ドキュメント 3.4）。
導入後は `uv run salesai …` で呼び出します。

## 共通オプション

| オプション | 意味 |
| --- | --- |
| `--json` | 機械が読める JSON を標準出力に1つだけ書く |
| `--home <dir>` | 作業ディレクトリ（既定はカレント。環境変数 `SALESAI_HOME` でも指定できる） |
| 環境変数 `SALESAI_PROFILE` | プロファイル（営業ロジック・区分・参考アカウント）の場所。既定は `profile/` |
| `--db <path>` | DB の場所（既定は `data/salesai.db`。環境変数 `SALESAI_DB`）。デモは `data/demo.db` |

どちらもサブコマンドの前後どちらに書いても構いません。

## JSON の形

成功:

```json
{"ok": true, "command": "lead add", "data": { ... }}
```

失敗:

```json
{"ok": false, "command": "lead add",
 "error": {"code": "invalid_lead", "message": "…", "hint": "直し方", "details": [ ... ]}}
```

- `code` は機械向けの識別子、`message` と `hint` は人向けの文です。AI は `hint` をそのままテスターに伝えます。
- 入力が不正なときは何も保存しません（配列で渡した場合、1件でも不正なら全件を保存しません）。

## 終了コード

| コード | 意味 | 例 |
| --- | --- | --- |
| 0 | 成功 | |
| 1 | 一般の失敗 | 未初期化、doctor の不合格 |
| 2 | 入力が不正 | JSON が読めない、必須項目がない、文字数超過、上限を超える設定 |
| 3 | 対象がない | 存在しないリード・下書き・バージョン |
| 4 | 状態やルールで不可 | 下書きが既にある、状態遷移できない、profile/strategy/ 以外に変更がある |

## コマンド一覧

| コマンド | 役割 |
| --- | --- |
| `salesai init` | DB 作成・移行、営業ロジックの初期バージョン記録、スキルの配置（何度実行しても安全） |
| `salesai doctor [--network]` | 環境の自己診断。`--network` で SMTP / IMAP への接続も確かめる |
| `salesai lead add --data '<JSON>'` / `--input <file\|->` | リードを検証して保存（ドメインで重複排除、適格判定つき） |
| `salesai lead list [--eligibility ok] [--without-draft] [--category A] [--source instagram] [--client-eval want\|conditional\|no\|none] [--min-score N] [--unscored] [--sort score\|similarity\|id]` | 条件でリードを取り出す |
| `salesai lead today` | 送信の設定から1日に送れる枠（メール・フォーム）を出し、まだ送っていない送信対象（在庫）と比べて、足りない件数（`need`）を返す。今日登録した件数と、営業ロジックの「毎日の収集」の調べる上限も返す。`done` が true なら探すのをやめてよい。在庫は、下書きを作る候補と同じ条件（評価が「営業対象外」でなく、スコア `min_score`＝40点以上か未採点）で数える。`to_draft` は今日作る下書きの数（送れる枠 − まだ送っていない下書き）、`regions` は対象の都道府県（空なら制限なし） |
| `salesai lead update --data '{"id": N, …}'` | 調査結果（スコア・SNS・年商など）を書き足す。会社名と URL は変えられない |
| `salesai account test-send --id N` | 送信アドレス自身に、営業のメールと同じ形のテストメールを1通送る（営業先には送らない。1日3通まで。送信の記録には数えない） |
| `salesai lead add`（優先条件） | 営業ロジックの「## 優先条件（WANT）」に条件があれば、`priority_checks`（`[{"condition", "met", "evidence", "url"}]`。`met` は true / false / null＝未確認）に全部の条件を書く。当てはまる証拠（事実と URL）が1つもなければ、点数は69点までになる |
| `salesai lead add`（照合と除外） | `memo` の事実と `priority_checks` の証拠を、書かれた URL のページで照合する（日付は年と月、和暦も読む。設立日などは更新の日として数えない）。メモの事実が1つも見つからなければ保存しない。証拠が見つからない優先条件は未確認に戻し、`notes` で知らせる。「## 足切り」「## 除外条件」のうちスクリプトが確かめない条件は、`exclusion_checks` に1つずつ記録する（必須）。当てはまる相手は保存せず、外した記録に残す。結果の `counted` は、送れる数に数えるか（40点未満は数えない）。公式サイトのある相手は、7日以内に `lead precheck` で下調べしていないと保存しない（`not_prechecked`）。採点の理由・事業内容がほかの2社以上と同じ文（`copied_text`）、ページの題名を写しただけのメモ（`memo_is_title`）も保存しない |
| `salesai lead add`（地域） | 営業ロジックの「## 地域」に「- 対象の都道府県: 東京都、神奈川県」と書くと、`region`（所在地の都道府県）がないリード・対象外の地域のリードは登録しない |
| `salesai sheet export --xlsx` | シートの7つのタブを、1つの .xlsx（`data/exports/sheets/営業AI_シート.xlsx`）にも書き出す。スプレッドシートの「インポート → スプレッドシートを置換」で全タブを入れ替えられる。管理画面の「リスト」「レポート」のボタンと同じ |
| （予定）`salesai profile export` / `import`・`salesai uninstall` | 営業の設定の書き出し・読み込み（M11）と、アンインストール（M8）。開発ドキュメント 3.4 を参照 |
| `salesai browser install` | フォーム用のブラウザ（Chromium の headless shell、約200MB）を作業フォルダの `.tools/browsers` に入れる。導入・更新のスクリプトが呼ぶ |
| `salesai lead recheck [id …]` | 「営業お断り」の判定を、いまの検出ルールでやり直す（メモの「お断りの表記はなかった」を誤って拾ったものを戻す）。拒否の表示が少しでも見つかれば対象外のまま |
| `salesai lead seen --domains <URL…>` | 調べる前に、ドメインごとに登録済み（lead）・外した（rejected）・候補にある（candidate）・新しい（new）を返す。`new` だけを調べる |
| `salesai lead reject --data '{"url","reason"}'` | 調べて外した会社を、ドメイン・会社名・理由だけで記録する（次から `seen` で外した扱い）。`lead add` が地域外・Instagram なし（必須のとき）で断った相手は自動で記録する。あとで登録すれば記録は消える |
| `salesai lead precheck <URL>` | 営業先サイトのトップと、会社概要・問い合わせ・特定商取引法の表記・プライバシーポリシー・施工事例など・お知らせを間をあけて7ページまで読み（robots.txt に従う）、メールと掲載ページ・営業お断りの表記・所在地の都道府県・フォームと CAPTCHA・サイトからリンクされた SNS のアカウント・本文にあるいちばん新しい日付（`latest_update`）を返す。Instagram などの SNS は読まない（リンクだけ）。連絡先と会社の情報のページを先に読み、同じページ（末尾の / の違い）は1度だけ、HTML のコメントの中は読まない。トップに転送されたページと「見つかりません」の画面は数えない。メールにはサイトと同じドメインか（`same_site`）、本文の欄のないフォーム（`forms_without_message`）、JavaScript で表示するため読めなかったか（`js_only`）も返す |
| `salesai lead candidates add` / `list` | 一覧ページなどから取った候補を置いておき、古い順に確かめる。登録済み・外した・置いてあるものは飛ばす |
| `salesai lead searches add --query --kind --found` / `list` | 試した検索語・一覧ページと新しい候補の数を記録し、そこから登録した数・送信対象・営業したいの数と合わせて返す |
| `salesai report --by source` | 探し方（`source_list`）ごとの登録数・送信対象・営業したい率 |
| `salesai houjin fetch --pref <都道府県…>` | 国税庁 法人番号公表サイトの全件データ（CSV・Unicode）を都道府県ごとに取得し、`data/houjin.db` に取り込む（前のデータは入れ替え）。利用者が実行したときだけ通信する |
| `salesai houjin find --name [--pref]` / `status` | 取り込んだ法人番号データを会社名で引く（名前が同じもの → 含むもの。法人の種類の言葉と全角・半角の違いは無視）。登記上の所在地と閉鎖の有無を返す |
| `salesai lead feedback --data '[{"id": N, "evaluation": "営業したい", "note": "…"}]'` | シートのクライアント評価を取り込む |
| `salesai deal set --data '{"lead_id": N, "status": "meeting_set", "next_action": "…"}'` | 返信・商談の状況を記録（none / replied / meeting_set / proposal / won / lost） |
| `salesai form map-put --data '<JSON>'` | 問い合わせフォームの項目対応表を検証して保存する |
| `salesai demo seed` | 架空の事業者でデモ用のデータを作る。`--db data/demo.db` のように demo で始まる DB にだけ入れられる |
| `salesai sheet export [--tab 営業リスト]` | スプレッドシートの7タブに貼る表を JSON と CSV（`data/exports/sheets/`）で書き出す |
| `salesai draft put --data '<JSON>'` | 下書きを保存。`{"lead_id", "subject", "body"}`、再作成依頼への書き直しは `{"draft_id", …}`。調査メモに事実とページの URL がない相手（`no_grounds`）と、同じ会社にすでに文面がある相手（`same_company`）には保存できない。結果の `advice` は直したほうがよい点（「使える実績」「提供サービス」にない実績の数字、最近のほかの文面と同じ文が多いことなど。保存は止めない） |
| `salesai draft list [--status redo_requested] [--full]` | 状態で下書きを取り出す |
| `salesai send [--preview] [--dry-run] [--limit N] [--channel all/email/form]` | 承認済みを固定ルールに通して送信。`--preview` は事前判定だけ、`--dry-run` は試験モード。フォームは送信前後の画面を `data/screenshots/` に残す |
| `salesai replies sync` | 返信を取り込み、分類して停止リストを更新 |
| `salesai report [--by …] [--since] [--until] [--account] [--include-dry-run]` | 集計を返す |
| `salesai strategy validate` / `commit --note` / `rollback <N>` / `list` | 営業ロジックの検査と版管理 |
| `salesai account add --address … [--kind gmail\|smtp] [--password-stdin]` / `list` / `enable` / `disable` | 送信アドレス（通常は管理画面で登録する） |
| `salesai account detect --address …` | メールアドレスからメールサービスを判別し、SMTP / IMAP の設定とパスワードの案内を返す（管理画面の自動入力と同じ）。パスワードは扱わない |
| `salesai routine start [--kind daily\|weekly\|monthly]` / `finish --run-id N [--status done\|stopped] [--summary …]` / `register --schedule …` / `status` | 定期実行のオン・オフの確認と実行の記録。`start` の `run` が false なら何もせずに終わる。オン・オフは管理画面の「設定」で切り替える |
| `salesai ui [--port 8765]` | 管理画面を 127.0.0.1 で起動してブラウザで開く |
| `salesai export-logs` | 伏せ字済みの診断ファイルを `data/exports/` に書き出す |
| `salesai backup` | DB の控えを `data/backups/` に取る |

承認・却下・編集のコマンドはありません。人が管理画面で行います。
