//! 初回の準備（開発ドキュメント 3.11）。アプリに同梱した本体の配布物を作業フォルダに展開し、
//! 作業フォルダの導入スクリプト（scripts/install.*）で uv・Python・依存・フォーム用のブラウザをそろえ、
//! `salesai init` を行う。すべて作業フォルダの中に置く（NFR-11）。

use std::fs;
use std::io::{self, BufRead, BufReader, Read};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};

use serde::Serialize;

/// 更新で入れ替えない、利用者の場所（scripts/auto_update.py の PROTECTED と同じ）。
pub const PROTECTED: [&str; 7] = [
    "data", "profile", ".tools", ".venv", ".claude", ".agents", ".git",
];

/// 画面に出す手順。導入スクリプトの `[[step:…]]` の目印と対応する。
pub const STEPS: [(&str, &str); 5] = [
    ("extract", "営業AI を作業フォルダに置く"),
    ("uv", "準備に使う道具を入れる"),
    ("deps", "動かすための部品をそろえる"),
    ("browser", "問い合わせフォームに送るためのブラウザを入れる"),
    ("init", "データの置き場所を用意する"),
];

#[derive(Clone, Serialize, Debug, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Event {
    Step { id: String },
    Line { text: String },
    Done,
    Failed { message: String },
}

/// 配布物の中のパスから、前に付いたフォルダ（`salesai-<版>/`）を外す。危ないパスなら None。
pub fn strip_prefix(name: &str) -> Option<PathBuf> {
    let path = Path::new(name);
    if path
        .components()
        .any(|c| !matches!(c, Component::Normal(_)))
    {
        return None;
    }
    let mut parts = path.components();
    parts.next()?; // salesai-<版>/
    let rest: PathBuf = parts.collect();
    if rest.as_os_str().is_empty() {
        return None;
    }
    if rest
        .components()
        .any(|c| !matches!(c, Component::Normal(_)))
    {
        return None;
    }
    Some(rest)
}

fn is_protected(rel: &Path) -> bool {
    match rel.components().next() {
        Some(Component::Normal(first)) => PROTECTED.iter().any(|p| first == *p),
        _ => false,
    }
}

/// 配布物（ZIP）を作業フォルダに展開する。利用者の場所には書かない。入れたファイルの一覧を返す。
pub fn extract(zip_path: &Path, ws: &Path) -> Result<Vec<String>, String> {
    let file = fs::File::open(zip_path)
        .map_err(|e| format!("営業AI のファイルを開けませんでした: {e}"))?;
    let mut archive = zip::ZipArchive::new(file)
        .map_err(|e| format!("営業AI のファイルを読めませんでした: {e}"))?;
    // 先に全体を確かめてから書く（途中で危ないパスに気づいて半端に残らないように）
    for i in 0..archive.len() {
        let entry = archive.by_index(i).map_err(|e| e.to_string())?;
        if !entry.is_dir() && strip_prefix(entry.name()).is_none() {
            return Err(format!(
                "営業AI のファイルに危ない場所の指定があります: {}",
                entry.name()
            ));
        }
    }
    fs::create_dir_all(ws).map_err(|e| format!("作業フォルダを作れませんでした: {e}"))?;
    let mut installed = Vec::new();
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e| e.to_string())?;
        if entry.is_dir() {
            continue;
        }
        let Some(rel) = strip_prefix(entry.name()) else {
            continue;
        };
        if is_protected(&rel) {
            continue;
        }
        let dest = ws.join(&rel);
        if let Some(parent) = dest.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let mut data = Vec::new();
        entry.read_to_end(&mut data).map_err(|e| e.to_string())?;
        fs::write(&dest, &data)
            .map_err(|e| format!("{} を書けませんでした: {e}", rel.display()))?;
        #[cfg(unix)]
        if let Some(mode) = entry.unix_mode() {
            use std::os::unix::fs::PermissionsExt;
            if mode & 0o111 != 0 {
                let _ = fs::set_permissions(&dest, fs::Permissions::from_mode(0o755));
            }
        }
        installed.push(rel.to_string_lossy().replace('\\', "/"));
    }
    installed.sort();
    Ok(installed)
}

fn installed_record(ws: &Path) -> Option<serde_json::Value> {
    let text = fs::read_to_string(ws.join(".tools").join("installed-files.json")).ok()?;
    serde_json::from_str(&text).ok()
}

/// 作業フォルダに入っている本体の版（`.tools/installed-files.json`。夜の自動更新も同じものを書く）。
pub fn installed_version(ws: &Path) -> Option<String> {
    installed_record(ws)?
        .get("version")?
        .as_str()
        .map(str::to_owned)
}

