"""まとめて集めたときの手抜きを防ぐ：下調べ・使い回しの文・題名だけのメモ・小分けの依頼・品質の点検。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from salesai import airun, cli, collectloop, leads, pagecheck
from salesai.clock import iso
from salesai.errors import ValidationError
from salesai.paths import Paths
from tests.conftest import NOT_EXCLUDED, UNCHECKED, FakeClock


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, Any]:
    code = cli.main([*args, "--json"])
    return code, json.loads(capsys.readouterr().out)


def item(n: int, **extra: Any) -> dict[str, Any]:
    url = f"https://c{n}.example.jp/"
    return {
        "company": f"株式会社C{n}",
        "url": url,
        "source_url": url,
        "form_url": f"{url}contact/",
        "business": f"C{n} 市で注文住宅と外壁塗装（{n} 番目の会社）",
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
        "fit_score": 40 + n % 50,
        "fit_reason": f"業種・事業内容の一致: 40（C{n} 市で外壁塗装の施工事例を{n}件掲載）",
        "memo": f"C{n} 市の外壁塗装の事例を掲載（{url}works/）",
        **extra,
    }


def add(capsys: pytest.CaptureFixture[str], obj: dict[str, Any] | list[Any]) -> tuple[int, Any]:
    return run(capsys, "lead", "add", "--data", json.dumps(obj, ensure_ascii=False))


# ---- 下調べしていない相手は登録しない ------------------------------------------------------


@pytest.mark.real_precheck_rule
def test_lead_add_needs_a_precheck(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    code, out = add(capsys, item(1))
    assert code != 0 and "not_prechecked" in json.dumps(out)
    leads.record_precheck(conn, "https://www.c1.example.jp/works/")  # www とページは問わない
    code, out = add(capsys, item(1))
    assert code == 0 and out["data"]["leads"][0]["company"] == "株式会社C1"
    # 公式サイトがなく Instagram だけの相手は、下調べできないので求めない
    insta = item(
        2,
        url="https://www.instagram.com/c2_paint/",
        source_url="https://www.instagram.com/c2_paint/",
    )
    assert add(capsys, insta)[0] == 0


@pytest.mark.real_precheck_rule
def test_old_prechecks_do_not_count(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    with conn:
        conn.execute(
            "INSERT INTO lead_prechecks(domain, checked_at) VALUES ('c1.example.jp', ?)",
            ("2000-01-01T00:00:00+00:00",),
        )
    assert add(capsys, item(1))[0] != 0


def test_precheck_command_records_the_site(
    home: Paths,
    conn: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run(capsys, "init")
    found: dict[str, Any] = {
        "pages": [{"url": "https://c1.example.jp/", "kind": "top"}],
        "emails": [],
        "refusals": [],
        "prefectures": [],
        "forms": [],
        "sns": {},
        "errors": [],
        "latest_update": None,
        "kinds_found": [],
    }
    monkeypatch.setattr(pagecheck, "precheck", lambda url: {**found, "url": url})
    assert run(capsys, "lead", "precheck", "https://c1.example.jp/")[0] == 0
    assert conn.execute("SELECT domain FROM lead_prechecks").fetchall()[0][0] == "c1.example.jp"
    # 1ページも読めなかったサイトは、下調べしたことにしない
    monkeypatch.setattr(pagecheck, "precheck", lambda url: {**found, "url": url, "pages": []})
    run(capsys, "lead", "precheck", "https://c2.example.jp/")
    assert conn.execute("SELECT COUNT(*) FROM lead_prechecks").fetchone()[0] == 1


# ---- 使い回しの文 ---------------------------------------------------------------------


def test_copied_reasons_and_business_are_refused(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    same = "業種・事業内容の一致: 40（公式サイトで住宅の新築・リフォーム・リノベーション等を確認）"
    first = [item(1, fit_reason=same), item(2, fit_reason=same)]
    assert add(capsys, first)[0] == 0  # 2社までは、たまたま同じこともある
    code, out = add(capsys, item(3, fit_reason=same))
    assert (
        code != 0
        and "copied_text" in json.dumps(out)
        and "採点の理由" in json.dumps(out, ensure_ascii=False)
    )
    # 0点の項目や短い文（「SNS は問わない」など）は同じでよい
    zero = item(3, fit_reason=item(3)["fit_reason"] + "\nSNS での活動: 0（SNS は問わない）")
    assert add(capsys, zero)[0] == 0
    biz = "住宅の新築・リフォーム・リノベーション・関連工事を提供"
    assert add(capsys, [item(4, business=biz), item(5, business=biz)])[0] == 0
    code, out = add(capsys, item(6, business=biz))
    assert code != 0 and "事業内容" in json.dumps(out, ensure_ascii=False)
    # 1回の登録の中で使い回しても断る
    code, out = add(
        capsys,
        [item(7, fit_reason=same.replace("確認", "確かめた")) for _ in range(1)]
        + [item(n, fit_reason=same.replace("確認", "確かめた")) for n in (8, 9)],
    )
    assert code != 0 and "copied_text" in json.dumps(out)


def test_copied_reason_is_refused_on_update(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    same = "業種・事業内容の一致: 40（公式サイトで住宅の新築・リフォーム・リノベーション等を確認）"
    add(capsys, [item(1, fit_reason=same), item(2, fit_reason=same), item(3)])
    found = run(capsys, "lead", "list")[1]["data"]["leads"]
    lead_id = next(x["id"] for x in found if x["company"] == "株式会社C3")
    data = json.dumps({"id": lead_id, "fit_reason": same}, ensure_ascii=False)
    code, out = run(capsys, "lead", "update", "--data", data)
    assert code != 0 and out["error"]["code"] == "copied_text"
    assert run(capsys, "lead", "update", "--data", json.dumps({"id": lead_id, "memo": "x"}))[0] == 0


# ---- 題名を写しただけのメモ -------------------------------------------------------------


@pytest.mark.parametrize(
    ("fact", "title", "company", "only"),
    [
        (
            "公式サイトに「リフォーム施工事例｜リフォームなら山商リフォームサービス」を掲載",
            "リフォーム施工事例｜リフォームなら山商リフォームサービス",
            "山商リフォームサービス",
            True,
        ),
        ("公式サイトに「​戸建住宅」を掲載", "Ark Housing", "アルクハウジング", True),
        ("公式サイトに「新築施工事例」を掲載", "新築施工事例 | トヨダ建設", "トヨダ建設", True),
        (
            "施工事例に「入間市 G様 ウッドデッキ施工」を掲載",
            "入間市 G様 ウッドデッキ施工 | 彩郷工務店",
            "彩郷工務店",
            False,
        ),
        ("施工事例「熊谷市 K様邸」を掲載", "施工事例 | 青木工務店", "青木工務店", False),
        ("川越市都市景観デザイン賞を受賞", "数野工務店", "数野工務店", False),
        ("2026年に新社屋が完成し「新築施工事例」を掲載", "新築施工事例", "A", False),
    ],
)
def test_title_only_memos_are_told_apart(fact: str, title: str, company: str, only: bool) -> None:
    assert pagecheck.title_only(fact, title, company) is only


def test_memo_that_only_copies_the_title_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    page = (
        "公式サイト 施工事例 リフォーム施工事例｜リフォームならC1 熊谷市 K様邸 外壁塗装",
        "リフォーム施工事例｜リフォームならC1",
    )
    monkeypatch.setattr(pagecheck, "fetch_page", lambda url: page)
    with pytest.raises(ValidationError) as e:
        leads.verify_claims(
            "株式会社C1",
            "公式サイトに「リフォーム施工事例｜リフォームならC1」を掲載（https://c1.example.jp/）",
            None,
        )
    assert e.value.code == "memo_is_title"
    assert leads.verify_claims(
        "株式会社C1", "施工事例「熊谷市 K様邸」の外壁塗装を掲載（https://c1.example.jp/）", None
    ) == (None, [])


# ---- まとまりごとの品質の点検 -------------------------------------------------------------


def _insert(conn: sqlite3.Connection, n: int, now: Any = None, **extra: Any) -> None:
    obj = {k: v for k, v in item(n, **extra).items() if k != "exclusion_checks"}
    obj["priority_checks"] = json.loads(json.dumps(obj["priority_checks"]))
    leads.add_lead(conn, leads.parse_input(obj), now=now, verify=False)


def test_quality_finds_flat_scores_and_copied_texts(conn: sqlite3.Connection) -> None:
    for n in range(1, 4):
        _insert(conn, n, fit_score=40)
    assert collectloop.quality(conn, "0", "9", ("条件",)) == ([], False)  # 5社より少なければ見ない
    for n in range(4, 6):
        _insert(conn, n, fit_score=40)
    problems, stop = collectloop.quality(conn, "0", "9", ("条件",))
    assert stop and "すべて 40 点" in problems[0]
    assert any("優先条件を確かめていません" in p for p in problems)


def test_quality_passes_varied_leads(conn: sqlite3.Connection) -> None:
    for n in range(1, 7):
        _insert(conn, n)
    problems, stop = collectloop.quality(conn, "0", "9", ())
    assert problems == [] and not stop
    same = "住宅の新築・リフォーム・リノベーション・関連工事を提供"
    for n in range(7, 14):
        _insert(conn, n, business=same, fit_reason=f"業種・事業内容の一致: 40（{same}）")
    problems, stop = collectloop.quality(conn, "0", "9", ())
    assert stop and len(problems) == 2


# ---- 小分けにして頼む ---------------------------------------------------------------------


def _runner(home: Paths, clock: FakeClock) -> airun.Runner:
    conn = sqlite3.connect(home.db)
    with conn:
        conn.execute(
            "INSERT INTO ai_runs(id, tool, task, label, status, started_at)"
            " VALUES (1, 'codex', 'collect', 'リストを集める', 'running', '2026-01-01')"
        )
    conn.close()
    return airun.Runner(home.db, home.home, clock)


def _adder(
    conn: sqlite3.Connection, clock: FakeClock, per_round: list[int], **extra: Any
) -> tuple[Callable[[str], tuple[str, str, str]], list[str]]:
    prompts: list[str] = []
    counter = iter(range(1, 1000))

    def tool(prompt: str) -> tuple[str, str, str]:
        prompts.append(prompt)
        for _ in range(per_round[len(prompts) - 1] if len(prompts) <= len(per_round) else 0):
            clock.advance(seconds=1)
            _insert(conn, next(counter), clock(), **extra)
        clock.advance(seconds=1)
        return f"{len(prompts)} 回目の報告", "", ""

    return tool, prompts


def test_collect_is_asked_in_rounds_until_the_target(home: Paths, conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    runner = _runner(home, clock)
    runner.target = 25
    _insert(conn, 900, clock())  # 前から登録してあった相手は数えない
    clock.advance(seconds=5)
    start = iso(clock())
    for n in range(1, 11):  # 1回目（_work が頼んだ回）に AI が 10 件登録した
        clock.advance(seconds=1)
        _insert(conn, 100 + n, clock())
    tool, prompts = _adder(conn, clock, [10, 5])
    reports, error, rounds, notes = runner._more_rounds(conn, 1, "collect", tool, start)
    assert error == "" and airun.STOPPED_FOR_QUALITY not in notes
    assert rounds == 3 and len(prompts) == 2  # 10 → 10 → 5 で 25 件に届いたら止める
    assert "10 件までにしてください" in prompts[0] and "5 件までにしてください" in prompts[1]
    assert reports == ["（2 回目）1 回目の報告", "（3 回目）2 回目の報告"]


def test_rounds_say_how_many_and_how_to_collect(home: Paths, conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    runner = _runner(home, clock)
    runner.target = 13
    start = iso(clock())
    for n in range(1, 11):
        clock.advance(seconds=1)
        _insert(conn, 100 + n, clock())
    tool, prompts = _adder(conn, clock, [3])
    _, _, rounds, _ = runner._more_rounds(conn, 1, "collect", tool, start)
    assert rounds == 2 and "3 件までにしてください" in prompts[0]
    assert "まとめて回して機械的に登録しない" in prompts[0]


def test_rounds_stop_when_nothing_is_added(home: Paths, conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    runner = _runner(home, clock)
    runner.target = 50
    start = iso(clock())
    for n in range(1, 4):
        clock.advance(seconds=1)
        _insert(conn, 100 + n, clock())
    tool, prompts = _adder(conn, clock, [0])
    _, _, rounds, _ = runner._more_rounds(conn, 1, "collect", tool, start)
    assert rounds == 2 and len(prompts) == 1  # 2回目で1件も増えなければ止める


def test_rounds_stop_on_lazy_leads_and_tell_why(home: Paths, conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    runner = _runner(home, clock)
    runner.target = 50
    start = iso(clock())
    for n in range(1, 11):
        clock.advance(seconds=1)
        _insert(conn, 100 + n, clock(), fit_score=40)
    tool, prompts = _adder(conn, clock, [10])
    _, _, rounds, notes = runner._more_rounds(conn, 1, "collect", tool, start)
    assert rounds == 1 and prompts == []
    assert "すべて 40 点" in notes[0] and notes[-1] == airun.STOPPED_FOR_QUALITY


def test_night_makes_drafts_for_leads_from_later_rounds(
    home: Paths, conn: sqlite3.Connection
) -> None:
    clock = FakeClock()
    runner = _runner(home, clock)
    runner.target = 15
    start = iso(clock())
    for n in range(1, 11):
        clock.advance(seconds=1)
        _insert(conn, 100 + n, clock())
    tool, prompts = _adder(conn, clock, [5])
    reports, _, rounds, _ = runner._more_rounds(conn, 1, "night", tool, start)
    assert rounds == 2 and len(prompts) == 2
    assert "draft スキルの手順" in prompts[-1] and reports[-1].startswith("（文面）")


def test_remaining_follows_todays_goal_and_daily_cap(home: Paths, conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    left = collectloop.remaining(conn, home.strategy, clock())
    assert left > 0
    (home.strategy / "targeting.md").write_text(
        (home.strategy / "targeting.md").read_text(encoding="utf-8").replace("150 件", "1 件"),
        encoding="utf-8",
    )
    _insert(conn, 1)
    assert collectloop.remaining(conn, home.strategy, clock()) == 0


def test_run_screen_shows_rounds_and_quality(home: Paths, conn: sqlite3.Connection) -> None:
    from fastapi.testclient import TestClient

    from salesai.web import server

    with conn:
        conn.execute(
            "INSERT INTO ai_runs(tool, task, label, status, started_at, finished_at,"
            " rounds, quality) VALUES ('codex', 'collect', 'リストを集める', 'done',"
            " '2026-01-01', '2026-01-01', 3, ?)",
            (f"10 社の点数が、すべて 40 点でした\n{airun.STOPPED_FOR_QUALITY}",),
        )
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    page = client.get("/ai/runs/1").text
    assert "3 回に分けて頼みました" in page and "すべて 40 点" in page
    assert airun.STOPPED_FOR_QUALITY in page
