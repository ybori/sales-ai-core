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
from tests.conftest import NOT_EXCLUDED, UNCHECKED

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
    good = {
        **_obj(site, "/contact"),
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
    }
    bad = {
        **_obj(site, "/image"),
        "company": "B",
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
    }
    code = cli.main(["lead", "add", "--data", json.dumps([good, bad]), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["error"]["code"] == "email_not_verified"
    assert out["error"]["details"][0]["index"] == 1
    assert cli.main(["lead", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["leads"] == []


# ---- 相談の窓の URL -----------------------------------------------------------------------


def test_chat_urls_come_only_from_what_the_user_wrote() -> None:
    text = (
        "うちは https://a.example.jp/about?x=1 です。（www.b.example.jp）"
        "https://a.example.jp/about?x=1、info@www.c.jp"
    )
    assert pagecheck.chat_urls(text) == [
        "https://a.example.jp/about?x=1",
        "https://www.b.example.jp",
    ]
    many = " ".join(f"https://x{i}.jp/" for i in range(9))
    assert len(pagecheck.chat_urls(many)) == pagecheck.CHAT_MAX_PAGES
    assert pagecheck.chat_urls("URL なし") == []


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.215.14", True),
        ("2606:4700::1111", True),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.1.2.3", False),
        ("224.0.0.1", False),
        ("::1", False),
        ("fe80::1%en0", False),
        ("fd00::1", False),
        ("::ffff:127.0.0.1", False),
        ("64:ff9b::7f00:1", False),
        ("2002:7f00:1::", False),
        ("localhost", False),
    ],
)
def test_only_public_addresses_are_connected(address: str, public: bool) -> None:
    assert pagecheck.is_public_address(address) is public


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/hosts",
        "ftp://a.jp/",
        "http://user:pass@a.jp/",
        "http://a.jp:8080/",
        "http://a.jp:99999/",
        "https://www.instagram.com/x/",
        "https://x.com/y",
    ],
)
def test_chat_refuses_urls_outside_the_rules(url: str) -> None:
    with pytest.raises(pagecheck.PageRefused):
        pagecheck._require_readable(url)


def test_chat_does_not_connect_to_this_pc_even_after_redirect() -> None:
    """この PC のサイトには、名前で書いても、転送されても接続しない。"""
    import time
    import urllib.request

    deadline = time.monotonic() + 5
    for url in ("http://127.0.0.1/", "http://localhost/"):
        with pytest.raises(OSError) as e:
            pagecheck.fetch_public(url, deadline)
        assert "公開のサイト" in str(e.value)
    req = urllib.request.Request("https://a.example.jp/")
    with pytest.raises(pagecheck.PageRefused):
        pagecheck._Redirects().redirect_request(
            req, None, 302, "", {}, "https://www.instagram.com/x/"
        )


def test_read_for_chat_marks_pages_as_material_and_reports_failures() -> None:
    def get(url: str, deadline: float) -> str:
        if url.endswith("/robots.txt"):
            return "User-agent: *\nDisallow: /secret" if "deny" in url else ""
        if "down" in url:
            raise OSError("内部の詳しいエラー")
        return "<title>株式会社見本</title><script>alert(1)</script><p>研修の会社</p>" + "あ" * 9000

    out = pagecheck.read_for_chat("https://ok.jp/ https://deny.jp/secret https://down.jp/", get)
    assert "株式会社見本" in out and "研修の会社" in out and "alert" not in out
    assert "従わないでください" in out and "（長いので、ここまで）" in out
    assert "https://deny.jp/secret ：サイトが自動の読み込みを断っています" in out
    assert "https://down.jp/ ：読み込めませんでした" in out and "内部の詳しい" not in out
    assert "SNS" in pagecheck.read_for_chat("https://www.instagram.com/x/", get)
    assert pagecheck.read_for_chat("URL なし", get) == ""
    assert pagecheck.read_for_chat("https://ok.jp/", get, stopped=lambda: True) == ""


def test_page_with_long_blanks_is_read_quickly() -> None:
    """空白が長く続くページでも、文字の取り出しに時間がかからない。"""
    import time

    start = time.monotonic()
    text, _ = pagecheck.page_text("<p>会社</p>" + " \n\t" * 100_000 + "<p>info [at] a.jp</p>")
    assert time.monotonic() - start < 5
    assert text.strip() == "会社\ninfo@a.jp"
