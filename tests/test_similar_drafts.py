"""ほかの文面と同じ文が多い下書き（FR-04）。

- 2段落目から先が、最近のほかの文面と同じ文ばかりなら、保存の結果と画面で知らせる（保存は止めない）
- あいさつ・名乗り・結びのような決まった文は数えない
- 知らせるだけなので、自動送信モードの自動の承認は止めない
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import autosend, cli, drafts, strategy
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import add_lead, set_sender

PLACES = ("札幌", "仙台", "新潟", "金沢", "静岡", "岡山", "広島", "高松", "熊本")
#: 実際に見つかった例：1段落目だけが違い、2〜3段落目は同じ文
SHARED = (
    "工務店の方からは、施工事例の更新が追いつかないという声をよく伺います。"
    "これまで12件のホームページ制作をお手伝いし、施工写真を見やすく整える構成を得意としております。"
    "\n\n施工事例の見せ方の例と、制作・更新料金の目安をまとめた資料がございます。"
    "よろしければお送りしてもよろしいでしょうか。"
)


def _body(n: int, middle: str = SHARED) -> str:
    return (
        f"株式会社テスト{n}\nご担当者様\n\n初めてご連絡いたします。\n"
        "テスト株式会社の山田太郎と申します。工務店のホームページ制作をしております。\n\n"
        f"{PLACES[n - 1]}の新工場の開設を拝見し、地域に根ざした取り組みだと感じました。\n\n"
        f"{middle}\nご不要でしたら、ご返信には及びません。\n\n何卒よろしくお願いいたします。"
    )


def _lead(conn: sqlite3.Connection, n: int) -> None:
    add_lead(
        conn,
        n,
        memo=f"2026年に{PLACES[n - 1]}の新工場を開設（https://www.company{n}.example.jp/news/）",
    )


def _put(capsys: pytest.CaptureFixture[str], n: int, body: str) -> dict[str, Any]:
    data = {"lead_id": n, "subject": f"株式会社テスト{n}様の施工事例について", "body": body}
    code = cli.main(["draft", "put", "--json", "--data", json.dumps(data, ensure_ascii=False)])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return dict(out["data"]["drafts"][0])


def _similar(d: dict[str, Any]) -> list[str]:
    return [a for a in d["advice"] if "ほかの文面と同じ文" in a]


def test_many_drafts_with_the_same_paragraphs_get_advice_but_are_saved(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    set_sender(conn)
    # 実績の数字は「使える実績」にあるので、自動のチェックは通る
    path = home.strategy / "messaging.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("## 使える実績\n", "## 使える実績\n- これまで12件のホームページ制作\n"),
        encoding="utf-8",
    )
    autosend.set_enabled(conn, True)
    saved = []
    for n in range(1, 10):
        _lead(conn, n)
        saved.append(_put(capsys, n, _body(n)))
    # 1・2通目は、比べる相手がまだ1通以下なので知らせない
    assert _similar(saved[0]) == [] and _similar(saved[1]) == []
    for d in saved[2:]:
        (advice,) = _similar(d)
        assert "同じ文が 4 つあります" in advice and "2段落目からも" in advice
        assert "「工務店の方からは、施工事例の更新が追いつかないという声をよく…」など" in advice
    # 知らせるだけ。保存も自動の承認も止めない
    assert all(d["status"] == "approved" and d["auto_approved"] for d in saved)


def test_varied_draft_and_boilerplate_are_not_counted(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    set_sender(conn)
    for n in range(1, 9):
        _lead(conn, n)
        _put(capsys, n, _body(n))
    # 決まり文句（あいさつ・名乗り・結び）と、よくある頼み方の1文だけが同じ
    _lead(conn, 9)
    varied = (
        "熊本では地震のあとの建て替えのご相談が多いと伺います。"
        "完成した家だけでなく、工事中の様子も載せると、安心につながると考えております。"
        "\n\n同じ県内の工務店で、工事の流れを写真でまとめた例がございます。"
        "よろしければお送りしてもよろしいでしょうか。"
    )
    d = _put(capsys, 9, _body(9, varied))
    assert _similar(d) == []
    assert drafts.similar_sentences(conn, d) == ["よろしければお送りしてもよろしいでしょうか"]


def test_rejected_and_redo_requested_drafts_are_not_compared(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    for n in range(1, 4):
        _lead(conn, n)
        _put(capsys, n, _body(n))
    drafts.reject(conn, 1)
    drafts.request_redo(conn, 2, "もっと短く")
    assert drafts.similar_sentences(conn, drafts.get_draft(conn, 3)) == []


def test_queue_shows_the_advice(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    for n in range(1, 4):
        _lead(conn, n)
        _put(capsys, n, _body(n))
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    page = client.get("/queue?id=3").text
    assert "見直すとよい点" in page and "ほかの文面と同じ文が 4 つあります" in page
    assert strategy.current_version(conn) == 1