fn installed_files(ws: &Path) -> Vec<String> {
    installed_record(ws)
        .and_then(|v| v.get("files").cloned())
        .and_then(|f| serde_json::from_value::<Vec<String>>(f).ok())
        .unwrap_or_default()
}

/// 「1.2.3」を比べられる形にする。読めなければ None。
pub fn parse_version(v: &str) -> Option<(u64, u64, u64)> {
    let mut it = v.trim().trim_start_matches('v').split('.');
    let a = it.next()?.parse().ok()?;
    let b = it.next()?.parse().ok()?;
    let c = it.next().unwrap_or("0").parse().ok()?;
    Some((a, b, c))
}

/// アプリに入っている本体が、作業フォルダのものより新しいか（アプリを更新したあと）。
/// 夜の自動更新で作業フォルダのほうが新しくなっていれば、古いもので上書きしない。
pub fn update_needed(bundle: &Path, ws: &Path) -> bool {
    let Some(new) = version_of(bundle).as_deref().and_then(parse_version) else {
        return false;
    };
    match installed_version(ws).as_deref().and_then(parse_version) {
        Some(old) => new > old,
        None => true,
    }
}

/// 前の版にあって新しい版にないファイルを消す（利用者の場所と、おかしなパスには触れない）。
fn remove_stale(ws: &Path, old: &[String], new: &[String]) -> usize {
    let keep: std::collections::HashSet<&String> = new.iter().collect();
    let mut removed = 0;
    for rel in old.iter().filter(|r| !keep.contains(r)) {
        let path = Path::new(rel);
        if path
            .components()
            .any(|c| !matches!(c, Component::Normal(_)))
            || is_protected(path)
        {
            continue;
        }
        if fs::remove_file(ws.join(path)).is_ok() {
            removed += 1;
        }
    }
    removed
}

/// 入れたファイルの一覧を残す（更新で、新しい版にないファイルを消すのに使う）。
pub fn write_installed(ws: &Path, version: &str, files: &[String]) -> io::Result<()> {
    let dir = ws.join(".tools");
    fs::create_dir_all(&dir)?;
    let body = serde_json::json!({ "version": version, "files": files });
    fs::write(
        dir.join("installed-files.json"),
        serde_json::to_string_pretty(&body)?,
    )
}

/// 配布物のファイル名（salesai-<版>.zip）から版を取り出す。
pub fn version_of(zip_path: &Path) -> Option<String> {
    let name = zip_path.file_name()?.to_str()?;
    name.strip_prefix("salesai-")?
        .strip_suffix(".zip")
        .map(str::to_owned)
}

/// 同梱の配布物を探す。環境変数 SALESAI_RELEASE_ZIP があればそれを使う（開発と試験用）。
pub fn find_bundle(resource_dir: Option<&Path>) -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("SALESAI_RELEASE_ZIP") {
        return Some(PathBuf::from(p));
    }
    let dir = resource_dir?.join("resources");
    let mut found: Vec<PathBuf> = fs::read_dir(dir)
        .ok()?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| version_of(p).as_deref().and_then(parse_version).is_some())
        .collect();
    // 版の数で比べる（名前の順だと 0.2.10 が 0.2.9 より前になる）
    found.sort_by_key(|p| version_of(p).as_deref().and_then(parse_version));
    found.pop()
}

/// 導入スクリプトの出力の1行から、手順の目印を読む。
pub fn parse_step(line: &str) -> Option<&str> {
    line.trim().strip_prefix("[[step:")?.strip_suffix("]]")
}

/// 作業フォルダの導入スクリプトを動かすコマンド。
pub fn install_command(ws: &Path) -> Command {
    let mut cmd = if cfg!(windows) {
        let mut c = Command::new("powershell");
        c.args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]);
        c.arg(ws.join("scripts").join("install.ps1"));
        c
    } else {
        let mut c = Command::new("sh");
        c.arg(ws.join("scripts").join("install.sh"));
        c
    };
    cmd.current_dir(ws)
        .env("SALESAI_ROOT", ws)
        .env("SALESAI_HOME", ws)
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

