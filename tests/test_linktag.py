"""営業メールのリンクに、アクセス解析用の目印を付ける。"""

from __future__ import annotations

import pytest

from salesai import linktag

Q = "utm_source=salesai&utm_medium=email&utm_campaign=sales-outreach"


def test_parse_domains() -> None:
    assert linktag.parse_domains(
        "https://www.Example.co.jp/about, shop.example.jp\nexample.co.jp"
    ) == (
        "example.co.jp",
        "shop.example.jp",
    )
    assert linktag.parse_domains("") == ()
    with pytest.raises(ValueError):
        linktag.parse_domains("not a domain!")
    with pytest.raises(ValueError):
        linktag.parse_domains(",".join(f"d{i}.example.jp" for i in range(11)))


def test_default_domains_skip_shared_mail() -> None:
    assert linktag.default_domains(["a@corp.example.jp", "b@gmail.com", "c@corp.example.jp"]) == (
        "corp.example.jp",
    )


def test_tag_url() -> None:
    d = ("example.co.jp",)
    assert linktag.tag_url("https://example.co.jp", d) == f"https://example.co.jp/?{Q}"
    assert linktag.tag_url("https://www.example.co.jp/a?x=1#top", d) == (
        f"https://www.example.co.jp/a?x=1&{Q}#top"
    )
    assert (
        linktag.tag_url("https://other.jp/", d) == "https://other.jp/"
    )  # 他社のサイトには付けない
    already = "https://example.co.jp/?utm_source=x"
    assert linktag.tag_url(already, d) == already
    assert linktag.tag_url("https://notexample.co.jp/", d) == "https://notexample.co.jp/"


def test_tag_links_in_japanese_text() -> None:
    text = (
        "詳しくは https://example.co.jp/service をご覧ください。"
        "資料（https://example.co.jp/doc.pdf）もあります。他社 https://other.jp/ は対象外です."
    )
    out = linktag.tag_links(text, ("example.co.jp",))
    assert f"https://example.co.jp/service?{Q} をご覧" in out
    assert f"（https://example.co.jp/doc.pdf?{Q}）" in out
    assert "https://other.jp/ は対象外です." in out
    assert linktag.tag_links(text, ()) == text
    assert linktag.tag_links("", ("example.co.jp",)) == ""
