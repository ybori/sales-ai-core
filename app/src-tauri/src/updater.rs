//! アプリ自身の更新（FR-12、開発ドキュメント 3.11）。起動役（このアプリ）を変えた版を公開したとき、
//! 公開リリースの latest.json を確かめ、作業をしていないときに入れ替えて開き直す
//! （設定の「自動更新」がオフのときは、利用者に聞いてから）。
//! 営業AI 本体の更新は、作業フォルダの scripts/auto_update.py が受け持つ（ここでは扱わない）。
//!
//! 更新の配布物は、更新の鍵（OS の署名とは別）で署名する。鍵の扱いは開発ドキュメント 3.11。

use std::time::{Duration, Instant};

use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use tauri_plugin_updater::UpdaterExt;

/// 確かめる間隔。起動の少しあとに1回、そのあとは1時間ごと。
pub const FIRST_DELAY: Duration = Duration::from_secs(60);
pub const INTERVAL: Duration = Duration::from_secs(60 * 60);
/// 入れ替えを待つあいだ、作業が終わったかを確かめる間隔。
pub const WAIT_STEP: Duration = Duration::from_secs(2 * 60);
/// 起動してまもないあいだは、窓を見ていても入れ替える（作業を始める前なので）。
pub const JUST_STARTED: Duration = Duration::from_secs(5 * 60);
/// 更新を確かめない（開発と試験用）。
pub const OFF_ENV: &str = "SALESAI_NO_APP_UPDATE";

pub fn enabled() -> bool {
    !cfg!(debug_assertions) && std::env::var_os(OFF_ENV).is_none()
}

/// 管理画面から見た、今の状態。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Admin {
    /// AI の作業・送信・毎晩の準備などが動いている
    pub busy: bool,
    /// 設定の「自動更新」がオン
    pub auto_update: bool,
}

/// 今すぐ開き直してよいか。作業の途中では開き直さない。
/// 窓を見ているあいだ（前に出ていて選ばれている）は、起動してまもないときだけ開き直す。
pub fn can_restart_now(admin: Admin, watching: bool, since_start: Duration) -> bool {
    !admin.busy && (!watching || since_start < JUST_STARTED)
}

fn admin_state(app: &AppHandle) -> Option<Admin> {
    let port = (*app.state::<crate::AppState>().port.lock().unwrap())?;
    let v = crate::server::get_json(port, "/app/state")?;
    Some(Admin {
        busy: v["busy"].as_bool()?,
        auto_update: v["auto_update"].as_bool()?,
    })
}

fn watching(app: &AppHandle) -> bool {
    app.get_webview_window(crate::MAIN).is_some_and(|w| {
        w.is_visible().unwrap_or(false)
            && w.is_focused().unwrap_or(false)
            && !w.is_minimized().unwrap_or(false)
    })
}

fn ask(app: &AppHandle, version: &str) -> bool {
    app.dialog()
        .message(format!(
            "新しい営業AI のアプリ（v{version}）があります。更新しますか？\n\n\
             更新のあと、アプリを開き直します。データと営業の設定はそのまま残ります。"
        ))
        .title("アプリの更新")
        .buttons(MessageDialogButtons::OkCancelCustom(
            "更新する".into(),
            "あとで".into(),
        ))
        .blocking_show()
}

/// 新しい版があれば入れ替える。入れ替える準備ができたら true（呼び出し側で開き直す）。
///
/// 設定の「自動更新」がオン（初めから）なら、聞かずに取得しておき、作業をしていないときに
/// 入れ替える。オフなら、これまでどおり利用者に聞く。管理画面が動いていなければ、次の機会にする。
pub async fn check_once(app: &AppHandle, started: Instant) -> bool {
    let Ok(updater) = app.updater() else {
        return false;
    };
    let Ok(Some(update)) = updater.check().await else {
        return false; // 最新版、またはネットワークの問題（次の機会に確かめる）
    };
    let Some(admin) = admin_state(app) else {
        return false; // 初回の準備の途中など（管理画面がまだ動いていない）
    };
    if !admin.auto_update && !ask(app, &update.version) {
        return false;
    }
    // 先に取得しておく（署名はここで確かめる）
    let Ok(bytes) = update.download(|_, _| {}, || {}).await else {
        return false;
    };
    if admin.auto_update {
        // 作業の途中では入れ替えない。終わるまで待つ
        loop {
            match admin_state(app) {
                Some(now) if can_restart_now(now, watching(app), started.elapsed()) => break,
                Some(now) if !now.auto_update => return false,
                _ => std::thread::sleep(WAIT_STEP),
            }
        }
    }
    // Windows では入れ替えの道具がアプリを閉じるので、先に管理画面を止める
    crate::stop_admin(app);
    let _ = update.install(bytes);
    true
}

/// 裏で1時間ごとに確かめる。
pub fn start(app: AppHandle) {
    if !enabled() {
        return;
    }
    let started = Instant::now();
    std::thread::spawn(move || {
        std::thread::sleep(FIRST_DELAY);
        loop {
            if tauri::async_runtime::block_on(check_once(&app, started)) {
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
    fn checks_hourly_and_can_be_turned_off() {
        assert_eq!(INTERVAL.as_secs(), 3_600);
        assert!(FIRST_DELAY < INTERVAL && WAIT_STEP < INTERVAL);
        // テストはデバッグ版なので、確かめない
        assert!(!enabled());
    }

    #[test]
    fn restarts_only_when_not_working_and_not_watched() {
        let idle = Admin {
            busy: false,
            auto_update: true,
        };
        let busy = Admin { busy: true, ..idle };
        let long = Duration::from_secs(3 * 60 * 60);
        // 作業の途中では、いつでも入れ替えない
        assert!(!can_restart_now(busy, false, long));
        assert!(!can_restart_now(busy, true, Duration::ZERO));
        // 窓を見ていなければ入れ替える
        assert!(can_restart_now(idle, false, long));
        // 窓を見ているあいだは、起動してまもないときだけ
        assert!(can_restart_now(idle, true, Duration::from_secs(60)));
        assert!(!can_restart_now(idle, true, long));
    }
}
