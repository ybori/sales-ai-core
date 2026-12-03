"""「営業の設定」の画面（#44、FR-18、T-27）。"""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from salesai import settings, strategy, strategy_form
from salesai.paths import Paths
from salesai.web.server import create_app


def _form(values: dict[str, object]) -> dict[str, object]:
    """画面が送る形（箇条書きは1行に1つ）。"""
    out: dict[str, object] = {"csrf_token": "t"}
    for f in strategy_form.FIELDS:
        v = values[f.key]
        if f.kind in ("items", "categories"):
            out[f.key] = "\n".join(str(x) for x in v)  # type: ignore[attr-defined]
        elif f.kind == "limits":
            out["limits_subject"] = str(v["subject"])  # type: ignore[index]
            out["limits_body"] = str(v["body"])  # type: ignore[index]
        elif f.kind == "regions":
            out["regions"] = v
        else:
            out[f.key] = str(v)
    return out


def test_reads_example_and_reports_blanks(home: Paths, conn: sqlite3.Connection) -> None:
    values = strategy_form.read(home.strategy)
    assert values["regions"] == [] and values["cap"] == 150
    assert values["limits"] == {"subject": 40, "body": 500}
    # 区分は呼び名だけを見せる（内部の英字の名前は見せない）
    assert "スクール・養成講座の運営者" in values["categories"]  # type: ignore[operator]
    assert not any(":" in str(c) for c in values["categories"])  # type: ignore[attr-defined]
    blanks = strategy_form.blanks(values)
    assert {"自社の事業内容", "提供サービス", "使える実績"} <= set(blanks)


def test_t27_saved_settings_become_a_version_and_are_used(
    home: Paths, conn: sqlite3.Connection
) -> None:
    """T-27：画面で保存した内容が版になり、収集と文面（地域・文字数・調べる上限）に反映される。"""
    client = TestClient(create_app(home, token="t"))
    assert "営業の設定" in client.get("/strategy").text
    before = strategy.current_version(conn)
    values = strategy_form.read(home.strategy)
    values.update(
        business="小さな会社のための、SNS 運用の代行と講座を行っています",
        services=["SNS 運用代行（月額 5 万円〜）：投稿の企画から分析まで"],
        results=["講座の受講者 300 名"],
        regions=["神奈川県", "東京都"],
        limits={"subject": 30, "body": 400},
        cap=80,
    )
    r = client.post("/strategy", data=_form(values), follow_redirects=False)  # type: ignore[arg-type]
    assert "msg=" in r.headers["location"], r.headers["location"]
    assert strategy.current_version(conn) == before + 1
    assert strategy.validate_dir(home.strategy) == []
    # 収集と文面が読む値に反映される（都道府県は決まった順に並ぶ）
    assert strategy.regions(home.strategy) == ("東京都", "神奈川県")
    assert strategy.load_limits(home.strategy) == strategy.Limits(30, 400)
    assert strategy.load_daily_target(home.strategy).max_candidates == 80
    messaging = (home.strategy / "messaging.md").read_text("utf-8")
    assert "## 自社の事業内容\n小さな会社のための" in messaging
    assert (
        "- SNS 運用代行（月額 5 万円〜）" in messaging
        and "（ここに" not in messaging.split("## 訴求の軸")[0]
    )
    # 区分の説明の文は残る
    targeting = (home.strategy / "targeting.md").read_text("utf-8")
    assert "リストを分ける区分。" in targeting
    assert strategy_form.blanks(strategy_form.read(home.strategy)) == []
    # 同じ内容でもう一度保存しても、版は増えない
    r = client.post(
        "/strategy", data=_form(strategy_form.read(home.strategy)), follow_redirects=False
    )  # type: ignore[arg-type]
    assert (
        "変更はありませんでした" in client.get(r.headers["location"]).text
        or "msg=" in r.headers["location"]
    )
    assert strategy.current_version(conn) == before + 1


def test_invalid_input_changes_nothing(home: Paths, conn: sqlite3.Connection) -> None:
    client = TestClient(create_app(home, token="t"))
    before = strategy.current_version(conn)
    original = (home.strategy / "targeting.md").read_text("utf-8")
    values = strategy_form.read(home.strategy)
    values["limits"] = {"subject": "長い", "body": 400}
    r = client.post("/strategy", data=_form(values), follow_redirects=False)  # type: ignore[arg-type]
    assert "error=" in r.headers["location"]
    assert (home.strategy / "targeting.md").read_text("utf-8") == original
    assert strategy.current_version(conn) == before
    values = strategy_form.read(home.strategy)
    values["cap"] = "たくさん"
    r = client.post("/strategy", data=_form(values), follow_redirects=False)  # type: ignore[arg-type]
    assert "error=" in r.headers["location"]


