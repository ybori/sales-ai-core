---
name: check-replies
description: 送信アドレスの受信箱から返信を取り込み、返信・配信停止・不達・自動応答に分類して、対応が必要なものを伝える。配信停止は自動で停止リストに入る。「返信を確認して」と言われたときに使う。
---

# 返信の確認

## 手順

1. 取り込む:

   ```
   uv run salesai replies sync --json
   ```

2. 結果を伝える:
   - `counts`: 返信（reply）、配信停止（unsubscribe）、不達（bounce）、自動応答（auto）の件数。
   - 配信停止は停止リストに自動で登録済みで、以後は送られないこと。
   - `needs_attention`: 人の対応が必要な返信。会社名と要旨（`snippet`）を一覧にして伝える。
   - 返信があった相手は、商談管理に記録する: `uv run salesai deal set --json --data '{"lead_id": 3, "status": "replied"}'`。商談の日時が決まったとテスターから聞いたら `"status": "meeting_set", "next_action": "12/5 14時 オンライン"` のように記録する。
   - `errors` があれば、内容と「管理画面の設定で送信アドレスを確認してください」を伝える。

## してはいけないこと

- 返信に自動で返事を書いたり送ったりしない（人が対応する）。
- 停止リストから外さない。
