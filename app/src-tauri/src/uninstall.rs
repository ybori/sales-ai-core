//! アンインストール（FR-14、NFR-11、T-24）。作業フォルダと、アプリが作った保存場所を消して、
//! PC を元に戻す。キーチェーンのパスワードは `salesai uninstall --yes` が消す。

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

/// 消してよい作業フォルダか。ホームそのものや、その上のフォルダは決して消さない。
pub fn check_workspace(ws: &Path, home: Option<&Path>) -> Result<(), String> {
    if !ws.is_absolute() || ws.components().count() < 3 {
        return Err(format!(
            "作業フォルダの場所がおかしいため、消しません: {}",
            ws.display()
        ));
    }
    if let Some(home) = home {
        if home.starts_with(ws) {
            return Err(format!("ホームのフォルダは消しません: {}", ws.display()));
        }
    }
    if !ws.exists() {
        return Ok(());
    }
    let named = ws
        .file_name()
        .is_some_and(|n| n == crate::workspace::DIR_NAME);
    let looks_like = crate::workspace::entry(ws).is_file()
        || fs::read_to_string(ws.join("pyproject.toml"))
            .map(|t| t.contains("name = \"salesai\""))
            .unwrap_or(false);
    if named || looks_like {
        Ok(())
    } else {
        Err(format!(
            "営業AI の作業フォルダに見えないため、消しません: {}",
            ws.display()
        ))
    }
}

/// フォルダを消す。Windows で使用中のファイルが残るときに備えて、少し待って何度か試す。
/// 消せずに残った場所を返す。
pub fn remove_all(dirs: &[PathBuf]) -> Vec<PathBuf> {
    let mut left = Vec::new();
    for dir in dirs {
        for attempt in 0..5 {
            if !dir.exists() || fs::remove_dir_all(dir).is_ok() {
                break;
            }
            if attempt < 4 {
                std::thread::sleep(Duration::from_millis(400));
            }
        }
        if dir.exists() {
            left.push(dir.clone());
        }
    }
    left
}

/// アプリ（Tauri と OS の表示部品）が作る保存場所。
pub fn app_dirs(app: &tauri::AppHandle, home: Option<&Path>) -> Vec<PathBuf> {
    use tauri::Manager;
    let p = app.path();
    let mut dirs: Vec<PathBuf> = [
        p.app_data_dir(),
        p.app_local_data_dir(),
        p.app_cache_dir(),
        p.app_config_dir(),
        p.app_log_dir(),
    ]
    .into_iter()
    .filter_map(Result::ok)
    .collect();
    if cfg!(target_os = "macos") {
        if let Some(home) = home {
            let id = &app.config().identifier;
            for sub in [
                "WebKit",
                "HTTPStorages",
                "Caches",
                "Saved Application State",
            ] {
                let name = if sub == "Saved Application State" {
                    format!("{id}.savedState")
                } else {
                    id.clone()
                };
                dirs.push(home.join("Library").join(sub).join(name));
            }
            dirs.push(
                home.join("Library")
                    .join("Preferences")
                    .join(format!("{id}.plist")),
            );
        }
    }
    dirs.sort();
    dirs.dedup();
    dirs
}

/// キーチェーンのパスワードを消す（作業フォルダの salesai コマンドに頼む）。
pub fn remove_passwords(ws: &Path) -> Result<(), String> {
    if !crate::workspace::entry(ws).is_file() || !ws.join(".venv").is_dir() {
        return Ok(()); // 準備の途中で止めた場合は、パスワードはまだ登録されていない
    }
    let mut cmd = crate::server::salesai(ws);
    cmd.args(["--json", "uninstall", "--yes"]);
    let out = cmd
        .output()
        .map_err(|e| format!("パスワードを消すコマンドを動かせませんでした: {e}"))?;
    if out.status.success() {
        Ok(())
    } else {
        Err("キーチェーンのパスワードを消せませんでした。OS のキーチェーンで「salesai」を探して消してください".into())
    }
}

/// 消したあとに、作業フォルダとアプリの保存場所が残っていないか。
pub fn leftovers(ws: &Path, dirs: &[PathBuf]) -> Vec<PathBuf> {
    std::iter::once(ws.to_path_buf())
        .chain(dirs.iter().cloned())
        .filter(|p| p.exists())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refuses_home_and_strange_folders() {
        let dir = tempfile::tempdir().unwrap();
        let home = dir.path().join("home");
        fs::create_dir_all(&home).unwrap();
        assert!(check_workspace(&home, Some(&home)).is_err());
        assert!(check_workspace(dir.path(), Some(&home)).is_err());
        assert!(check_workspace(Path::new("relative"), Some(&home)).is_err());
        let other = home.join("Documents");
        fs::create_dir_all(&other).unwrap();
        assert!(check_workspace(&other, Some(&home))
            .unwrap_err()
            .contains("見えない"));
        let ws = home.join("営業AI");
        assert!(check_workspace(&ws, Some(&home)).is_ok()); // まだない
        fs::create_dir_all(&ws).unwrap();
        assert!(check_workspace(&ws, Some(&home)).is_ok());
        let custom = home.join("work");
        fs::create_dir_all(&custom).unwrap();
        fs::write(
            custom.join("pyproject.toml"),
            "[project]\nname = \"salesai\"\n",
        )
        .unwrap();
        assert!(check_workspace(&custom, Some(&home)).is_ok());
    }

    /// T-24：作業フォルダとアプリの保存場所を消すと、ホームに何も残らない
    #[test]
    fn t24_nothing_is_left() {
        let dir = tempfile::tempdir().unwrap();
        let home = dir.path().join("home");
        fs::create_dir_all(&home).unwrap();
        let before: Vec<_> = fs::read_dir(&home).unwrap().collect();
        let ws = home.join("営業AI");
        for sub in [
            ".tools/bin",
            ".venv/lib",
            "data/backups",
            "profile/versions/v1",
        ] {
            fs::create_dir_all(ws.join(sub)).unwrap();
        }
        fs::write(ws.join("data").join("salesai.db"), "db").unwrap();
        let app_dir = home.join("Library").join("WebKit").join("jp.salesai.app");
        fs::create_dir_all(&app_dir).unwrap();
        check_workspace(&ws, Some(&home)).unwrap();
        let dirs = vec![ws.clone(), app_dir.clone()];
        assert!(remove_all(&dirs).is_empty());
        assert!(leftovers(&ws, &[app_dir]).is_empty());
        // アプリの保存場所の親（Library など、もとからある場所）は消さない
        assert!(home.join("Library").join("WebKit").exists());
        fs::remove_dir_all(home.join("Library")).unwrap();
        assert_eq!(fs::read_dir(&home).unwrap().count(), before.len());
    }

    #[test]
    fn missing_entry_skips_password_removal() {
        let dir = tempfile::tempdir().unwrap();
        assert!(remove_passwords(dir.path()).is_ok());
    }
}
