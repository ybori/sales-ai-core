"""リスト収集の効率化：調べる前の重複確認・外した会社・候補の置き場・探し方の記録・下調べ・法人番号。"""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from salesai import collect, houjin, leads, pagecheck
from salesai.errors import SalesAIError, ValidationError
from salesai.paths import Paths
from tests.conftest import NOT_EXCLUDED, UNCHECKED

from .test_cli import run


def test_seen_reject_and_candidates(conn: sqlite3.Connection) -> None:
    leads.add_lead(
        conn,
        leads.parse_input(
            {"company": "A", "url": "https://a.example.jp/", "source_url": "https://a.example.jp/"}
        ),
    )
    collect.reject(conn, "https://www.b.example.jp/about", "連絡先なし", company="B")
    r = collect.add_candidates(
        conn,
        [
            {"url": "https://c.example.jp/", "company": "C", "source_list": "会員名簿"},
            {"url": "https://a.example.jp/top"},  # 登録済み → 飛ばす
            {"url": "https://b.example.jp/"},  # 外した → 飛ばす
        ],
    )
    assert r == {"added": 1, "skipped": 2}
    states = collect.seen(conn, ["a.example.jp", "b.example.jp", "c.example.jp", "d.example.jp"])
    assert {d: v["state"] for d, v in states.items()} == {
        "a.example.jp": "lead",
        "b.example.jp": "rejected",
        "c.example.jp": "candidate",
        "d.example.jp": "new",
    }
    assert states["b.example.jp"]["detail"] == "連絡先なし"
    assert [c["domain"] for c in collect.list_candidates(conn)] == ["c.example.jp"]
    # 候補から登録すると「確かめた」になり、候補の一覧から消える
    leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "C",
                "url": "https://c.example.jp/",
                "source_url": "https://c.example.jp/",
                "source_kind": "list",
                "source_list": "会員名簿",
            }
        ),
    )
    assert collect.list_candidates(conn) == []
    # 外した会社でも、あとで登録すれば「外した」の記録は消える
    leads.add_lead(
        conn,
        leads.parse_input(
            {"company": "B", "url": "https://b.example.jp/", "source_url": "https://b.example.jp/"}
        ),
    )
    assert collect.seen(conn, ["b.example.jp"])["b.example.jp"]["state"] == "lead"
    with pytest.raises(ValidationError):
        collect.reject(conn, "https://e.example.jp/", " ")
    with pytest.raises(ValidationError):
        leads.parse_input({"company": "X", "url": "https://x.jp/", "source_kind": "magic"})


def test_searches_and_by_source(conn: sqlite3.Connection) -> None:
    collect.log_search(conn, "会員名簿", "list", 5)
    collect.log_search(conn, "会員名簿", "list", 2)
    collect.log_search(conn, "東京 研修 会社", "search", 1)
    for i, ev in enumerate(("want", "no", None)):
        lead = leads.add_lead(
            conn,
            leads.parse_input(
                {
                    "company": f"L{i}",
                    "url": f"https://l{i}.example.jp/",
                    "source_url": f"https://l{i}.example.jp/",
                    "source_kind": "list",
                    "source_list": "会員名簿",
                }
            ),
        )
        if ev:
            leads.set_client_eval(conn, int(lead["id"]), ev, "", actor="client")
    rows = {r["query"]: r for r in collect.searches(conn)}
    assert rows["会員名簿"]["times"] == 2 and rows["会員名簿"]["found"] == 7
    assert rows["会員名簿"]["leads"] == 3 and rows["会員名簿"]["want"] == 1
    assert rows["東京 研修 会社"]["leads"] == 0
    src = collect.by_source(conn)
    assert src[0]["source_list"] == "会員名簿" and src[0]["want_rate"] == 0.5
    with pytest.raises(ValidationError):
        collect.log_search(conn, "", "search", 0)


