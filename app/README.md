# 営業AI のデスクトップアプリ（app/）

Tauri（Rust）で作った起動役です。開発ドキュメント 3.1・3.10・3.11 を参照。

- 窓・メニュー（トレイ）・初回の準備・更新を受け持つ。営業の処理は作業フォルダの `salesai` コマンドに任せる。
- 窓には、アプリに同梱した画面（`ui/`）と、裏で動かす管理画面（`salesai ui`、127.0.0.1）だけを表示する。
  それ以外のページは、いつものブラウザで開く（`src-tauri/src/nav.rs`）。
- 窓を閉じても裏で動き続ける（夜の作業のため）。終了はトレイ（メニューバー）から。
- 作業フォルダはホームの「営業AI」。環境変数 `SALESAI_WORKSPACE` で変えられる（開発と試験用）。

## 手元で動かす

```
cd app
npm ci
npx tauri dev      # 開発版
npx tauri build    # 配布用（macOS は .app と .dmg、Windows はインストーラー）
```

検査（CI の 13・14）:

```
cd app/src-tauri
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```
