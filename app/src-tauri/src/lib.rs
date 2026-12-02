//! 営業AI のデスクトップアプリ（起動役）。開発ドキュメント 3.1・3.10・3.11。
//!
//! アプリは窓・メニュー・初回の準備・更新を受け持ち、営業の処理はすべて `salesai` コマンド
//! （作業フォルダの管理画面）に任せる。固定ルールをアプリに二重に持たない。

mod downloads;
mod nav;
mod server;
mod setup;
mod uninstall;
mod updater;
mod workspace;

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{
    webview::DownloadEvent, AppHandle, Emitter, Manager, RunEvent, State, WebviewUrl,
    WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_opener::OpenerExt;

pub const MAIN: &str = "main";

#[derive(Default)]
pub struct AppState {
    workspace: Option<PathBuf>,
    server: Mutex<Option<server::Server>>,
    port: Mutex<Option<u16>>,
    setting_up: AtomicBool,
}

#[derive(Serialize)]
struct Status {
    version: String,
    workspace: Option<String>,
    ready: bool,
    port: Option<u16>,
    has_bundle: bool,
    steps: Vec<(&'static str, &'static str)>,
    os: &'static str,
    /// アプリを更新したあとで、作業フォルダの本体を入れ替える必要があれば、その前後の版
    update_from: Option<String>,
    update_to: Option<String>,
}

/// 同梱の画面が、今の状態（作業フォルダ・準備の済み具合）を知るための操作。
#[tauri::command]
fn app_status(app: AppHandle, state: State<'_, AppState>) -> Status {
    let ready = state.workspace.as_deref().is_some_and(workspace::is_ready);
    let bundle = setup::find_bundle(app.path().resource_dir().ok().as_deref());
    let (update_from, update_to) = match (ready, &bundle, state.workspace.as_deref()) {
        (true, Some(b), Some(ws)) if setup::update_needed(b, ws) => (
            setup::installed_version(ws).or_else(|| Some("前の版".into())),
            setup::version_of(b),
        ),
        _ => (None, None),
    };
    Status {
        version: app.package_info().version.to_string(),
        workspace: state.workspace.as_ref().map(|p| p.display().to_string()),
        ready,
        port: *state.port.lock().unwrap(),
        has_bundle: bundle.is_some(),
        steps: setup::STEPS.to_vec(),
        os: std::env::consts::OS,
        update_from,
        update_to,
    }
}

/// 初回の準備を裏で始める。進み具合は "setup" の知らせで画面に送る。
#[tauri::command]
fn start_setup(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    let ws = state
        .workspace
        .clone()
        .ok_or("ホームのフォルダが見つかりません")?;
    let bundle = setup::find_bundle(app.path().resource_dir().ok().as_deref())
        .ok_or("アプリに営業AI の本体が入っていません。アプリを入れ直してください")?;
    if state.setting_up.swap(true, Ordering::SeqCst) {
        return Err("準備はすでに進んでいます".into());
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        let emit = |e: setup::Event| {
            let _ = handle.emit("setup", e);
        };
        if let Err(message) = setup::run(&bundle, &ws, &emit) {
            emit(setup::Event::Failed { message });
        }
        handle
            .state::<AppState>()
            .setting_up
            .store(false, Ordering::SeqCst);
    });
    Ok(())
}

/// 管理画面を動かし、窓に表示する。
#[tauri::command]
fn open_admin(app: AppHandle) -> Result<(), String> {
    start_admin(&app)
}

