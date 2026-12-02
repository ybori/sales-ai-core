//! 管理画面からの書き出し（リスト・レポート・営業の設定）を保存する。
//!
//! アプリの窓は、受け取る処理がないとダウンロードを捨てる（Mac では、押しても何も起きない）。
//! 保存先は作業フォルダの data/exports（作業フォルダの外に書かない。NFR-11）。保存したら場所を開いて見せる。

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

/// 書き出しの置き場。
pub fn exports_dir(ws: &Path) -> PathBuf {
    ws.join("data").join("exports")
}

/// 保存先。同じ名前があれば番号を付け、今あるファイルも、保存している途中のものも上書きしない。
pub fn destination(dir: &Path, suggested: &Path, busy: &[PathBuf]) -> PathBuf {
    let name = suggested
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| "書き出し".into());
    let (base, ext) = match name.rsplit_once('.') {
        Some((b, e)) if !b.is_empty() => (b.to_string(), format!(".{e}")),
        _ => (name.clone(), String::new()),
    };
    let mut path = dir.join(&name);
    let mut n = 2;
    while path.exists() || busy.contains(&path) {
        path = dir.join(format!("{base} ({n}){ext}"));
        n += 1;
    }
    path
}

/// 保存している途中のもの（Mac では、終わったときに保存先が渡されないので覚えておく）。
#[derive(Default)]
pub struct Pending(Mutex<HashMap<String, Vec<PathBuf>>>);

impl Pending {
    /// 保存先を決めて覚える。
    pub fn reserve(&self, url: &str, dir: &Path, suggested: &Path) -> PathBuf {
        let mut map = self.0.lock().unwrap();
        let busy: Vec<PathBuf> = map.values().flatten().cloned().collect();
        let path = destination(dir, suggested, &busy);
        map.entry(url.to_string()).or_default().push(path.clone());
        path
    }

    pub fn take(&self, url: &str) -> Option<PathBuf> {
        let mut map = self.0.lock().unwrap();
        let list = map.get_mut(url)?;
        let path = (!list.is_empty()).then(|| list.remove(0));
        if list.is_empty() {
            map.remove(url);
        }
        path
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn saves_inside_exports_without_overwriting() {
        let dir = tempfile::tempdir().unwrap();
        let asked = Path::new("/Users/u/Downloads/営業AI_シート_20261202.xlsx");
        let first = destination(dir.path(), asked, &[]);
        assert_eq!(first, dir.path().join("営業AI_シート_20261202.xlsx"));
        std::fs::write(&first, b"x").unwrap();
        let second = destination(dir.path(), asked, &[]);
        assert_eq!(second, dir.path().join("営業AI_シート_20261202 (2).xlsx"));
        let outside = destination(dir.path(), Path::new("../../x.json"), &[]);
        assert_eq!(outside, dir.path().join("x.json"));
    }

    #[test]
    fn remembers_each_download_until_it_finishes() {
        let p = Pending::default();
        let dir = tempfile::tempdir().unwrap();
        let a = p.reserve("u", dir.path(), Path::new("a.xlsx"));
        let b = p.reserve("u", dir.path(), Path::new("a.xlsx"));
        assert_eq!(b, dir.path().join("a (2).xlsx"));
        assert_eq!(p.take("u"), Some(a));
        assert_eq!(p.take("u"), Some(b));
        assert_eq!(p.take("u"), None);
    }
}
