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