fn start_admin(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<AppState>();
    let ws = state
        .workspace
        .clone()
        .ok_or("ホームのフォルダが見つかりません")?;
    if !workspace::is_ready(&ws) {
        return Err("初回の準備がまだ済んでいません".into());
    }
    let port = {
        let mut guard = state.server.lock().unwrap();
        if let Some(s) = guard.as_ref() {
            s.port
        } else {
            let s = server::Server::start(&ws)
                .map_err(|e| format!("管理画面を起動できませんでした: {e}"))?;
            let port = s.port;
            *guard = Some(s);
            port
        }
    };
    *state.port.lock().unwrap() = Some(port);
    if !server::wait_ready(port, Duration::from_secs(90)) {
        return Err("管理画面が起動しませんでした。アプリを開き直してください".into());
    }
    let url = server::url(port).parse().map_err(|e| format!("{e}"))?;
    if let Some(w) = app.get_webview_window(MAIN) {
        w.navigate(url).map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window(MAIN) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

pub(crate) fn stop_admin(app: &AppHandle) {
    if let Some(mut s) = app.state::<AppState>().server.lock().unwrap().take() {
        s.stop();
    }
}

/// 管理画面からの書き出しを作業フォルダに保存し、保存できたら場所を開いて見せる。
fn on_download(app: &AppHandle, pending: &downloads::Pending, event: DownloadEvent<'_>) -> bool {
    match event {
        DownloadEvent::Requested { url, destination } => {
            let state = app.state::<AppState>();
            let port = *state.port.lock().unwrap();
            let Some(ws) = state.workspace.clone() else {
                return false;
            };
            if !nav::is_internal(url.as_str(), port) {
                return false;
            }
            let dir = downloads::exports_dir(&ws);
            if std::fs::create_dir_all(&dir).is_err() {
                download_failed(app);
                return false;
            }
            *destination = pending.reserve(url.as_str(), &dir, destination);
        }
        DownloadEvent::Finished { url, path, success } => {
            let saved = pending.take(url.as_str()).or(path);
            match saved {
                Some(p) if success => {
                    let _ = app.opener().reveal_item_in_dir(p);
                }
                _ => download_failed(app),
            }
        }
        _ => {}
    }
    true
}

fn download_failed(app: &AppHandle) {
    app.dialog()
        .message("書き出したファイルを保存できませんでした。空き容量を確かめて、もう一度押してください。")
        .title("営業AI")
        .kind(MessageDialogKind::Error)
        .show(|_| {});
}

fn build_window(app: &AppHandle) -> tauri::Result<()> {
    let handle = app.clone();
    let pending = downloads::Pending::default();
    WebviewWindowBuilder::new(app, MAIN, WebviewUrl::App("index.html".into()))
        .title("営業AI")
        .inner_size(1280.0, 860.0)
        .min_inner_size(800.0, 600.0)
        .on_navigation(move |url| {
            let port = *handle.state::<AppState>().port.lock().unwrap();
            if nav::is_internal(url.as_str(), port) {
                return true;
            }
            // 窓の外のページ（メールサービスの設定・AI ツールのログインなど）は、いつものブラウザで開く
            let _ = handle.opener().open_url(url.as_str(), None::<&str>);
            false
        })
        .on_download(move |webview, event| on_download(webview.app_handle(), &pending, event))
        .build()?;
    Ok(())
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "営業AI を開く", true, None::<&str>)?;
    let quit = MenuItem::with_id(
        app,
        "quit",
        "終了する（夜の作業も止まります）",
        true,
        None::<&str>,
    )?;
    let folder = MenuItem::with_id(app, "folder", "作業フォルダを開く", true, None::<&str>)?;
    let remove = MenuItem::with_id(app, "uninstall", "アンインストール…", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &folder, &remove, &quit])?;
    let mut tray = TrayIconBuilder::with_id("tray")
        .menu(&menu)
        .tooltip("営業AI");
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.on_menu_event(|app, event| match event.id.as_ref() {
        "open" => show_main(app),
        "folder" => {
            if let Some(ws) = app.state::<AppState>().workspace.clone() {
                let _ = app.opener().open_path(ws.to_string_lossy(), None::<&str>);
            }
        }
        "uninstall" => {
            let app = app.clone();
            std::thread::spawn(move || run_uninstall(&app));
        }
        "quit" => app.exit(0),
        _ => {}
    })
    .build(app)?;
    Ok(())
}

/// アンインストール：確認 → キーチェーンのパスワード → 管理画面を止める → 作業フォルダとアプリの保存場所を消す。
fn run_uninstall(app: &AppHandle) {
    let Some(ws) = app.state::<AppState>().workspace.clone() else {
        return;
    };
    let home = dirs::home_dir();
    if let Err(e) = uninstall::check_workspace(&ws, home.as_deref()) {
        app.dialog()
            .message(e)
            .kind(MessageDialogKind::Error)
            .title("営業AI")
            .blocking_show();
        return;
    }
    let ok = app
        .dialog()
        .message(format!(
            "営業AI をアンインストールしますか？\n\n次のものを消します。元に戻せません。\n\
             ・作業フォルダ（{}）と、その中のリスト・送信の記録・営業ロジック\n\
             ・キーチェーンに保存した送信アドレスのパスワード\n\
             ・このアプリが作った保存場所\n\n\
             営業ロジックやリストを残したいときは、先に書き出して、保存したファイルを\
             作業フォルダの外へ移してください。",
            ws.display()
        ))
        .title("アンインストール")
        .kind(MessageDialogKind::Warning)
        .buttons(MessageDialogButtons::OkCancelCustom(
            "消す".into(),
            "やめる".into(),
        ))
        .blocking_show();
    if !ok {
        return;
    }
    let mut problems = Vec::new();
    if let Err(e) = uninstall::remove_passwords(&ws) {
        problems.push(e);
    }
    stop_admin(app);
    if let Some(w) = app.get_webview_window(MAIN) {
        let _ = w.destroy();
    }
    let app_dirs = uninstall::app_dirs(app, home.as_deref());
    let mut targets = vec![ws.clone()];
    targets.extend(app_dirs.iter().cloned());
    uninstall::remove_all(&targets);
    let left = uninstall::leftovers(&ws, &app_dirs);
    for p in &left {
        problems.push(format!("消せませんでした: {}", p.display()));
    }
    let how = if cfg!(target_os = "macos") {
        "最後に、アプリ本体（営業AI）を「アプリケーション」フォルダからゴミ箱に入れてください。"
    } else {
        "最後に、Windows の「設定」→「アプリ」→「インストールされているアプリ」から「営業AI」をアンインストールしてください。"
    };
    let body = if problems.is_empty() {
        format!("作業フォルダとパスワードを消しました。\n{how}")
    } else {
        format!("一部を消せませんでした。\n{}\n\n{how}", problems.join("\n"))
    };
    app.dialog()
        .message(body)
        .title("アンインストール")
        .blocking_show();
    app.exit(0);
}

pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .manage(AppState {
            workspace: workspace::current(),
            ..Default::default()
        })
        .invoke_handler(tauri::generate_handler![
            app_status,
            open_admin,
            start_setup
        ])
        .setup(|app| {
            build_window(app.handle())?;
            build_tray(app.handle())?;
            updater::start(app.handle().clone());
            Ok(())
        })
        .on_window_event(|window, event| {
            // 窓を閉じても裏で動き続ける（夜の作業のため）。終了はトレイ（メニューバー）から
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == MAIN {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("営業AI のアプリを起動できませんでした");
    app.run(|app, event| match event {
        RunEvent::Exit => stop_admin(app),
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_main(app),
        _ => {}
    });
}
