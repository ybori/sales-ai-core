---
name: form-map
description: 問い合わせフォームのページを読み、入力欄と送信ボタンの対応表を作って保存する。フォームでの営業文面づくりと送信（スクリプトが行う）の準備に使う。「フォームの対応表を作って」「フォーム営業の準備をして」と言われたときに使う。
---

# フォームの項目対応表

AI は対応表を作るだけ。入力と送信はスクリプトが、承認済みの下書きについて固定ルールに通してから行う。

## 手順

1. 対象を取り出す: `uv run salesai lead list --eligibility ok --json` のうち、`form_url` があり、メールアドレスがない（またはフォームで送りたい）リード。
2. フォームのページを読む。確かめること:
   - 「営業お断り」「営業目的のお問い合わせはご遠慮ください」などの表示。あれば対応表は作らず、`uv run salesai lead update --json --data '{"id": N, "no_solicit_text": "見つけた文言"}'` で記録する。
   - CAPTCHA（「私はロボットではありません」、画像認証など）。あれば `"captcha": true` を付けて保存する（送信対象外になる）。突破しようとしない。
   - 入力欄ごとの CSS セレクタ（`#name`、`input[name="email"]` など）、必須の欄、選択肢、同意のチェック欄。
   - 本文の文字数の上限（「1000文字以内」の表示や maxlength）。
   - 送信ボタン、確認画面がある場合は確認画面の送信ボタン、完了画面に出る文言。
3. 対応表を保存する:

   ```
   uv run salesai form map-put --json --data '<JSON>'
   ```

   ```json
   {
     "lead_id": 12,
     "form_url": "https://www.sample-gym.example.jp/contact/",
     "fields": [
       {"selector": "#company", "value": "sender_company"},
       {"selector": "#name", "value": "sender_name"},
       {"selector": "#email", "value": "sender_email"},
       {"selector": "#tel", "value": "sender_phone"},
       {"selector": "#kind", "select": "その他"},
       {"selector": "#message", "value": "body"},
       {"selector": "#privacy", "check": true}
     ],
     "submit": "#confirm-button",
     "confirm": "#send-button",
     "success_text": "送信が完了しました",
     "char_limit": 1000,
     "captcha": false
   }
   ```

   - `value` に使えるのは `sender_name`、`sender_company`、`sender_email`、`sender_phone`、`sender_address`、`sender_contact`、`subject`、`body`。本文（`body`）の欄はちょうど1つ。
   - 選択肢は `select`（表示されている文字）、同意欄は `"check": true`、決まった文字を入れる欄は `fixed`。
   - `form_url` はリードに登録したフォームの URL と同じにする。
4. フォーム用の下書きを作る（draft の手順で `"channel": "form"` を付ける）。本文の上限は「フォームの上限 − 署名の文字数」で、超えると保存できない。
5. 結果を伝える: 対応表を作った件数、CAPTCHA や営業お断りで対象外にした件数。送信は人が承認した後、send の手順で `--channel form` を付けて行う。

## してはいけないこと

- CAPTCHA やアクセス制限を回避しない。ログインが必要なフォームは対象外にする。
- 対応表に、送信者情報以外の個人情報や、パスワードを書かない。
- フォームを自分で送信しない。
