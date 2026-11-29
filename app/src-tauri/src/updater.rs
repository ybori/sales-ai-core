//! アプリ自身の更新（FR-12、開発ドキュメント 3.11）。起動役（このアプリ）を変えた版を公開したとき、
//! 公開リリースの latest.json を確かめ、利用者に聞いてから入れ替えて開き直す。
//! 営業AI 本体の更新は、作業フォルダの scripts/auto_update.py が受け持つ（ここでは扱わない）。
//!
//! 更新の配布物は、更新の鍵（OS の署名とは別）で署名する。鍵の扱いは開発ドキュメント 3.11。

use std::time::Duration;

use tauri::AppHandle;
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use tauri_plugin_updater::UpdaterExt;

/// 確かめる間隔。起動の少しあとに1回、そのあとは1日1回。
pub const FIRST_DELAY: Duration = Duration::from_secs(60);
pub const INTERVAL: Duration = Duration::from_secs(24 * 60 * 60);
/// 更新を確かめない（開発と試験用）。
pub const OFF_ENV: &str = "SALESAI_NO_APP_UPDATE";

pub fn enabled() -> bool {
    !cfg!(debug_assertions) && std::env::var_os(OFF_ENV).is_none()
}

/// 新しい版があれば聞いて入れ替える。入れ替えたら true（呼び出し側で開き直す）。
pub async fn check_once(app: &AppHandle) -> bool {
    let Ok(updater) = app.updater() else {
        return false;
    };
    let Ok(Some(update)) = updater.check().await else {
        return false; // 最新版、またはネットワークの問題（次の機会に確かめる）
    };
    let ok = app
        .dialog()
        .message(format!(
            "新しい営業AI のアプリ（v{}）があります。更新しますか？\n\n\
             更新のあと、アプリを開き直します。データと営業ロジックはそのまま残ります。",
            update.version
        ))
        .title("アプリの更新")
        .buttons(MessageDialogButtons::OkCancelCustom(
            "更新する".into(),
            "あとで".into(),
        ))
        .blocking_show();
    if !ok {
        return false;
    }
    update.download_and_install(|_, _| {}, || {}).await.is_ok()
}

/// 裏で1日1回確かめる。
pub fn start(app: AppHandle) {
    if !enabled() {
        return;
    }
    std::thread::spawn(move || {
        std::thread::sleep(FIRST_DELAY);
        loop {
            if tauri::async_runtime::block_on(check_once(&app)) {
                crate::stop_admin(&app);
                app.restart();
            }
            std::thread::sleep(INTERVAL);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_points_to_public_release_with_key() {
        let conf: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        let updater = &conf["plugins"]["updater"];
        assert!(updater["pubkey"].as_str().is_some_and(|k| k.len() > 40));
        let endpoints = updater["endpoints"].as_array().unwrap();
        assert_eq!(
            endpoints[0].as_str().unwrap(),
            "https://github.com/ybori/sales-ai-core/releases/latest/download/latest.json"
        );
        assert_eq!(conf["bundle"]["createUpdaterArtifacts"], true);
    }

    #[test]
    fn checks_daily_and_can_be_turned_off() {
        assert_eq!(INTERVAL.as_secs(), 86_400);
        assert!(FIRST_DELAY < INTERVAL);
        // テストはデバッグ版なので、確かめない
        assert!(!enabled());
    }
}