def test_ai_draft_button_for_blanks(home: Paths, conn: sqlite3.Connection) -> None:
    client = TestClient(create_app(home, token="t"))
    assert "AI ツールをつなぐ</a>と" in client.get("/strategy").text
    settings.set_value(conn, "ai_tool", "claude")
    page = client.get("/strategy").text
    assert "AI と話して決める" in page and 'href="/strategy/ai"' in page


def test_set_section_helpers() -> None:
    text = "# t\n\n## A\n- a\n\n## B\nx\n"
    assert strategy_form.set_section(text, "B", "y") == "# t\n\n## A\n- a\n\n## B\ny\n"
    assert strategy_form.set_section(text, "C", "z").endswith("## C\nz\n")
    body = "説明\n<!-- 例\n- 書き方\n-->\n- 古い"
    assert strategy_form.with_items(body, ["新しい"]) == "説明\n<!-- 例\n- 書き方\n-->\n\n- 新しい"


def test_instagram_and_search_settings_from_the_screen(
    home: Paths, conn: sqlite3.Connection
) -> None:
    """Instagram の扱い・探す場所・合図・足切りを画面で決める。前からある設定にも足せる。"""
    client = TestClient(create_app(home, token="t"))
    page = client.get("/strategy").text
    assert 'name="instagram" value="require"' in page and "探す場所" in page
    # 前の版の設定（新しい見出しがない）でも、空のままなら見出しを足さない
    path = home.strategy / "targeting.md"
    text = path.read_text("utf-8")
    old = text.split("## Instagram")[0] + "## 毎日の収集" + text.split("## 毎日の収集")[1]
    path.write_text(old, "utf-8")
    strategy.commit(conn, home.profile, home.strategy, "前の版の形")
    values = strategy_form.read(home.strategy)
    assert values["instagram"] == "any" and values["sources"] == []
    new = strategy_form.apply(home.strategy, _form(values))  # type: ignore[arg-type]
    assert "## 探す場所" not in new["targeting.md"]
    values["instagram"] = "require"
    values["sources"] = ["スクール検索サイトの掲載一覧"]
    r = client.post("/strategy", data=_form(values), follow_redirects=False)  # type: ignore[arg-type]
    assert "msg=" in r.headers["location"], r.headers["location"]
    assert strategy.instagram_rule(home.strategy) == "require"
    saved = path.read_text("utf-8")
    assert "- Instagram: 必須（Instagram がある相手だけ）" in saved
    assert "## 探す場所\n- スクール検索サイトの掲載一覧" in saved


def test_categories_are_written_by_name_only(home: Paths, conn: sqlite3.Connection) -> None:
    """区分は日本語の呼び名だけで書ける。内部の名前は、今ある区分なら残し、新しければ付ける。"""
    client = TestClient(create_app(home, token="t"))
    page = client.get("/strategy").text
    assert "見本のまま" in page and "school:" not in page
    values = strategy_form.read(home.strategy)
    values["categories"] = ["地域の工務店", "リフォーム会社"]
    r = client.post("/strategy", data=_form(values), follow_redirects=False)  # type: ignore[arg-type]
    assert "msg=" in r.headers["location"]
    assert strategy.categories(home.strategy) == {
        "c1": "地域の工務店",
        "c2": "リフォーム会社",
        "unset": "未分類",
    }
    assert "見本のまま" not in client.get("/strategy").text
    # 1つだけ呼び名を直すと、その区分の内部の名前は変わらない（登録済みのリードはそのまま）
    values["categories"] = ["地域の工務店", "リフォーム・リノベーション会社", "設計事務所"]
    client.post("/strategy", data=_form(values))  # type: ignore[arg-type]
    assert strategy.categories(home.strategy) == {
        "c1": "地域の工務店",
        "c2": "リフォーム・リノベーション会社",
        "c3": "設計事務所",
        "unset": "未分類",
    }


def test_category_rows_keep_names() -> None:
    current = {"builder": "地域の工務店", "reform": "リフォーム会社"}
    assert strategy_form.category_rows(["リフォーム会社", "地域の工務店"], current) == [
        ("reform", "リフォーム会社"),
        ("builder", "地域の工務店"),
    ]
    assert strategy_form.category_rows(["builder: 工務店", "外構"], current) == [
        ("builder", "工務店"),
        ("reform", "外構"),
    ]
    assert strategy_form.category_rows(["A", "A", "B"], {}) == [("c1", "A"), ("c2", "B")]
