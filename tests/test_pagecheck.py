"""メールアドレスの掲載ページの確認（登録時）。"""

from __future__ import annotations

import http.server
import json
import socketserver
import sqlite3
import threading
from collections.abc import Iterator

import pytest

from salesai import cli, leads, pagecheck
from salesai.errors import ValidationError
from salesai.paths import Paths

pytestmark = pytest.mark.real_pagecheck

PAGES = {
    "/contact": "<html><body><p>お問い合わせ: <a href='mailto:info@a.example.jp'>"
    "info@a.example.jp</a></p></body></html>",
    "/obfuscated": "<p>メール：info［at］a.example.jp</p>",
    "/image": "<p>メールアドレスは画像です <img src='mail.png'></p>",
    "/refuse": "<p>info@a.example.jp</p><p>※広告・宣伝メールの送信はお断りいたします。</p>",
    "/sjis": "<meta charset='shift_jis'><p>連絡先 info@a.example.jp</p>",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = PAGES.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        enc = "shift_jis" if self.path == "/sjis" else "utf-8"
        data = body.encode(enc)
        self.send_response(200)
        ctype = "text/html" if enc == "shift_jis" else "text/html; charset=utf-8"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_real_fetch_finds_address(site: str) -> None:
    assert pagecheck.check(f"{site}/contact", "info@a.example.jp").ok
    assert pagecheck.check(f"{site}/sjis", "info@a.example.jp").ok
    assert pagecheck.check(f"{site}/obfuscated", "INFO@a.example.jp").ok


def test_address_must_be_on_the_page(site: str) -> None:
    r = pagecheck.check(f"{site}/image", "info@a.example.jp")
    assert not r.ok and "見つかりません" in r.reason
    r = pagecheck.check(f"{site}/missing", "info@a.example.jp")
    assert not r.ok and "読み込めません" in r.reason
    r = pagecheck.check("ftp://a.example.jp/x", "info@a.example.jp")
    assert not r.ok


def test_refusal_notice_on_the_page(site: str) -> None:
    r = pagecheck.check(f"{site}/refuse", "info@a.example.jp")
    assert not r.ok and "お断り" in r.refusal


@pytest.mark.parametrize(
    "notice",
    [
        "未承諾広告メールの送信を禁じます",
        "営業目的でのメール送信はご遠慮ください",
        "特定電子メールの受信を拒否します",
        "セールスのご連絡はお断りしております",
    ],
)
def test_refusal_phrases(notice: str) -> None:
    page = f"<p>info@a.example.jp</p><p>{notice}</p>"
    r = pagecheck.check("https://a.example.jp/c", "info@a.example.jp", fetcher=lambda u: page)
    assert r.refusal


def test_scripts_and_styles_are_ignored() -> None:
    page = "<script>var m='info@a.example.jp'</script><p>連絡はフォームから</p>"
    r = pagecheck.check("https://a.example.jp/c", "info@a.example.jp", fetcher=lambda u: page)
    assert not r.ok


# ---- リードの登録との結合 --------------------------------------------------------------


def _obj(site: str, path: str) -> dict[str, object]:
    return {
        "company": "A",
        "url": site,
        "source_url": f"{site}/contact",
        "email": "info@a.example.jp",
        "email_source_url": f"{site}{path}",
        "business": "トレーナー養成",
    }


def test_add_lead_verifies_the_page(conn: sqlite3.Connection, site: str) -> None:
    ok = leads.add_lead(conn, leads.parse_input(_obj(site, "/contact")))
    assert ok["eligibility"] == "ok" and ok["email"] == "info@a.example.jp"
    with pytest.raises(ValidationError) as e:
        leads.add_lead(conn, leads.parse_input(_obj(site, "/image")))
    assert e.value.code == "email_not_verified"


def test_refusal_registers_as_no_solicit(conn: sqlite3.Connection, site: str) -> None:
    lead = leads.add_lead(conn, leads.parse_input(_obj(site, "/refuse")))
    assert lead["eligibility"] == "no_solicit" and "お断り" in lead["eligibility_evidence"]


def test_update_lead_verifies_new_address(conn: sqlite3.Connection, site: str) -> None:
    obj = _obj(site, "/contact")
    obj["email"] = None
    lead = leads.add_lead(conn, leads.parse_input(obj))
    with pytest.raises(ValidationError):
        leads.update_lead(
            conn,
            int(lead["id"]),
            {"email": "info@a.example.jp", "email_source_url": f"{site}/image"},
        )
    out = leads.update_lead(
        conn, int(lead["id"]), {"email": "info@a.example.jp", "email_source_url": f"{site}/refuse"}
    )
    assert out["eligibility"] == "no_solicit"


def test_cli_batch_saves_nothing_if_one_page_fails(
    home: Paths, site: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init", "--json"]) == 0
    capsys.readouterr()
    good = _obj(site, "/contact")
    bad = {**_obj(site, "/image"), "company": "B"}
    code = cli.main(["lead", "add", "--data", json.dumps([good, bad]), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["error"]["code"] == "email_not_verified"
    assert out["error"]["details"][0]["index"] == 1
    assert cli.main(["lead", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["leads"] == []
