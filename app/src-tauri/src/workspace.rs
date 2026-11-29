//! 作業フォルダ（開発ドキュメント 3.3）。利用者の PC では、ここの外に書かない（NFR-11）。

use std::ffi::OsString;
use std::path::{Path, PathBuf};

/// ホームの下に作る作業フォルダの名前。
pub const DIR_NAME: &str = "営業AI";
/// 作業フォルダの場所を変える環境変数（開発と試験用）。
pub const ENV: &str = "SALESAI_WORKSPACE";

/// 作業フォルダの場所。環境変数があればそれ、なければホームの「営業AI」。
pub fn resolve(env: Option<OsString>, home: Option<PathBuf>) -> Option<PathBuf> {
    match env {
        Some(v) if !v.is_empty() => Some(PathBuf::from(v)),
        _ => home.map(|h| h.join(DIR_NAME)),
    }
}

/// 今の PC での作業フォルダの場所。
pub fn current() -> Option<PathBuf> {
    resolve(std::env::var_os(ENV), dirs::home_dir())
}

/// 営業AI のコマンドの入口（フォルダの直下の salesai / salesai.cmd）。
pub fn entry(ws: &Path) -> PathBuf {
    if cfg!(windows) {
        ws.join("salesai.cmd")
    } else {
        ws.join("salesai")
    }
}

/// 初回の準備が済んでいるか（入口・依存・DB がそろっている）。
pub fn is_ready(ws: &Path) -> bool {
    entry(ws).is_file() && ws.join(".venv").is_dir() && ws.join("data").join("salesai.db").is_file()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn env_wins_over_home() {
        let got = resolve(
            Some(OsString::from("/tmp/ws")),
            Some(PathBuf::from("/home/u")),
        );
        assert_eq!(got, Some(PathBuf::from("/tmp/ws")));
    }

    #[test]
    fn defaults_to_home_folder() {
        let got = resolve(None, Some(PathBuf::from("/home/u")));
        assert_eq!(got, Some(PathBuf::from("/home/u").join("営業AI")));
        assert_eq!(resolve(Some(OsString::new()), None), None);
    }

    #[test]
    fn ready_needs_entry_venv_and_db() {
        let dir = tempfile::tempdir().unwrap();
        let ws = dir.path();
        assert!(!is_ready(ws));
        std::fs::write(entry(ws), "").unwrap();
        std::fs::create_dir(ws.join(".venv")).unwrap();
        assert!(!is_ready(ws));
        std::fs::create_dir(ws.join("data")).unwrap();
        std::fs::write(ws.join("data").join("salesai.db"), "").unwrap();
        assert!(is_ready(ws));
    }
}
