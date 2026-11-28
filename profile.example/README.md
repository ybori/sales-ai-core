# プロファイルの見本

営業AI の「利用者ごとの内容」の見本です。初めて起動したとき、これが `profile/` にコピーされます
（`profile/` はリポジトリに含まれません）。自分の事業に合わせて `profile/strategy/` を書き換えてください。

| ファイル | 中身 |
| --- | --- |
| `strategy/targeting.md` | 狙う相手。`## 区分` に、リストを分ける区分（英小文字の名前と表示名）を書く |
| `strategy/scoring.md` | 営業適合スコアの配点（合計100点） |
| `strategy/references.md` | 似た事業者を探すときの参考 Instagram アカウント |
| `strategy/messaging.md` | 文面の方針、提供サービス、使える実績、文字数 |
| `strategy/templates/*.md` | 文面の型 |
| `docs/`（任意） | 顧客の仕様書やメモなど、共有しない資料 |

`profile/` は git で版管理されます（営業ロジックを確定するたびにバージョンが上がる）。
複数の PC で使う・バックアップを取るときは、`profile/` に**非公開**のリポジトリを remote として設定してください。
別の場所に置くときは、環境変数 `SALESAI_PROFILE` でフォルダを指定します。
