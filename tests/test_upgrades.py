"""アプリの更新に伴う改善案（採点に「優先する条件への当てはまり」を足す）。

- 前の見本のままの配点は、今の見本の配点と基準にする。書き換えた配点は、行を残して足す
- strategy/ は変えない。人がホームで「この内容で更新する」を押したときだけ、新しい版になる
- 決めていない案・確定していない変更があるとき、前に決めたときは出さない
- 見つけるのに失敗しても、管理画面の起動は止めない
- 優先する条件の行がある前の見本の配点のままなら、今の見本を別の案として出す
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from salesai import cli, db, leads, proposals, strategy, upgrades
from salesai.errors import StateError, ValidationError
from salesai.paths import Paths
from salesai.web import server

TOKEN = "t"

OLD_SCORING = """# 営業適合度の採点（scoring）

AI はこのファイルに従って採点する。自社用の前書き。

## 配点
- 業種・事業内容の一致: 30
- 事業規模: 15
- SNS での活動: 15
- 提供サービスとの相性: 15
- シグナル（今まさに必要としていそうな合図）: 15
- 参考アカウントとの事業上の類似性: 10

## 判定の基準
- 確認できない項目は 0 点とし、理由に「未確認」と書く。推測で点を付けない
- SNS での活動は、相手のサイトからリンクされた SNS で確かめる（Instagram にはログインしない）
- 参考アカウントが決まっていなければ、類似性は 0 点として「参考アカウント未設定」と書く
- 理由は「項目: 点数（根拠）」を項目ごとに1行で書く。根拠には確認した事実を書く
- 70 点以上を優先、40〜69 点を通常、39 点以下を低優先とする
- 評価（営業したい／条件次第／対象外）と食い違った候補は、改善のときに配点や基準を見直す
"""

CUSTOM_SCORING = """# 採点

## 配点
* 業種: 33 点
- 規模： 33
- 距離: 33
- 紹介: 1
- 使わない: 0

## 判定の基準
- 自社の基準A

- 自社の基準B