/// 初回の準備を最後まで行う。進み具合は `emit` で知らせる。
pub fn run(bundle: &Path, ws: &Path, emit: &(dyn Fn(Event) + Sync)) -> Result<(), String> {
    emit(Event::Step {
        id: "extract".into(),
    });
    let old_files = installed_files(ws);
    let files = extract(bundle, ws)?;
    remove_stale(ws, &old_files, &files);
    let version = version_of(bundle).unwrap_or_default();
    write_installed(ws, &version, &files)
        .map_err(|e| format!("置いたファイルの記録を書けませんでした: {e}"))?;
    emit(Event::Line {
        text: format!("{} 個のファイルを置きました", files.len()),
    });

    let mut child = install_command(ws)
        .spawn()
        .map_err(|e| format!("準備を始められませんでした: {e}"))?;
    let stderr = child.stderr.take();
    let stdout = child.stdout.take();
    std::thread::scope(|s| {
        if let Some(err) = stderr {
            s.spawn(move || {
                for line in BufReader::new(err).lines().map_while(Result::ok) {
                    emit(Event::Line { text: line });
                }
            });
        }
        if let Some(out) = stdout {
            for line in BufReader::new(out).lines().map_while(Result::ok) {
                match parse_step(&line) {
                    Some(id) => emit(Event::Step { id: id.to_owned() }),
                    None => emit(Event::Line { text: line }),
                }
            }
        }
    });
    let status = child.wait().map_err(|e| e.to_string())?;
    if !status.success() {
        return Err("準備の途中で止まりました。インターネットにつながっているか確かめて、もう一度試してください。続くときは、下の「詳しい記録」を開発者に送ってください".into());
    }
    if !crate::workspace::is_ready(ws) {
        return Err(
            "準備は終わりましたが、必要なファイルがそろっていません。もう一度試してください".into(),
        );
    }
    emit(Event::Done);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn make_zip(path: &Path, files: &[(&str, &str, u32)]) {
        let file = fs::File::create(path).unwrap();
        let mut z = zip::ZipWriter::new(file);
        for (name, body, mode) in files {
            let opts = zip::write::SimpleFileOptions::default().unix_permissions(*mode);
            z.start_file(*name, opts).unwrap();
            z.write_all(body.as_bytes()).unwrap();
        }
        z.finish().unwrap();
    }

    #[test]
    fn strips_prefix_and_rejects_unsafe_paths() {
        assert_eq!(
            strip_prefix("salesai-0.2.0/src/a.py"),
            Some(PathBuf::from("src/a.py"))
        );
        assert_eq!(strip_prefix("salesai-0.2.0/"), None);
        assert_eq!(strip_prefix("salesai-0.2.0/../evil"), None);
        assert_eq!(strip_prefix("/abs"), None);
    }

    #[test]
    fn update_is_needed_only_when_the_app_is_newer() {
        let dir = tempfile::tempdir().unwrap();
        let ws = dir.path().join("ws");
        let bundle = dir.path().join("salesai-0.2.3.zip");
        assert!(update_needed(&bundle, &ws)); // 記録がない（前の仕組みで入れた）
        write_installed(&ws, "0.2.2", &[]).unwrap();
        assert!(update_needed(&bundle, &ws));
        write_installed(&ws, "0.2.3", &[]).unwrap();
        assert!(!update_needed(&bundle, &ws));
        write_installed(&ws, "0.2.10", &[]).unwrap(); // 夜の自動更新で、もっと新しい
        assert!(!update_needed(&bundle, &ws));
        assert_eq!(parse_version("v1.2"), Some((1, 2, 0)));
        assert_eq!(parse_version("x"), None);
        assert_eq!(installed_version(&ws).as_deref(), Some("0.2.10"));
    }

    #[test]
    fn stale_files_are_removed_but_not_user_places() {
        let dir = tempfile::tempdir().unwrap();
        let ws = dir.path();
        for rel in ["src/old.py", "src/keep.py", "data/salesai.db"] {
            let p = ws.join(rel);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(&p, "x").unwrap();
        }
        let old = vec![
            "src/old.py".to_string(),
            "src/keep.py".to_string(),
            "data/salesai.db".to_string(),
            "../outside.txt".to_string(),
        ];
        let removed = remove_stale(ws, &old, &["src/keep.py".to_string()]);
        assert_eq!(removed, 1);
        assert!(!ws.join("src/old.py").exists() && ws.join("src/keep.py").exists());
        assert!(ws.join("data/salesai.db").exists());
    }

    #[test]
    fn extracts_program_but_not_user_places() {
        let dir = tempfile::tempdir().unwrap();
        let zip_path = dir.path().join("salesai-0.2.0.zip");
        make_zip(
            &zip_path,
            &[
                ("salesai-0.2.0/pyproject.toml", "[project]", 0o644),
                ("salesai-0.2.0/salesai", "#!/bin/sh", 0o755),
                ("salesai-0.2.0/data/.gitkeep", "", 0o644),
                ("salesai-0.2.0/profile/x.md", "上書きしない", 0o644),
            ],
        );
        let ws = dir.path().join("営業AI");
        fs::create_dir_all(ws.join("profile")).unwrap();
        fs::write(ws.join("profile").join("x.md"), "利用者の内容").unwrap();
        let files = extract(&zip_path, &ws).unwrap();
        assert_eq!(
            files,
            vec!["pyproject.toml".to_string(), "salesai".to_string()]
        );
        assert_eq!(
            fs::read_to_string(ws.join("profile").join("x.md")).unwrap(),
            "利用者の内容"
        );
        assert!(!ws.join("data").join(".gitkeep").exists());
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(ws.join("salesai"))
                .unwrap()
                .permissions()
                .mode();
            assert_eq!(mode & 0o111, 0o111);
        }
        write_installed(&ws, &version_of(&zip_path).unwrap(), &files).unwrap();
        let listed = fs::read_to_string(ws.join(".tools").join("installed-files.json")).unwrap();
        assert!(listed.contains("\"0.2.0\"") && listed.contains("pyproject.toml"));
    }

    #[test]
    fn unsafe_bundle_writes_nothing() {
        let dir = tempfile::tempdir().unwrap();
        let zip_path = dir.path().join("salesai-0.2.0.zip");
        make_zip(
            &zip_path,
            &[
                ("salesai-0.2.0/ok.txt", "x", 0o644),
                ("salesai-0.2.0/../evil.txt", "x", 0o644),
            ],
        );
        let ws = dir.path().join("ws");
        assert!(extract(&zip_path, &ws).unwrap_err().contains("危ない場所"));
        assert!(!ws.exists());
    }

    #[test]
    fn finds_bundle_and_reads_markers() {
        let dir = tempfile::tempdir().unwrap();
        let res = dir.path().join("resources");
        fs::create_dir_all(&res).unwrap();
        fs::write(res.join("salesai-0.1.0.zip"), "").unwrap();
        fs::write(res.join("salesai-0.1.0.zip.sha256"), "").unwrap();
        if std::env::var_os("SALESAI_RELEASE_ZIP").is_none() {
            assert_eq!(
                find_bundle(Some(dir.path())),
                Some(res.join("salesai-0.1.0.zip"))
            );
            // 版の数で比べる（名前の順ではない）
            fs::write(res.join("salesai-0.1.9.zip"), "").unwrap();
            fs::write(res.join("salesai-0.1.10.zip"), "").unwrap();
            assert_eq!(
                find_bundle(Some(dir.path())),
                Some(res.join("salesai-0.1.10.zip"))
            );
        }
        assert_eq!(
            version_of(Path::new("salesai-1.2.3.zip")).as_deref(),
            Some("1.2.3")
        );
        assert_eq!(parse_step("[[step:deps]]\n"), Some("deps"));
        assert_eq!(parse_step("Resolved 40 packages"), None);
        assert!(STEPS.iter().any(|(id, _)| *id == "browser"));
    }

    #[cfg(unix)]
    #[test]
    fn run_reports_steps_and_failure() {
        use std::sync::Mutex;
        let dir = tempfile::tempdir().unwrap();
        let zip_path = dir.path().join("salesai-0.3.0.zip");
        let script = "echo '[[step:uv]]'\necho hello\necho oops 1>&2\nexit 3\n";
        make_zip(
            &zip_path,
            &[("salesai-0.3.0/scripts/install.sh", script, 0o755)],
        );
        let ws = dir.path().join("ws");
        let events = Mutex::new(Vec::new());
        let err = run(&zip_path, &ws, &|e| events.lock().unwrap().push(e)).unwrap_err();
        assert!(err.contains("止まりました"));
        let got = events.into_inner().unwrap();
        assert_eq!(
            got[0],
            Event::Step {
                id: "extract".into()
            }
        );
        assert!(got.contains(&Event::Step { id: "uv".into() }));
        assert!(got.contains(&Event::Line {
            text: "hello".into()
        }));
        assert!(got.contains(&Event::Line {
            text: "oops".into()
        }));
        assert!(!got.contains(&Event::Done));
    }
}

/// 本物の配布物で準備を最後まで通す（ネットワークが要るので、普段は動かさない）。
/// SALESAI_E2E_ZIP=<配布物> SALESAI_E2E_WS=<空のフォルダ> cargo test -- --ignored real_setup
#[cfg(test)]
mod e2e {
    use super::*;

    #[test]
    #[ignore]
    fn real_setup() {
        let zip = PathBuf::from(std::env::var_os("SALESAI_E2E_ZIP").expect("SALESAI_E2E_ZIP"));
        let ws = PathBuf::from(std::env::var_os("SALESAI_E2E_WS").expect("SALESAI_E2E_WS"));
        let seen = std::sync::Mutex::new(Vec::new());
        let result = run(&zip, &ws, &|e| {
            if let Event::Step { id } = &e {
                println!("== {id}");
                seen.lock().unwrap().push(id.clone());
            }
            if let Event::Line { text } = &e {
                println!("{text}");
            }
        });
        assert!(result.is_ok(), "{result:?}");
        let ids = seen.into_inner().unwrap();
        for (id, _) in STEPS {
            assert!(ids.iter().any(|s| s == id), "{id} がない: {ids:?}");
        }
        assert!(crate::workspace::is_ready(&ws));
    }
}