def test_cli_collect_commands(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    code, out = run(capsys, "lead", "seen", "--domains", "https://x.example.jp/,y.example.jp")
    assert code == 0 and out["data"]["new"] == ["x.example.jp", "y.example.jp"]
    code, out = run(
        capsys, "lead", "reject", "--data", json.dumps({"url": "x.example.jp", "reason": "地域外"})
    )
    assert code == 0 and out["command"] == "lead reject"
    code, out = run(
        capsys,
        "lead",
        "candidates",
        "add",
        "--data",
        json.dumps([{"url": "https://y.example.jp/"}, {"url": "https://x.example.jp/"}]),
    )
    assert code == 0 and out["command"] == "lead candidates add"
    assert out["data"] == {"added": 1, "skipped": 1}
    code, out = run(capsys, "lead", "candidates", "list")
    assert [c["domain"] for c in out["data"]["candidates"]] == ["y.example.jp"]
    code, out = run(
        capsys, "lead", "searches", "add", "--query", "会員名簿", "--kind", "list", "--found", "1"
    )
    assert code == 0
    code, out = run(capsys, "lead", "searches", "list")
    assert out["data"]["searches"][0]["query"] == "会員名簿"
    code, out = run(capsys, "report", "--by", "source")
    assert code == 0 and out["data"]["by"] == "source"


def test_out_of_region_and_missing_instagram_are_recorded(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    """地域外・Instagram なしで登録できなかった会社は「外した」と残り、次から調べ直さない。"""
    run(capsys, "init")
    path = home.strategy / "targeting.md"
    text = path.read_text("utf-8").replace("## 地域\n", "## 地域\n- 対象の都道府県: 東京都\n", 1)
    path.write_text(text, "utf-8")
    base = {"company": "A", "url": "https://a.example.jp", "source_url": "https://a.example.jp/"}
    code, _ = run(capsys, "lead", "add", "--data", json.dumps({**base, "region": "大阪府"}))
    assert code == 2
    # 所在地が分からないだけなら「外した」にはしない（確かめ直せばよい）
    other = {"company": "B", "url": "https://b.example.jp", "source_url": "https://b.example.jp/"}
    run(capsys, "lead", "add", "--data", json.dumps(other))
    code, out = run(capsys, "lead", "seen", "--domains", "a.example.jp", "b.example.jp")
    assert out["data"]["domains"]["a.example.jp"] == {"state": "rejected", "detail": "地域外"}
    assert out["data"]["domains"]["b.example.jp"]["state"] == "new"

    # Instagram 必須：instagram_url がなければ登録しない
    path.write_text(text.replace("- Instagram: 問わない", "- Instagram: 必須"), "utf-8")
    c = {"company": "C", "url": "https://c.example.jp", "source_url": "https://c.example.jp/"}
    code, out = run(capsys, "lead", "add", "--data", json.dumps({**c, "region": "東京都"}))
    assert code == 2
    assert out["error"]["details"][0]["error"]["code"] == "instagram_required"
    code, out = run(capsys, "lead", "seen", "--domains", "c.example.jp")
    assert out["data"]["domains"]["c.example.jp"]["detail"] == "Instagram なし"
    ok = {
        **c,
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
        "region": "東京都",
        "instagram_url": "https://www.instagram.com/c_school/",
    }
    code, out = run(capsys, "lead", "add", "--data", json.dumps(ok))
    assert code == 0, out


SITE = {
    "https://shop.example.jp/robots.txt": "User-agent: *\nDisallow: /private/\n",
    "https://shop.example.jp/": (
        '<html><body><a href="/company/">会社概要</a> <a href="/contact">お問い合わせ</a>'
        ' <a href="/law">特定商取引法に基づく表記</a> <a href="https://other.example.com/">外部</a>'
        ' <a href="https://www.instagram.com/shop_jp/?hl=ja">Instagram</a>'
        ' <a href="https://x.com/shop_jp">X</a></body></html>'
    ),
    "https://shop.example.jp/company/": "<p>所在地 東京都渋谷区神南1-1</p>",
    "https://shop.example.jp/contact": (
        '<form><textarea name="body"></textarea><div class="g-recaptcha"></div></form>'
        "<p>営業・セールスのご連絡はお断りしております。</p>"
    ),
    "https://shop.example.jp/law": "<p>メール: info&#64;shop.example.jp / logo@2x.png</p>",
}


def test_precheck_reads_the_usual_pages_only() -> None:
    calls: list[str] = []
    waits: list[float] = []

    def fetcher(url: str) -> str:
        calls.append(url)
        if url not in SITE:
            raise OSError("404")
        return SITE[url]

    r = pagecheck.precheck("https://shop.example.jp/", fetcher=fetcher, sleep=waits.append)
    assert "https://other.example.com/" not in calls  # 他のサイトは読まない
    assert not any("instagram.com" in c for c in calls)  # Instagram は読まない（リンクだけ拾う）
    assert len(r["pages"]) == 4 and len(waits) == 3  # 間をあけて読む
    assert r["emails"] == [
        {"email": "info@shop.example.jp", "url": "https://shop.example.jp/law", "same_site": True}
    ]
    assert r["prefectures"] == ["東京都"]
    assert r["forms"] == [{"url": "https://shop.example.jp/contact", "captcha": True}]
    assert r["refusals"] and r["refusals"][0]["url"] == "https://shop.example.jp/contact"
    sns = r["sns"]
    assert sns["instagram"] == ["https://www.instagram.com/shop_jp/"] and "x" in sns
    assert set(r["kinds_found"]) >= {"top", "company", "contact", "tokushoho"}


def _site(pages: dict[str, object]) -> tuple[list[str], pagecheck.FinalFetcher]:
    calls: list[str] = []

    def fetcher(url: str) -> str | tuple[str, str]:
        calls.append(url)
        if url.endswith("/robots.txt"):
            raise OSError("404")
        got = pages.get(url)
        if got is None:
            raise OSError("404")
        return got  # type: ignore[return-value]

    return calls, fetcher


def test_precheck_skips_redirects_not_found_pages_and_duplicates() -> None:
    top = (
        '<html><body><a href="/company">会社概要</a> <a href="/company/">会社概要</a>'
        ' <a href="/law/">特定商取引法</a> <a href="/contact/">お問い合わせ</a>'
        "<p>パーソナルジムの運営をしています。" + "東京と神奈川で営業しています。" * 10 + "</p>"
        "</body></html>"
    )
    calls, fetcher = _site(
        {
            "https://a.example.jp/": top,
            "https://a.example.jp/company": "<p>所在地 神奈川県藤沢市1-1</p>",
            # 特定商取引法のページはトップに転送される
            "https://a.example.jp/law/": (top, "https://a.example.jp/"),
            # 状態コード 200 の「見つかりません」の画面
            "https://a.example.jp/contact/": (
                "<title>404 Not Found</title><p>埼玉県 info@a.example.jp</p>"
            ),
        }
    )
    r = pagecheck.precheck("https://a.example.jp/", fetcher=fetcher, sleep=lambda _s: None)
    # 末尾の / が違うだけの会社概要は1度だけ読む
    assert (
        calls.count("https://a.example.jp/company") + calls.count("https://a.example.jp/company/")
        == 1
    )
    kinds = {p["kind"] for p in r["pages"]}  # type: ignore[union-attr]
    assert kinds == {"top", "company"}  # 転送されたページと 404 の画面は数えない
    assert r["prefectures"] == ["神奈川県"]  # 404 の画面の「埼玉県」は拾わない
    assert r["emails"] == []
    errors = " ".join(r["errors"])  # type: ignore[arg-type]
    assert "転送" in errors and "見つかりません" in errors


def test_precheck_ignores_comments_and_non_profile_sns_links() -> None:
    top = (
        "<html><body><p>" + "オンライン英語コーチングを運営しています。" * 10 + "</p>"
        "<!-- <a href='mailto:old@a.example.jp'>旧</a> 東京都 -->"
        '<a href="https://help.twitter.com/ja/safety">X のヘルプ</a>'
        '<a href="https://ads.tiktok.com/i18n/official/policy/privacy">TikTok 広告</a>'
        '<a href="https://biz-solution-dx.com/blog/recommend">ブログ</a>'
        '<a href="https://www.youtube.com/watch">動画</a>'
        '<a href="https://www.instagram.com/p/AbC123/">投稿</a>'
        '<a href="https://twitter.com/intent/tweet?text=x">共有</a>'
        '<a href="https://x.com/a_school">X</a>'
        '<a href="https://www.youtube.com/@a_school">YouTube</a>'
        '<a href="https://www.tiktok.com/@a_school">TikTok</a>'
        '<a href="https://www.instagram.com/a_school/">Instagram</a>'
        '<a href="mailto:media@other-group.example.com">取材</a>'
        "</body></html>"
    )
    _calls, fetcher = _site({"https://a.example.jp/": top})
    r = pagecheck.precheck("https://a.example.jp/", fetcher=fetcher, sleep=lambda _s: None)
    assert r["sns"] == {
        "x": ["https://x.com/a_school"],
        "youtube": ["https://www.youtube.com/@a_school"],
        "tiktok": ["https://www.tiktok.com/@a_school"],
        "instagram": ["https://www.instagram.com/a_school/"],
    }
    assert r["prefectures"] == []  # コメントの中は読まない
    # 別のドメインのアドレスは、same_site が False（運営会社の担当者宛てなどに注意）
    assert r["emails"] == [
        {
            "email": "media@other-group.example.com",
            "url": "https://a.example.jp/",
            "same_site": False,
        }
    ]


def test_precheck_follows_a_redirect_to_a_new_page() -> None:
    top = "<p>" + "整体院を運営しています。" * 20 + '</p><a href="/contact">お問い合わせ</a>'
    _calls, fetcher = _site(
        {
            "https://a.example.jp/": top,
            "https://a.example.jp/contact": (
                "<form><textarea></textarea></form>",
                "https://a.example.jp/inquiry/",
            ),
        }
    )
    r = pagecheck.precheck("https://a.example.jp/", fetcher=fetcher, sleep=lambda _s: None)
    # 新しいページへの転送は、転送先の URL で数える
    assert r["forms"] == [{"url": "https://a.example.jp/inquiry/", "captcha": False}]


def test_precheck_reports_forms_without_a_message_field_and_js_sites() -> None:
    contact = (
        '<form method="post"><input type="text" name="name"><input type="email" name="mail">'
        '<input type="submit"></form>'
    )
    top = (
        '<html><body><div id="app"></div><a href="/contact/">お問い合わせ</a>'
        '<script src="/app.js"></script></body></html>'
    )
    _calls, fetcher = _site(
        {"https://a.example.jp/": top, "https://a.example.jp/contact/": contact}
    )
    r = pagecheck.precheck("https://a.example.jp/", fetcher=fetcher, sleep=lambda _s: None)
    assert r["forms"] == []  # 本文の欄がないので、営業文を送れるフォームではない
    assert r["forms_without_message"] == [{"url": "https://a.example.jp/contact/"}]
    assert r["js_only"] is True and "JavaScript" in " ".join(r["errors"])  # type: ignore[arg-type]


def test_sns_profile_and_page_key() -> None:
    assert pagecheck.sns_profile("https://m.facebook.com/a.school?ref=1") == (
        "facebook",
        "https://m.facebook.com/a.school",
    )
    assert pagecheck.sns_profile("https://www.facebook.com/sharer/sharer.php?u=x") is None
    assert pagecheck.sns_profile("https://www.youtube.com/channel/UC123") is not None
    assert pagecheck.sns_profile("https://lin.ee/abc") == ("line", "https://lin.ee/abc")
    assert pagecheck.sns_profile("https://www.youtube.com/somepage") is None
    assert pagecheck.sns_profile("https://www.tiktok.com/foryou") is None
    assert pagecheck.sns_profile("mailto:a@b.jp") is None
    assert pagecheck.sns_profile("https://www.instagram.com/") is None
    assert pagecheck.page_key("https://WWW.A.jp/about/#x") == pagecheck.page_key(
        "https://a.jp/about"
    )
    assert pagecheck.same_site_email("info@a.jp", "https://www.shop.a.jp/")
    assert not pagecheck.same_site_email("info@g-salus.com", "http://www.g-salus.net/")


def test_precheck_respects_robots() -> None:
    def fetcher(url: str) -> str:
        if url.endswith("robots.txt"):
            return "User-agent: *\nDisallow: /\n"
        raise AssertionError("robots.txt で止めたのに読んだ")

    r = pagecheck.precheck("https://shop.example.jp/", fetcher=fetcher, sleep=lambda _s: None)
    assert r["pages"] == [] and "robots.txt" in r["errors"][0]


# ---- 法人番号 -----------------------------------------------------------------------------

INDEX = (
    '<input type="hidden" name="' + houjin.TOKEN_FIELD + '" value="tok-1"/>'
    '<h2 class="title" id="csv-sjis">x</h2><dl><dt class="mb05">鳥取県</dt>'
    '<dd><a onclick="return doDownload(1);">zip</a></dd></dl>'
    '<h2 class="title" id="csv-unicode">CSV形式・Unicode</h2>'
    '<dl class="mb00"><dt class="mb05">鳥取県</dt><dd><ol>'
    '<li><a href="#" onclick="return doDownload(28453);">分割1 zip 878KB</a></li>'
    "</ol></dd></dl>"
    '<dl class="mb00"><dt class="mb05">東京都</dt><dd><ol>'
    '<li><a href="#" onclick="return doDownload(28384);">分割1</a></li>'
    '<li><a href="#" onclick="return doDownload(28385);">分割2</a></li>'
    "</ol></dd></dl>"
    '<h2 class="title" id="xml-unicode">XML</h2>'
)


def _row(number: str, name: str, city: str, close: str = "", latest: str = "1") -> list[str]:
    row = [""] * 30
    row[1], row[6], row[8], row[9], row[10], row[11] = number, name, "301", "鳥取県", city, "1-1"
    row[18], row[23], row[29] = close, latest, "0"
    return row


def _zip(rows: list[list[str]]) -> bytes:
    text = io.StringIO()
    import csv

    csv.writer(text).writerows(rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("31_tottori_all.csv", text.getvalue().encode("utf-8"))
        z.writestr("31_tottori_all.csv.asc", b"sig")
    return buf.getvalue()


def test_houjin_fetch_and_find(tmp_path: Path) -> None:
    zipped = _zip(
        [
            _row("1000000000001", "株式会社さくら商店", "鳥取市"),
            _row("1000000000002", "さくら商店企業年金基金", "鳥取市"),
            _row("1000000000003", "有限会社さくら商店", "米子市", close="2020-01-01"),
            _row("1000000000004", "株式会社古い名前", "鳥取市", latest="0"),  # 最新でない行
        ]
    )
    posts: list[str] = []

    def opener(url: str, data: bytes | None) -> io.BytesIO:
        assert url == houjin.INDEX_URL
        if data is None:
            return io.BytesIO(INDEX.encode("utf-8"))
        posts.append(data.decode())
        return io.BytesIO(zipped)

    db = tmp_path / "data" / "houjin.db"
    out = houjin.fetch(db, ["鳥取"], opener=opener)
    assert out == [{"pref": "鳥取県", "rows": 3}]
    assert len(posts) == 1 and "selDlFileNo=28453" in posts[0] and "tok-1" in posts[0]
    assert not (tmp_path / "data" / "houjin-download").exists()  # 取得したファイルは残さない
    found = houjin.find(db, "（株）さくら商店", pref="鳥取県")
    assert [f["match"] for f in found] == ["exact", "exact", "partial"]
    assert found[0]["number"] == "1000000000001" and not found[0]["closed"]
    assert found[1]["closed"] and found[0]["kind_label"] == "株式会社"
    assert found[0]["address"] == "鳥取県鳥取市1-1"
    assert houjin.status(db)[0]["rows"] == 3
    # 取り直すと、その都道府県のデータは入れ替わる
    houjin.fetch(db, ["鳥取県"], opener=opener)
    assert houjin.status(db)[0]["rows"] == 3
    with pytest.raises(SalesAIError) as e:
        houjin.find(db, "さくら", pref="東京都")
    assert e.value.code == "houjin_not_loaded"


def test_houjin_guards(tmp_path: Path) -> None:
    db = tmp_path / "houjin.db"
    with pytest.raises(SalesAIError) as e:
        houjin.find(db, "さくら商店")
    assert e.value.code == "houjin_not_loaded"
    with pytest.raises(ValidationError):
        houjin.pref_name("ニューヨーク")
    assert houjin.pref_name("京都") == "京都府" and houjin.pref_name("北海道") == "北海道"
    assert houjin.normalize("株式会社 ＡＢＣ・商事") == "abc商事"
    with pytest.raises(SalesAIError) as e:
        houjin.parse_index("<html>形が変わった</html>")
    assert e.value.code == "houjin_page_changed"

    def no_file(url: str, data: bytes | None) -> io.BytesIO:
        return io.BytesIO(INDEX.encode("utf-8") if data is None else b"<html>error</html>")

    with pytest.raises(SalesAIError) as e:
        houjin.fetch(db, ["鳥取県"], opener=no_file)
    assert e.value.code == "houjin_bad_file"
