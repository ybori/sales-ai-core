//! 営業AI のデスクトップアプリ（起動役）。開発ドキュメント 3.1・3.10・3.11。
//!
//! アプリは窓・メニュー・初回の準備・更新を受け持ち、営業の処理はすべて `salesai` コマンド
//! （作業フォルダの管理画面）に任せる。固定ルールをアプリに二重に持たない。

mod nav;
mod server;
mod setup;
mod workspace;

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{
    AppHandle, Emitter, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};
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
}

/// 同梱の画面が、今の状態（作業フォルダ・準備の済み具合）を知るための操作。
#[tauri::command]
fn app_status(app: AppHandle, state: State<'_, AppState>) -> Status {
    let ready = state.workspace.as_deref().is_some_and(workspace::is_ready);
    Status {
        version: app.package_info().version.to_string(),
        workspace: state.workspace.as_ref().map(|p| p.display().to_string()),
        ready,
        port: *state.port.lock().unwrap(),
        has_bundle: setup::find_bundle(app.path().resource_dir().ok().as_deref()).is_some(),
        steps: setup::STEPS.to_vec(),
        os: std::env::consts::OS,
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

fn stop_admin(app: &AppHandle) {
    if let Some(mut s) = app.state::<AppState>().server.lock().unwrap().take() {
        s.stop();
    }
}

fn build_window(app: &AppHandle) -> tauri::Result<()> {
    let handle = app.clone();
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
    let menu = Menu::with_items(app, &[&open, &quit])?;
    let mut tray = TrayIconBuilder::with_id("tray")
        .menu(&menu)
        .tooltip("営業AI");
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.on_menu_event(|app, event| match event.id.as_ref() {
        "open" => show_main(app),
        "quit" => app.exit(0),
        _ => {}
    })
    .build(app)?;
    Ok(())
}

pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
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