## メモ
残すメモ
"""


def _write(home: Paths, conn: sqlite3.Connection, scoring: str, want: str | None = None) -> None:
    """scoring.md（と優先条件）を、利用者が確定した版にする。"""
    (home.strategy / "scoring.md").write_text(scoring, encoding="utf-8")
    if want is not None:
        path = home.strategy / "targeting.md"
        text = path.read_text(encoding="utf-8")
        head, rest = text.split("## 優先条件\n", 1)
        path.write_text(
            f"{head}## 優先条件\n{want}\n\n## 地域{rest.split('## 地域', 1)[1]}", "utf-8"
        )
    strategy.commit(conn, home.profile, home.strategy, "利用者の設定", actor="user")


def _offer(home: Paths, conn: sqlite3.Connection) -> dict[str, Any] | None:
    return upgrades.offer_scoring(
        conn, home.profile, home.strategy, home.profile_example / "strategy"
    )


def _section(text: str, heading: str) -> str:
    return strategy._sections(text)[heading].strip()


def _example(home: Paths) -> str:
    return (home.profile_example / "strategy" / "scoring.md").read_text(encoding="utf-8")


def test_example_scores_need_a_verified_reason_and_sns_only_when_wanted(home: Paths) -> None:
    text = _example(home)
    assert strategy.validate_dir(home.profile_example / "strategy") == []
    points = strategy.parse_points(text)
    assert sum(points.values()) == 100 and points[upgrades.PRIORITY_ROW] == 25
    # 業種が合えば、ほかが未確認でも、文面を作る下限に届く
    assert points["業種・事業内容の一致"] >= leads.MIN_SEND_SCORE
    rules = "".join(_section(text, "判定の基準").split())
    assert "「提供サービスとの相性」は、業種が合うだけでは0点" in rules
    assert "「## Instagram」が「優先」か「必須」のときだけ点を付ける" in _section(
        text, "判定の基準"
    )
    assert "投稿の多さ・新しさで点を上げない" in rules
    # 直したあとの見本には、改善案を出さない
    assert upgrades.has_priority_row(text)


def test_old_default_becomes_the_current_example(home: Paths, conn: sqlite3.Connection) -> None:
    _write(home, conn, OLD_SCORING)
    before = strategy._files(home.strategy)
    p = _offer(home, conn)
    assert p is not None and p["kind"] == "system" and p["status"] == "pending"
    assert p["base_version"] == strategy.current_version(conn) == 2
    assert list(p["files"]) == ["scoring.md"]
    new = p["files"]["scoring.md"]
    for heading in ("配点", "判定の基準"):
        assert _section(new, heading) == _section(_example(home), heading)
    assert "自社用の前書き。" in new
    # strategy/ は変えない。検査用の写しも残さない
    assert strategy._files(home.strategy) == before
    assert not list(home.profile.glob(".proposal-*"))


def test_first_default_is_also_an_old_default(home: Paths, conn: sqlite3.Connection) -> None:
    text = OLD_SCORING
    for old, new in (
        ("事業規模: 15", "事業規模: 20"),
        ("SNS での活動: 15", "SNS での活動: 20"),
        ("- シグナル（今まさに必要としていそうな合図）: 15\n", ""),
        (
            "参考アカウントとの事業上の類似性: 10",
            "参考 Instagram アカウントとの事業上の類似性: 15",
        ),
    ):
        text = text.replace(old, new)
    _write(home, conn, text)
    p = _offer(home, conn)
    assert p is not None
    assert strategy.parse_points(p["files"]["scoring.md"]) == strategy.parse_points(_example(home))


def test_old_default_keeps_what_the_user_added(home: Paths, conn: sqlite3.Connection) -> None:
    text = OLD_SCORING.replace("## 判定の基準\n", "配点のメモ\n\n## 判定の基準\n").replace(
        "- 70 点以上", "- 自社の基準は、\n  2行で書く\n- 70 点以上"
    )
    _write(home, conn, text + "\n## 自社のメモ\n\n残すメモ\n")
    p = _offer(home, conn)
    assert p is not None
    new = p["files"]["scoring.md"]
    assert strategy.parse_points(new) == strategy.parse_points(_example(home))
    assert "配点のメモ" in _section(new, "配点")
    rules = _section(new, "判定の基準")
    assert rules.startswith(_section(_example(home), "判定の基準"))
    assert rules.endswith(f"{upgrades.KEPT_NOTE}\n- 自社の基準は、\n  2行で書く")
    assert new.endswith("\n\n## 自社のメモ\n\n残すメモ\n")


def test_customised_table_keeps_rows_and_totals_100(home: Paths, conn: sqlite3.Connection) -> None:
    _write(home, conn, CUSTOM_SCORING)
    p = _offer(home, conn)
    assert p is not None
    new = p["files"]["scoring.md"]
    assert list(strategy.parse_points(new).items()) == [
        ("業種", 27),
        ("規模", 26),
        ("距離", 26),
        ("紹介", 1),
        ("使わない", 0),
        (upgrades.PRIORITY_ROW, 20),
    ]
    # 書き方・ほかの基準・ほかの見出しは残し、優先する条件の基準だけを足す
    assert "* 業種: 27 点" in new and "- 規模： 26" in new
    rules = _section(new, "判定の基準")
    assert rules.startswith("- 自社の基準A\n\n- 自社の基準B\n- 「優先する条件への当てはまり」は")
    assert "SNS での活動" not in rules
    assert new.endswith("\n\n## メモ\n残すメモ\n")


@pytest.mark.parametrize("points", [[100], [1] * 100, [33, 33, 34], [97, 1, 1, 1], [60, 0, 40]])
def test_scaling_is_exact_and_never_negative(points: list[int]) -> None:
    out = upgrades._scale(points, 80)
    assert sum(out) == 80 and min(out) >= 0 and len(out) == len(points)
    assert all(abs(o - p * 80 / sum(points)) < 1 for o, p in zip(out, points, strict=True))


@pytest.mark.parametrize(
    "want",
    [
        "当てはまるほど優先する。",
        "- （ここに書く）\n- なし",
        "- （まだ決めていない）",
        "<!-- 例\n- 更新が止まっている\n-->",
    ],
)
def test_no_priority_items_no_proposal(home: Paths, conn: sqlite3.Connection, want: str) -> None:
    _write(home, conn, OLD_SCORING, want)
    assert _offer(home, conn) is None and proposals.pending(conn) is None


@pytest.mark.parametrize("name", [upgrades.PRIORITY_ROW, "優先条件との一致", "条件の優先度"])
def test_already_has_the_row_no_proposal(home: Paths, conn: sqlite3.Connection, name: str) -> None:
    _write(home, conn, OLD_SCORING.replace("事業規模: 15", f"{name}: 15"))
    assert _offer(home, conn) is None and proposals.pending(conn) is None


def test_not_offered_while_something_is_open(home: Paths, conn: sqlite3.Connection) -> None:
    _write(home, conn, OLD_SCORING)
    path = home.strategy / "templates" / "default.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n途中の変更\n", encoding="utf-8")
    # 確定していない変更がある
    assert _offer(home, conn) is None
    ai = proposals.propose(conn, home.profile, home.strategy, "AI の案")
    # 決めていない改善案がある（置き換えない）
    assert _offer(home, conn) is None
    assert proposals.pending(conn)["id"] == ai["id"] and ai["kind"] == "ai"
    with pytest.raises(StateError) as e:
        proposals.propose_files(conn, home.profile, {}, "案", upgrade_key="x")
    assert e.value.code == "proposal_pending"
    proposals.dismiss(conn, ai["id"])
    p = _offer(home, conn)
    assert p is not None
    assert _offer(home, conn) is None  # 2回目の起動では増えない


def test_invalid_files_are_not_proposed(home: Paths, conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        proposals.propose_files(
            conn, home.profile, {"scoring.md": "## 配点\n- A: 99\n"}, "案", upgrade_key="x"
        )
    with pytest.raises(ValidationError):
        proposals.propose_files(conn, home.profile, {"scoring.md": None}, "案", upgrade_key="x")
    assert proposals.pending(conn) is None


def test_dismissed_is_not_offered_again(home: Paths, conn: sqlite3.Connection) -> None:
    _write(home, conn, OLD_SCORING)
    p = _offer(home, conn)
    assert p is not None
    proposals.dismiss(conn, p["id"])
    strategy.rollback(conn, home.profile, home.strategy, 1)
    _write(home, conn, CUSTOM_SCORING)
    assert _offer(home, conn) is None


def test_stale_or_replaced_is_offered_again(home: Paths, conn: sqlite3.Connection) -> None:
    _write(home, conn, OLD_SCORING)
    p = _offer(home, conn)
    assert p is not None
    # 人の保存で版が変わった（古い案になる）
    _write(home, conn, OLD_SCORING + "\n## メモ\nあとから足した\n")
    with pytest.raises(StateError) as e:
        proposals.apply(conn, home.profile, home.strategy, p["id"])
    assert e.value.code == "proposal_stale" and "アプリを開いたとき" in e.value.hint
    p2 = _offer(home, conn)
    assert p2 is not None and "あとから足した" in p2["files"]["scoring.md"]
    assert proposals.get(conn, p["id"])["status"] == "stale"
    # AI の案に置き換わった
    (home.strategy / "templates" / "extra.md").write_text("# 型: 追加\n\n本文\n", encoding="utf-8")
    ai = proposals.propose(conn, home.profile, home.strategy, "AI の案")
    assert proposals.get(conn, p2["id"])["status"] == "replaced"
    proposals.dismiss(conn, ai["id"])
    assert _offer(home, conn) is not None


def test_apply_makes_a_new_version_and_is_not_offered_after_rollback(
    home: Paths, conn: sqlite3.Connection
) -> None:
    _write(home, conn, OLD_SCORING)
    p = _offer(home, conn)
    assert p is not None
    version = proposals.apply(conn, home.profile, home.strategy, p["id"])
    assert version == strategy.current_version(conn) == 3
    assert strategy.validate_dir(home.strategy) == []
    assert upgrades.has_priority_row((home.strategy / "scoring.md").read_text(encoding="utf-8"))
    # 人が前の版に戻したら、その判断を尊重する
    strategy.rollback(conn, home.profile, home.strategy, 2)
    assert _offer(home, conn) is None


def test_home_card_tells_system_proposals_from_ai_ones(
    home: Paths, conn: sqlite3.Connection
) -> None:
    client = TestClient(server.create_app(home, token=TOKEN), base_url="http://127.0.0.1")
    _write(home, conn, OLD_SCORING)
    p = _offer(home, conn)
    assert p is not None
    page = client.get("/home").text
    assert '<span class="tag">アプリの更新</span>' in page and "AI の振り返り" not in page
    assert "「優先する条件」に当てはまる会社にも点が入らない" in page
    assert "次に採点する会社から新しい配点" in page
    assert '<span class="add">+ - 優先する条件への当てはまり: 25</span>' in page
    r = client.post(
        f"/strategy/proposal/{p['id']}/apply", data={"csrf_token": TOKEN}, follow_redirects=True
    )
    assert "営業の設定を版 3 に更新しました。次に採点する会社から" in r.text
    assert strategy.current_version(conn) == 3
    # AI の案は、これまでの見た目のまま
    (home.strategy / "templates" / "extra.md").write_text("# 型: 追加\n\n本文\n", encoding="utf-8")
    proposals.propose(conn, home.profile, home.strategy, "AI の案")
    page = client.get("/home").text
    assert "AI の振り返り" in page and "アプリの更新" not in page


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, home: Paths) -> Callable[[Paths], bool]:
    started: list[bool] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: started.append(True))

    def run(paths: Paths) -> bool:
        started.clear()
        server.serve(paths, port=9999, open_browser=False)
        return bool(started)

    return run


def test_offered_when_the_ui_starts_but_not_by_cli_commands(
    home: Paths, conn: sqlite3.Connection, served: Callable[[Paths], bool]
) -> None:
    _write(home, conn, OLD_SCORING)
    for args in (["strategy", "list"], ["strategy", "validate"], ["lead", "today"]):
        assert cli.main([*args, "--json"]) == 0
    server.create_app(home, token=TOKEN)
    assert proposals.pending(conn) is None
    assert served(home)
    p = proposals.pending(conn)
    assert p is not None and p["upgrade_key"] == upgrades.SCORING_KEY
    assert served(home)
    assert conn.execute("SELECT COUNT(*) FROM strategy_proposals").fetchone()[0] == 1


def test_demo_does_not_offer(
    home: Paths, conn: sqlite3.Connection, served: Callable[[Paths], bool]
) -> None:
    _write(home, conn, OLD_SCORING)
    demo = Paths(home.home, home.data / "demo.db")
    dconn = db.open_db(demo.db)
    assert served(demo) and proposals.pending(dconn) is None
    dconn.close()


@pytest.mark.parametrize("broken", ["no_example", "bad_text", "no_profile", "crash"])
def test_failure_does_not_break_startup(
    home: Paths,
    conn: sqlite3.Connection,
    served: Callable[[Paths], bool],
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
) -> None:
    import shutil

    _write(home, conn, OLD_SCORING)
    want = "FileNotFoundError"
    if broken == "no_example":
        shutil.rmtree(home.profile_example)
    elif broken == "bad_text":
        # 見本が壊れている（判定の基準がない）
        (home.profile_example / "strategy" / "scoring.md").write_text(
            "## 配点\n- A: 100\n", "utf-8"
        )
        want = "ValueError"
    elif broken == "no_profile":
        shutil.rmtree(home.strategy)
        want = ""
    else:

        def crash(*args: object, **kwargs: object) -> None:
            raise RuntimeError("顧客の名前")

        monkeypatch.setattr(upgrades, "offer_scoring", crash)
        want = "RuntimeError"
    assert served(home)
    assert proposals.pending(conn) is None
    rows = [
        tuple(r)
        for r in conn.execute(
            "SELECT target, detail FROM audit_log WHERE action = 'strategy.upgrade_failed'"
        )
    ]
    assert rows == ([(upgrades.SCORING_KEY, want)] if want else [])


def test_migration_marks_existing_proposals_as_ai(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    c = db.connect(path)
    db.migrate(c, target=15)
    c.execute(
        "INSERT INTO strategy_proposals(note, base_version, files, status, created_at)"
        " VALUES ('前の案', 1, '{}', 'pending', 't')"
    )
    c.close()
    c = db.open_db(path)
    row = c.execute("SELECT note, kind, upgrade_key FROM strategy_proposals").fetchone()
    assert tuple(row) == ("前の案", "ai", None)
    c.close()


# ---- 2つ目の改善案（優先する条件の行がある前の見本から、今の見本へ） ----------------------

#: v0.2.5〜v0.2.13 で公開した見本の scoring.md
RELEASED_SCORING = """# 営業適合度の採点（scoring）

