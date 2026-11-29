//! 窓の中で開いてよい場所。それ以外（メールサービスや AI ツールの案内など）は、いつものブラウザで開く。

/// アプリに同梱した画面か、このアプリが動かしている管理画面なら true。
pub fn is_internal(url: &str, port: Option<u16>) -> bool {
    if url.starts_with("tauri://") || url.starts_with("http://tauri.localhost") {
        return true;
    }
    if url == "about:blank" {
        return true;
    }
    match port {
        Some(p) => {
            let base = format!("http://127.0.0.1:{p}");
            url == base
                || url.starts_with(&format!("{base}/"))
                || url.starts_with(&format!("{base}?"))
        }
        None => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bundled_pages_and_own_server_stay_inside() {
        assert!(is_internal("tauri://localhost/index.html", None));
        assert!(is_internal("http://tauri.localhost/index.html", None));
        assert!(is_internal("http://127.0.0.1:8123/", Some(8123)));
        assert!(is_internal("http://127.0.0.1:8123/queue?x=1", Some(8123)));
        assert!(is_internal("http://127.0.0.1:8123", Some(8123)));
    }

    #[test]
    fn everything_else_goes_to_the_browser() {
        assert!(!is_internal(
            "https://myaccount.google.com/apppasswords",
            Some(8123)
        ));
        assert!(!is_internal("http://127.0.0.1:9999/", Some(8123)));
        assert!(!is_internal("http://127.0.0.1:81234/", Some(8123)));
        assert!(!is_internal("http://127.0.0.1:8123/", None));
        assert!(!is_internal("http://localhost:8123/", Some(8123)));
    }
}
