//! 管理画面（`salesai ui`）を裏で動かす。127.0.0.1 だけで待ち受ける（NFR-02）。

use std::io;
use std::net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

/// 空いているポートを OS に選ばせる。
pub fn free_port() -> io::Result<u16> {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
    Ok(listener.local_addr()?.port())
}

/// 管理画面の URL。
pub fn url(port: u16) -> String {
    format!("http://127.0.0.1:{port}/")
}

/// 作業フォルダの入口（salesai / salesai.cmd）で salesai コマンドを動かす（Git も PATH の変更も要らない）。
pub fn salesai(ws: &Path) -> Command {
    let entry = crate::workspace::entry(ws);
    let mut cmd = if cfg!(windows) {
        let mut c = Command::new("cmd");
        c.arg("/C").arg(entry);
        c
    } else {
        let mut c = Command::new("sh");
        c.arg(entry);
        c
    };
    cmd.current_dir(ws)
        .env("SALESAI_HOME", ws)
        .stdin(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

/// `salesai ui` を動かすコマンド。
pub fn command(ws: &Path, port: u16) -> Command {
    let mut cmd = salesai(ws);
    cmd.args(["ui", "--no-browser", "--port", &port.to_string()])
        .current_dir(ws)
        .env("SALESAI_HOME", ws)
        .env("SALESAI_APP", "1")
        // アプリが落ちたときに、管理画面も自分で止まるように（salesai ui が見張る）
        .env("SALESAI_APP_PID", std::process::id().to_string())
        .stdin(Stdio::null());
    cmd
}

/// 待ち受けが始まるまで待つ。
pub fn wait_ready(port: u16, timeout: Duration) -> bool {
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let start = Instant::now();
    while start.elapsed() < timeout {
        if TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
    false
}

/// 管理画面から JSON を受け取る（127.0.0.1 だけ。外への通信はしない）。
pub fn get_json(port: u16, path: &str) -> Option<serde_json::Value> {
    use std::io::{Read, Write};
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_secs(2)).ok()?;
    stream
        .set_read_timeout(Some(Duration::from_secs(10)))
        .ok()?;
    stream
        .set_write_timeout(Some(Duration::from_secs(5)))
        .ok()?;
    write!(
        stream,
        "GET {path} HTTP/1.0\r\nHost: 127.0.0.1\r\nAccept: application/json\r\n\r\n"
    )
    .ok()?;
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).ok()?;
    parse_json_response(&raw)
}

/// HTTP の応答から、200 のときの本文の JSON を取り出す。
pub fn parse_json_response(raw: &[u8]) -> Option<serde_json::Value> {
    let text = std::str::from_utf8(raw).ok()?;
    let (head, body) = text.split_once("\r\n\r\n")?;
    let status = head.lines().next()?;
    if status.split_whitespace().nth(1)? != "200" {
        return None;
    }
    serde_json::from_str(body).ok()
}

/// 動いている管理画面。止めるときは子のプロセスごと止める。
pub struct Server {
    child: Child,
    pub port: u16,
}

impl Server {
    pub fn start(ws: &Path) -> io::Result<Server> {
        let port = free_port()?;
        let mut cmd = command(ws, port);
        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0);
        }
        let child = cmd.spawn()?;
        Ok(Server { child, port })
    }

    pub fn stop(&mut self) {
        let pid = self.child.id().to_string();
        if cfg!(windows) {
            let _ = Command::new("taskkill")
                .args(["/PID", &pid, "/T", "/F"])
                .status();
        } else {
            let _ = Command::new("kill")
                .args(["-TERM", &format!("-{pid}")])
                .status();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_json_only_from_ok_responses() {
        let ok = b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n\r\n{\"busy\":false}";
        assert_eq!(parse_json_response(ok).unwrap()["busy"], false);
        let ng = b"HTTP/1.1 400 Bad Request\r\n\r\n{\"busy\":false}";
        assert!(parse_json_response(ng).is_none());
        assert!(parse_json_response(b"garbage").is_none());
    }

    #[test]
    fn free_port_is_usable() {
        let port = free_port().unwrap();
        assert!(port > 0);
        assert_eq!(url(port), format!("http://127.0.0.1:{port}/"));
    }

    #[test]
    fn waits_until_listening() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        assert!(wait_ready(port, Duration::from_secs(2)));
        drop(listener);
        let closed = free_port().unwrap();
        assert!(!wait_ready(closed, Duration::from_millis(500)));
    }

    #[test]
    fn command_runs_ui_in_workspace() {
        let ws = Path::new("/tmp/ws");
        let cmd = command(ws, 8123);
        let args: Vec<String> = cmd
            .get_args()
            .map(|a| a.to_string_lossy().into_owned())
            .collect();
        assert!(args.ends_with(&[
            "ui".to_string(),
            "--no-browser".to_string(),
            "--port".to_string(),
            "8123".to_string()
        ]));
        assert_eq!(cmd.get_current_dir(), Some(ws));
        let envs: Vec<_> = cmd.get_envs().collect();
        assert!(envs.iter().any(|(k, v)| *k == "SALESAI_APP" && v.is_some()));
    }
}