AI はこのファイルに従って `fit_score`（0〜100）と `fit_reason` を付ける。
スコアは営業先の優先順位づけのためのもので、成約の確率ではない。これは見本です。

## 配点
- 業種・事業内容の一致: 25
- 優先する条件への当てはまり: 20
- 事業規模: 10
- SNS での活動: 10
- 提供サービスとの相性: 10
- シグナル（今まさに必要としていそうな合図）: 15
- 参考アカウントとの事業上の類似性: 10

## 判定の基準
- 確認できない項目は 0 点とし、理由に「未確認」と書く。推測で点を付けない
- 「優先する条件への当てはまり」は、targeting.md の「## 優先条件」に書いた条件ごとに、
  サイトなどで確かめられたかで点を付ける（すべて確かめられたら満点）。条件と逆の相手（例：
  「更新が止まっている会社」が条件なのに、毎月更新している）は 0 点にし、理由に書く
- SNS での活動は、相手のサイトからリンクされた SNS で確かめる（Instagram にはログインしない）
- 参考アカウントが決まっていなければ、類似性は 0 点として「参考アカウント未設定」と書く
- 理由は「項目: 点数（根拠）」を項目ごとに1行で書く。根拠には確認した事実を書く
- 70 点以上を優先、40〜69 点を通常、39 点以下を低優先とする
- 評価（営業したい／条件次第／対象外）と食い違った候補は、改善のときに配点や基準を見直す
"""


def _offer_points(home: Paths, conn: sqlite3.Connection) -> dict[str, Any] | None:
    return upgrades.offer_points(
        conn, home.profile, home.strategy, home.profile_example / "strategy"
    )


def test_released_tables_are_the_known_ones() -> None:
    assert strategy.parse_points(RELEASED_SCORING) in upgrades.PRIORITY_TABLES
    assert all(
        upgrades.PRIORITY_ROW in t and sum(t.values()) == 100 for t in upgrades.PRIORITY_TABLES
    )


def test_released_default_with_the_row_gets_the_current_example(
    home: Paths, conn: sqlite3.Connection
) -> None:
    _write(home, conn, RELEASED_SCORING)
    assert _offer(home, conn) is None  # 1つ目の案（行を足す）は出ない
    p = _offer_points(home, conn)
    assert p is not None and p["kind"] == "system" and p["upgrade_key"] == upgrades.POINTS_KEY
    assert p["note"] == upgrades.POINTS_NOTE
    new = p["files"]["scoring.md"]
    for heading in ("配点", "判定の基準"):
        assert _section(new, heading) == _section(_example(home), heading)
    assert _offer_points(home, conn) is None  # 決めていない案がある間は増えない


def test_released_default_keeps_what_the_user_added(home: Paths, conn: sqlite3.Connection) -> None:
    text = RELEASED_SCORING.replace("- 70 点以上", "- 自社の基準\n- 70 点以上")
    _write(home, conn, text + "\n## 自社のメモ\n残すメモ\n")
    p = _offer_points(home, conn)
    assert p is not None
    new = p["files"]["scoring.md"]
    rules = _section(new, "判定の基準")
    assert rules.startswith(_section(_example(home), "判定の基準"))
    assert rules.endswith(f"{upgrades.KEPT_NOTE}\n- 自社の基準")
    assert new.endswith("\n## 自社のメモ\n残すメモ\n")


@pytest.mark.parametrize(
    "scoring",
    [
        RELEASED_SCORING.replace("業種・事業内容の一致: 25", "業種・事業内容の一致: 30").replace(
            "シグナル（今まさに必要としていそうな合図）: 15",
            "シグナル（今まさに必要としていそうな合図）: 10",
        ),
        OLD_SCORING,
        CUSTOM_SCORING,
    ],
    ids=["customised", "old_default", "custom"],
)
def test_customised_or_older_tables_get_no_points_proposal(
    home: Paths, conn: sqlite3.Connection, scoring: str
) -> None:
    _write(home, conn, scoring)
    assert _offer_points(home, conn) is None


def test_current_example_gets_nothing(home: Paths, conn: sqlite3.Connection) -> None:
    assert _offer(home, conn) is None and _offer_points(home, conn) is None


def test_offered_even_after_the_first_proposal_was_handled(
    home: Paths, conn: sqlite3.Connection
) -> None:
    _write(home, conn, OLD_SCORING)
    first = _offer(home, conn)
    assert first is not None
    proposals.dismiss(conn, first["id"])
    _write(home, conn, RELEASED_SCORING)
    p = _offer_points(home, conn)
    assert p is not None
    proposals.dismiss(conn, p["id"])
    # 見送ったら、もう出さない
    assert _offer_points(home, conn) is None


def test_ui_start_offers_the_points_proposal_and_home_explains_it(
    home: Paths, conn: sqlite3.Connection, served: Callable[[Paths], bool]
) -> None:
    _write(home, conn, RELEASED_SCORING)
    assert served(home)
    p = proposals.pending(conn)
    assert p is not None and p["upgrade_key"] == upgrades.POINTS_KEY
    client = TestClient(server.create_app(home, token=TOKEN), base_url="http://127.0.0.1")
    page = client.get("/home").text
    assert '<span class="tag">アプリの更新</span>' in page
    assert "採点の配点と基準を、今の見本に合わせます" in page
    assert '<span class="add">+ - 業種・事業内容の一致: 40</span>' in page
    r = client.post(
        f"/strategy/proposal/{p['id']}/apply", data={"csrf_token": TOKEN}, follow_redirects=True
    )
    assert "次に採点する会社から" in r.text
    assert strategy.parse_points((home.strategy / "scoring.md").read_text(encoding="utf-8")) == (
        strategy.parse_points(_example(home))
    )
    # 更新したら、起動しても出ない
    assert served(home) and proposals.pending(conn) is None
