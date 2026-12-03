"""文面の改善の流れ。

- 週次の振り返りで AI が作った変更は、改善案として取っておき、確定しない（strategy/ は今の版に戻す）
- 人がホームで差分を見て「この内容で更新する」を押したときだけ、新しい版になる
  （AI 用の確定のコマンドはない）
- 文面を作る AI に、最近の人の直しと書き直しの依頼を渡す
- 前の版で作った・名乗りのない・相手の事実に触れていない承認待ちは、人が直していないものだけ、
  まとめて書き直しを頼める
- 前の版は、文面の方針・型が変わったときだけ（採点・探し方だけの変更では数えない）
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from salesai import cli, drafts, proposals, settings, strategy
from salesai.errors import StateError, ValidationError
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import add_approved_draft, add_lead, set_sender

TOKEN = "t"


def _template(home: Paths) -> str:
    return (home.strategy / "templates" / "default.md").read_text(encoding="utf-8")


def _edit_template(home: Paths, extra: str) -> None:
    path = home.strategy / "templates" / "default.md"
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")


#: 見本のリードの調査メモにある事実に触れた一文
FACT = "精密板金の新工場を拝見しました。"


def _draft(conn: sqlite3.Connection, n: int) -> dict[str, object]:
    lead = add_lead(conn, n)
    return drafts.put_draft(
        conn,
        {"lead_id": lead["id"], "subject": f"件名{n}", "body": f"本文{n}です。{FACT}"},
        strategy.Limits(40, 500),
    )


def test_propose_keeps_the_change_aside_and_restores_strategy(
    home: Paths, conn: sqlite3.Connection
) -> None:
    before = _template(home)
    with pytest.raises(StateError):
        proposals.propose(conn, home.profile, home.strategy, "変更なし")
    _edit_template(home, "\n最後に一言、季節のあいさつを添える。\n")
    with pytest.raises(ValidationError):
        proposals.propose(conn, home.profile, home.strategy, " ")
    p = proposals.propose(conn, home.profile, home.strategy, "締めに季節のあいさつを足す")
    # 確定はしない。strategy/ は今の版のまま（人の保存や、次の文面作りに混ぜない）
    assert strategy.current_version(conn) == 1
    assert _template(home) == before
    assert not strategy.strategy_changes(conn, home.profile, home.strategy)
    assert proposals.pending(conn)["id"] == p["id"]
    lines = proposals.diff(home.profile, p)[0]["lines"]
    assert {"kind": "add", "text": "最後に一言、季節のあいさつを添える。"} in lines
    # 新しい案が出たら、前の案は置き換わる
    _edit_template(home, "\n別の案\n")
    p2 = proposals.propose(conn, home.profile, home.strategy, "別の案")
    assert proposals.get(conn, p["id"])["status"] == "replaced"
    assert proposals.pending(conn)["id"] == p2["id"]


def test_apply_makes_a_new_version_and_dismiss_or_stale_close_it(
    home: Paths, conn: sqlite3.Connection
) -> None:
    _edit_template(home, "\n追記A\n")
    p = proposals.propose(conn, home.profile, home.strategy, "追記A")
    version = proposals.apply(conn, home.profile, home.strategy, p["id"])
    assert version == strategy.current_version(conn) == 2
    assert "追記A" in _template(home)
    assert proposals.get(conn, p["id"])["status"] == "applied"
    assert proposals.pending(conn) is None
    with pytest.raises(StateError):
        proposals.apply(conn, home.profile, home.strategy, p["id"])

    _edit_template(home, "\n追記B\n")
    p = proposals.propose(conn, home.profile, home.strategy, "追記B")
    proposals.dismiss(conn, p["id"])
    assert proposals.get(conn, p["id"])["status"] == "dismissed"
    with pytest.raises(StateError):
        proposals.dismiss(conn, p["id"])

    # 案を作ったあとに版が変わったら、古い案として外す
    _edit_template(home, "\n追記C\n")
    p = proposals.propose(conn, home.profile, home.strategy, "追記C")
    _edit_template(home, "\n人の直し\n")
    strategy.commit(conn, home.profile, home.strategy, "人の直し", actor="user")
    with pytest.raises(StateError) as e:
        proposals.apply(conn, home.profile, home.strategy, p["id"])
    assert e.value.code == "proposal_stale"
    assert proposals.pending(conn) is None
    assert proposals.get(conn, p["id"])["status"] == "stale"


def test_ai_can_propose_but_not_apply(home: Paths, conn: sqlite3.Connection) -> None:
    _edit_template(home, "\n追記\n")
    assert cli.main(["strategy", "propose", "--note", "追記する", "--json"]) == 0
    assert proposals.pending(conn) is not None and strategy.current_version(conn) == 1
    for args in (["strategy", "apply", "1"], ["strategy", "proposal", "apply", "1"]):
        with pytest.raises(SystemExit):
            cli.main(args)


def test_home_shows_the_proposal_and_people_apply_it(home: Paths, conn: sqlite3.Connection) -> None:
    client = TestClient(server.create_app(home, token=TOKEN), base_url="http://127.0.0.1")
    assert "営業の設定の改善案" not in client.get("/home").text
    old = _draft(conn, 1)
    _edit_template(home, "\n締めに季節のあいさつ\n")
    p = proposals.propose(conn, home.profile, home.strategy, "締めに季節のあいさつを足す")
    page = client.get("/home").text
    assert "営業の設定の改善案" in page and "締めに季節のあいさつを足す" in page
    assert '<span class="add">+ 締めに季節のあいさつ</span>' in page
    r = client.post(
        f"/strategy/proposal/{p['id']}/apply",
        data={"csrf_token": TOKEN},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "%E7%89%88" in r.headers["location"]  # 「版」
    assert strategy.current_version(conn) == 2
    # 前の版で作った承認待ちは、承認・送信の画面で知らせる
    queue = client.get("/queue").text
    assert "前の版の営業の設定で作った文面" in queue and "1 件を新しい型で書き直す" in queue
    assert old["strategy_version"] == 1
    # 見送り・決まった案・知らない操作
    r = client.post(
        f"/strategy/proposal/{p['id']}/dismiss", data={"csrf_token": TOKEN}, follow_redirects=False
    )
    assert "error=" in r.headers["location"]
    r = client.post(
        f"/strategy/proposal/{p['id']}/other", data={"csrf_token": TOKEN}, follow_redirects=False
    )
    assert r.status_code == 404
    _edit_template(home, "\n次の案\n")
    p2 = proposals.propose(conn, home.profile, home.strategy, "次の案")
    r = client.post(
        f"/strategy/proposal/{p2['id']}/dismiss", data={"csrf_token": TOKEN}, follow_redirects=False
    )
    assert r.status_code == 303 and proposals.pending(conn) is None


def test_outdated_drafts_are_rewritten_only_if_untouched(
    home: Paths, conn: sqlite3.Connection
) -> None:
    keep = _draft(conn, 1)
    redo = _draft(conn, 2)
    drafts.edit(
        conn, int(keep["id"]), "件名1（人が直した）", f"本文1です。{FACT}", strategy.Limits(40, 500)
    )
    _edit_template(home, "\n新しい方針\n")
    strategy.commit(conn, home.profile, home.strategy, "新しい方針", actor="user")
    old = drafts.outdated_drafts(conn, home.profile)
    assert old == {"untouched": [redo["id"]], "edited": [keep["id"]]}
    client = TestClient(server.create_app(home, token=TOKEN), base_url="http://127.0.0.1")
    r = client.post("/drafts/redo_outdated", data={"csrf_token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    assert drafts.get_draft(conn, int(redo["id"]))["status"] == "redo_requested"
    assert drafts.get_draft(conn, int(keep["id"]))["status"] == "draft"
    # まとめての依頼は、人の直しの傾向には数えない
    assert drafts.recent_redo_comments(conn) == []


def test_draft_guide_passes_recent_edits_and_redo_comments(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    d = _draft(conn, 1)
    drafts.edit(
        conn, int(d["id"]), "短い件名", "本文1です。\n最後に一言。", strategy.Limits(40, 500)
    )
    drafts.approve(conn, int(d["id"]))
    d2 = _draft(conn, 2)
    drafts.request_redo(conn, int(d2["id"]), "もっと短く")
    assert cli.main(["draft", "guide", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)["data"]
    edit = out["recent_edits"][0]
    assert edit["subject"] == {"ai": "件名1", "final": "短い件名"}
    assert "+最後に一言。" in edit["body_changes"]
    assert out["recent_redo_comments"] == ["もっと短く"]


INTRO = f"初めてご連絡いたします。\nﾃｽﾄ株式会社の山田　太郎と申します。\n{FACT}"


def _client(home: Paths) -> TestClient:
    return TestClient(server.create_app(home, token=TOKEN), base_url="http://127.0.0.1")


def _text(html: str) -> str:
    import re

    return re.sub(r"<[^>]+>", "", html)


def _with_intro(conn: sqlite3.Connection, n: int) -> dict[str, object]:
    lead = add_lead(conn, n)
    return drafts.put_draft(
        conn,
        {"lead_id": lead["id"], "subject": f"件名{n}", "body": INTRO},
        strategy.Limits(40, 500),
    )


def test_drafts_without_intro_are_rewritten_once_sender_is_set(
    home: Paths, conn: sqlite3.Connection
) -> None:
    plain = _draft(conn, 1)
    edited = _draft(conn, 2)
    good = _with_intro(conn, 3)  # 空白と全角・半角の違いは見ない
    approved = add_approved_draft(conn, 4)
    drafts.edit(
        conn, int(edited["id"]), "直した件名", f"本文2です。{FACT}", strategy.Limits(40, 500)
    )
    # 送信者情報がないうちは、名乗りがなくても数えない。登録を促す
    assert drafts.find_outdated(conn, home.profile) == []
    page = _client(home).get("/queue").text
    assert "名乗りのない文面で作っています" in page and "/settings#sender" in page
    assert "書き直す</button>" not in page
    settings.set_value(conn, "sender_company", "テスト株式会社")
    assert drafts.find_outdated(conn, home.profile) == []  # 会社名だけでは数えない
    set_sender(conn)
    assert drafts.outdated_drafts(conn, home.profile) == {
        "untouched": [plain["id"]],
        "edited": [edited["id"]],
    }
    page = _client(home).get("/queue").text
    assert "名乗りのない文面で作っています" not in page
    text = _text(page)
    assert "承認待ちのうち 2 件は、送信者の名乗り（会社名と名前）がない文面です。" in text
    assert "人が直した 1 件は、そのままにします。" in text
    assert "1 件を書き直す" in text and "前の版" not in text
    assert text.count("名乗りなし") == 2
    r = _client(home).post(
        "/drafts/redo_outdated", data={"csrf_token": TOKEN}, follow_redirects=False
    )
    assert r.status_code == 303
    redone = drafts.get_draft(conn, int(str(plain["id"])))
    assert redone["status"] == "redo_requested"
    assert "名乗りが入っていません" in redone["redo_comment"]
    assert "営業の設定が新しくなった" not in redone["redo_comment"]
    for d, status in ((edited, "draft"), (good, "draft"), (approved, "approved")):
        assert drafts.get_draft(conn, int(str(d["id"])))["status"] == status
    assert drafts.recent_redo_comments(conn) == []


def test_queue_counts_old_version_and_missing_intro_without_double_counting(
    home: Paths, conn: sqlite3.Connection
) -> None:
    both = _draft(conn, 1)
    old = _with_intro(conn, 2)
    _edit_template(home, "\n新しい方針\n")
    strategy.commit(conn, home.profile, home.strategy, "新しい方針", actor="user")
    intro = _draft(conn, 3)
    set_sender(conn)
    text = _text(_client(home).get("/queue").text)
    assert (
        "承認待ちのうち 3 件は、今の設定と合っていません（前の版で作った文面 1 件、"
        "名乗りがない文面 1 件、前の版で作り、名乗りもない文面 1 件）。"
    ) in text
    assert "3 件を新しい型で書き直す" in text
    assert drafts.redo_outdated(conn, home.profile) == 3
    comments = {
        k: drafts.get_draft(conn, int(str(d["id"])))["redo_comment"]
        for k, d in (("both", both), ("old", old), ("intro", intro))
    }
    assert "版 2" in comments["both"] and "名乗りが入っていません" in comments["both"]
    assert "版 2" in comments["old"] and "名乗り" not in comments["old"]
    assert "版 2" not in comments["intro"] and "名乗りが入っていません" in comments["intro"]
    assert drafts.recent_redo_comments(conn) == []


def test_bulk_redo_does_not_push_out_human_comments(home: Paths, conn: sqlite3.Connection) -> None:
    """まとめての依頼が何十件あっても、人のコメントは渡る。"""
    first = _draft(conn, 1)
    drafts.request_redo(conn, int(str(first["id"])), "もっと短く")
    for n in range(2, 40):
        _draft(conn, n)
    set_sender(conn)
    assert drafts.redo_outdated(conn, home.profile) == 38
    assert drafts.recent_redo_comments(conn) == ["もっと短く"]


def test_no_sender_line_only_when_drafts_are_waiting(home: Paths, conn: sqlite3.Connection) -> None:
    assert "名乗りのない文面で作っています" not in _client(home).get("/queue").text
    _draft(conn, 1)
    assert "名乗りのない文面で作っています" in _client(home).get("/queue").text
    page = _client(home).get("/queue?status=approved").text
    assert "名乗りのない文面で作っています" not in page


def _commit(home: Paths, conn: sqlite3.Connection, name: str, extra: str) -> None:
    path = home.strategy / name
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")
    strategy.commit(conn, home.profile, home.strategy, f"{name} を直す", actor="user")


def test_scoring_or_targeting_change_does_not_make_drafts_old(
    home: Paths, conn: sqlite3.Connection
) -> None:
    """採点・探し方だけを変えた版では「前の版」にしない。文面の方針・型を変えたら数える。"""
    set_sender(conn)
    d = _with_intro(conn, 1)
    _commit(home, conn, "scoring.md", "- 自社の基準を足す\n")
    _commit(home, conn, "targeting.md", "\n自社のメモ\n")
    _commit(home, conn, "references.md", "\n自社のメモ\n")
    assert strategy.current_version(conn) == 4
    assert drafts.find_outdated(conn, home.profile) == []
    page = _client(home).get("/queue").text
    assert "前の版" not in _text(page) and "書き直す</button>" not in page
    _commit(home, conn, "messaging.md", "- 季節のあいさつを添える\n")
    (o,) = drafts.find_outdated(conn, home.profile)
    assert o.id == d["id"] and o.reasons == ("old_version",)
    text = _text(_client(home).get("/queue").text)
    assert "前の版の営業の設定で作った文面です（今は版 5）。" in text
    assert text.count("前の版") == 2  # お知らせと、一覧の印
    assert not strategy.writing_changed(home.profile, 1, 4)
    assert strategy.writing_changed(home.profile, 4, 5)
    # 控えのない版は、番号で比べる
    assert strategy.writing_changed(home.profile, 1, 99)
    assert not strategy.writing_changed(home.profile, 99, 1)


def test_scoring_proposal_does_not_mark_drafts_old(home: Paths, conn: sqlite3.Connection) -> None:
    set_sender(conn)
    _with_intro(conn, 1)
    path = home.strategy / "scoring.md"
    path.write_text(path.read_text(encoding="utf-8") + "- 新しい基準\n", encoding="utf-8")
    p = proposals.propose(conn, home.profile, home.strategy, "採点の基準を足す")
    r = _client(home).post(
        f"/strategy/proposal/{p['id']}/apply", data={"csrf_token": TOKEN}, follow_redirects=True
    )
    assert "次に作る文面から、新しい型で作ります" in r.text
    assert "前の版で作った文面です" not in r.text


def _no_grounds_draft(conn: sqlite3.Connection, n: int) -> dict[str, object]:
    """調査メモに事実と URL がない相手の下書き（根拠の決まりより前に作ったもの）。"""
    d = _with_intro(conn, n)
    conn.execute("UPDATE leads SET memo = '' WHERE id = ?", (d["lead_id"],))
    return d


def test_drafts_without_grounds_are_rewritten_with_research_first(
    home: Paths, conn: sqlite3.Connection
) -> None:
    set_sender(conn)
    good = _with_intro(conn, 1)
    no_memo = _no_grounds_draft(conn, 2)
    lead = add_lead(conn, 3)
    unused = drafts.put_draft(
        conn,
        {"lead_id": lead["id"], "subject": "件名3", "body": INTRO.replace(FACT, "本文です。")},
        strategy.Limits(40, 500),
    )
    edited = _no_grounds_draft(conn, 4)
    drafts.edit(conn, int(str(edited["id"])), "直した件名", INTRO, strategy.Limits(40, 500))
    found = {o.id: o for o in drafts.find_outdated(conn, home.profile)}
    assert set(found) == {no_memo["id"], unused["id"], edited["id"]}
    assert all(o.reasons == ("no_grounds",) for o in found.values())
    text = _text(_client(home).get("/queue").text)
    assert (
        "承認待ちのうち 3 件は、相手の会社だけの事実（調査メモ）に触れていない文面です。"
        "人が直した 1 件は、そのままにします。"
    ) in text
    assert text.count("事実なし") == 3 and "2 件を書き直す" in text
    assert "新しい型で" not in text
    assert drafts.redo_outdated(conn, home.profile) == 2
    for d in (no_memo, unused):
        comment = drafts.get_draft(conn, int(str(d["id"])))["redo_comment"]
        assert comment.startswith(drafts.INTRO_REDO_PREFIX)
        assert "salesai lead update" in comment and "見つからなければ" in comment
        assert "名乗り" not in comment
    for d in (good, edited):
        assert drafts.get_draft(conn, int(str(d["id"])))["status"] == "draft"
    assert drafts.recent_redo_comments(conn) == []


def test_three_reasons_are_counted_once_each() -> None:
    def o(i: int, *reasons: str) -> drafts.Outdated:
        flags = {k: k in reasons for k in drafts.OUTDATED_REASONS}
        return drafts.Outdated(i, edited=False, **flags)

    found = [
        o(1, "no_grounds"),
        o(2, "old_version", "no_intro", "no_grounds"),
        o(3, "no_intro", "no_grounds"),
        o(4, "old_version"),
        o(5, "no_grounds"),
    ]
    assert drafts.outdated_summary(found, 3) == (
        "承認待ちのうち 5 件は、今の設定と合っていません（前の版で作った文面 1 件、"
        "相手の事実に触れていない文面 2 件、名乗りがなく、相手の事実にも触れていない文面 1 件、"
        "前の版で作り、名乗りもなく、相手の事実にも触れていない文面 1 件）。"
    )
    assert drafts.outdated_summary([o(1, "old_version", "no_grounds")], 3) == (
        "承認待ちのうち 1 件は、今の設定と合っていません"
        "（前の版で作り、相手の事実にも触れていない文面 1 件）。"
    )
    comment = drafts._redo_comment(found[1], 3)
    assert comment.startswith(drafts.OUTDATED_REDO_PREFIX)
    assert "名乗りが入っていません" in comment and "salesai lead update" in comment
