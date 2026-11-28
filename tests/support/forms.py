"""テスト用の問い合わせフォーム（イシュー #31）。

5種類をローカルで起動できる:
  /normal       通常のフォーム（送信すると完了画面）
  /confirm      確認画面があるフォーム（確認画面で「送信する」を押すと完了）
  /captcha      CAPTCHA があるフォーム
  /nosales      「営業お断り」の表示があるフォーム
  /limit        本文の文字数制限（200文字）があるフォーム
送信された内容は submissions で確かめられる。
"""

from __future__ import annotations

import html
import http.server
import socketserver
import threading
from urllib.parse import parse_qs

_FIELDS = """
  <label>会社名 <input id="company" name="company"></label>
  <label>お名前 <input id="name" name="name" required></label>
  <label>メール <input id="email" name="email" type="email" required></label>
  <label>種別 <select id="kind" name="kind"><option value="">選択</option>
    <option value="other">その他</option>
    <option value="service">サービスについて</option></select></label>
  <label>本文 <textarea id="message" name="message" {limit}></textarea></label>
  <label><input id="agree" name="agree" type="checkbox" value="1">
    個人情報の取り扱いに同意する</label>
"""


def _page(body: str) -> bytes:
    return (
        "<!doctype html><html lang='ja'><head><meta charset='utf-8'><title>お問い合わせ</title>"
        f"</head><body>{body}</body></html>"
    ).encode()


def _form(action: str, extra: str = "", limit: str = "") -> bytes:
    return _page(
        f"<h1>お問い合わせ</h1>{extra}<form method='post' action='{action}'>"
        + _FIELDS.format(limit=limit)
        + "<button id='submit' type='submit'>送信内容を確認</button></form>"
    )


PAGES = {
    "/normal": lambda: _form("/normal/post"),
    "/confirm": lambda: _form("/confirm/check"),
    "/captcha": lambda: _form("/normal/post", "<div class='g-recaptcha' data-sitekey='x'></div>"),
    "/nosales": lambda: _form("/normal/post", "<p>※営業目的のお問い合わせはご遠慮ください。</p>"),
    "/limit": lambda: _form("/normal/post", "", "maxlength='200'"),
}


class _Handler(http.server.BaseHTTPRequestHandler):
    server: _Server

    def _send(self, body: bytes, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        page = PAGES.get(self.path)
        if page is None:
            self._send(_page("not found"), 404)
            return
        self._send(page())

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        data = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if self.path == "/confirm/check":
            hidden = "".join(
                f"<input type='hidden' name='{html.escape(k)}' value='{html.escape(v)}'>"
                for k, v in data.items()
            )
            self._send(
                _page(
                    "<h1>入力内容の確認</h1>"
                    f"<p>{html.escape(data.get('message', ''))}</p>"
                    f"<form method='post' action='/confirm/post'>{hidden}"
                    "<button id='send' type='submit'>送信する</button></form>"
                )
            )
            return
        if not data.get("name") or not data.get("email"):
            self._send(_page("<p class='error'>必須項目を入力してください</p>"), 400)
            return
        self.server.submissions.append({"path": self.path, **data})
        self._send(_page("<h1>送信完了</h1><p>お問い合わせありがとうございました。</p>"))

    def log_message(self, *args: object) -> None:
        pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    submissions: list[dict[str, str]]


class LocalForms:
    """with LocalForms() as site: site.url("/normal") のように使う。"""

    def __init__(self) -> None:
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.submissions = []
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def submissions(self) -> list[dict[str, str]]:
        return self._server.submissions

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}{path}"

    def __enter__(self) -> LocalForms:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
