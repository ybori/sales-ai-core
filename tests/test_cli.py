"""コマンドの骨格（イシュー #4、#6）。--json の形と終了コードの規約、init と doctor。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from salesai import cli, db
from salesai.paths import Paths
from tests.conftest import NOT_EXCLUDED, UNCHECKED


def run(
    capsys: pytest.CaptureFixture[str],
    *args: str,
    stdin: str | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> tuple[int, Any]:
    if stdin is not None:
        assert monkeypatch is not None
        import io

        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8"))))
    code = cli.main([*args, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_init_and_doctor_on_empty_home(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = run(capsys, "init")
    assert code == 0 and out["ok"] and out["command"] == "init"
    assert out["data"]["created"] and out["data"]["schema_version"] == db.latest_version()
    assert out["data"]["strategy_version"] == 1
    code, out = run(capsys, "init")  # 2回目も安全
    assert code == 0 and not out["data"]["created"] and out["data"]["migrations_applied"] == []
    code, out = run(capsys, "doctor")
    assert code == 0, out
    names = {c["name"]: c for c in out["data"]["checks"]}
    assert names["database"]["ok"] and names["keychain"]["ok"] and names["strategy"]["ok"]
    assert names["skills"]["ok"]
    assert names["sender_info"]["level"] == "warn"  # 未設定は注意（不合格ではない）


def test_doctor_fails_before_init(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = run(capsys, "doctor")
    assert code == 1 and not out["ok"] and out["error"]["code"] == "doctor_failed"
    assert "salesai init" in out["error"]["hint"]


def test_commands_before_init_explain_next_step(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run(capsys, "lead", "list")
    assert code == 1 and out["error"]["code"] == "not_initialized"
    assert "salesai init" in out["error"]["hint"] and out["command"] == "lead list"


def test_init_deploys_skills_for_both_tools(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    names = sorted(p.name for p in home.skills.iterdir() if (p / "SKILL.md").is_file())
    assert names
    for rel in cli.SKILL_TARGETS.values():
        for n in names:
            assert (home.home / rel / n / "SKILL.md").read_bytes() == (
                home.skills / n / "SKILL.md"
            ).read_bytes()
    # 本体を変えたら doctor が「古い」と知らせる
    (home.skills / names[0] / "SKILL.md").write_text("changed", encoding="utf-8")
    code, out = run(capsys, "doctor")
    assert code == 1
    skills = (
        [c for c in out["data"]["checks"] if c["name"] == "skills"]
        if "data" in out
        else [c for c in out["error"]["details"]["checks"] if c["name"] == "skills"]
    )
    assert not skills[0]["ok"]


def test_lead_add_and_list_via_json(
    home: Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(capsys, "init")
    payload = [
        {
            "company": "株式会社A",
            "url": "https://a.example.jp",
            "source_url": "https://a.example.jp/c",
            "email": "info@a.example.jp",
            "email_source_url": "https://a.example.jp/contact",
            "industry": "製造業",
            "priority_checks": UNCHECKED,
            "exclusion_checks": NOT_EXCLUDED,
        },
        {
            "company": "株式会社B",
            "priority_checks": UNCHECKED,
            "exclusion_checks": NOT_EXCLUDED,
            "url": "https://b.example.jp",
            "source_url": "https://b.example.jp",
            "no_solicit_text": "営業目的のご連絡はご遠慮ください",
        },
    ]
    code, out = run(
        capsys,
        "lead",
        "add",
        "--input",
        "-",
        stdin=json.dumps(payload, ensure_ascii=False),
        monkeypatch=monkeypatch,
    )
    assert code == 0 and [x["eligibility"] for x in out["data"]["leads"]] == ["ok", "no_solicit"]
    code, out = run(capsys, "lead", "list", "--eligibility", "ok")
    assert [x["company"] for x in out["data"]["leads"]] == ["株式会社A"]


def test_invalid_input_saves_nothing(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    bad = json.dumps(
        [
            {
                "company": "A",
                "url": "https://a.example.jp",
                "source_url": "https://a.jp",
                "priority_checks": UNCHECKED,
                "exclusion_checks": NOT_EXCLUDED,
            },
            {"company": "", "url": "x"},
        ]
    )
    code, out = run(capsys, "lead", "add", "--data", bad)
    assert code == 2 and out["error"]["code"] == "invalid_lead"
    assert out["error"]["details"][0]["index"] == 1
    code, out = run(capsys, "lead", "list")
    assert out["data"]["leads"] == []
    code, out = run(capsys, "lead", "add", "--data", "{not json")
    assert code == 2 and out["error"]["code"] == "invalid_json"
    code, out = run(capsys, "lead", "add")
    assert code == 2 and out["error"]["code"] == "input_required"


def test_draft_put_list_and_send_dry_run(
    home: Paths, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run(capsys, "init")
    run(
        capsys,
        "lead",
        "add",
        "--data",
        json.dumps(
            {
                "company": "A",
                "url": "https://a.example.jp",
                "source_url": "https://a.example.jp",
                "email": "info@a.example.jp",
                "email_source_url": "https://a.example.jp/contact",
                "memo": "2026年に新しい工場を開設（https://a.example.jp/news/）",
                "priority_checks": UNCHECKED,
                "exclusion_checks": NOT_EXCLUDED,
            }
        ),
    )
    f = tmp_path / "d.json"
    f.write_text(
        json.dumps({"lead_id": 1, "subject": "件名", "body": "本文"}, ensure_ascii=False),
        encoding="utf-8",
    )
    code, out = run(capsys, "draft", "put", "--input", str(f))
    assert code == 0 and out["data"]["drafts"][0]["strategy_version"] == 1
    code, out = run(
        capsys,
        "draft",
        "put",
        "--data",
        json.dumps({"lead_id": 1, "subject": "x" * 41, "body": "b"}),
    )
    assert code == 4  # 既に下書きがある（状態で不可）
    code, out = run(capsys, "draft", "list", "--status", "draft")
    assert len(out["data"]["drafts"]) == 1 and "body_ai" not in out["data"]["drafts"][0]
    code, out = run(capsys, "send", "--preview")
    assert code == 0 and out["data"]["summary"]["candidates"] == 0  # 未承認は対象外
    code, out = run(capsys, "send", "--dry-run")
    assert code == 0 and out["data"]["dry_run"]


def test_no_approve_command_for_ai(home: Paths) -> None:
    """承認は人が画面で行う。CLI には承認コマンドを置かない。"""
    with pytest.raises(SystemExit):
        cli.main(["draft", "approve", "1"])


def test_strategy_commands(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    code, out = run(capsys, "strategy", "validate")
    assert code == 0 and out["data"]["limits"] == {"subject_max": 40, "body_max": 500}
    p = home.strategy / "messaging.md"
    p.write_text(p.read_text("utf-8").replace("件名: 40", "件名: 30"), "utf-8")
    code, out = run(capsys, "strategy", "commit", "--note", "件名を短く")
    assert code == 0 and out["data"]["version"] == 2
    code, out = run(capsys, "strategy", "list")
    assert out["data"]["current"] == 2 and len(out["data"]["versions"]) == 2
    code, out = run(capsys, "strategy", "rollback", "1")
    assert code == 0 and out["data"]["version"] == 1
    (home.strategy / "targeting.md").write_text("broken", "utf-8")
    code, out = run(capsys, "strategy", "validate")
    assert code == 2 and out["error"]["details"]


def test_account_commands(
    home: Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(capsys, "init")
    code, out = run(
        capsys,
        "account",
        "add",
        "--address",
        "me@gmail.com",
        "--password-stdin",
        stdin="app-pass\n",
        monkeypatch=monkeypatch,
    )
    assert code == 0 and out["data"]["host"] == "smtp.gmail.com"
    assert "app-pass" not in json.dumps(out)
    code, out = run(capsys, "account", "disable", "1")
    assert out["data"]["enabled"] is False
    code, out = run(capsys, "account", "list")
    assert out["data"]["accounts"][0]["address"] == "me@gmail.com"


def test_replies_report_export(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    code, out = run(capsys, "replies", "sync")
    assert code == 0 and out["data"]["fetched"] == 0
    code, out = run(capsys, "report", "--by", "version,industry", "--since", "2026-11-01")
    assert code == 0 and set(out["data"]["by"]) == {"version", "industry"}
    code, out = run(capsys, "report", "--by", "bogus")
    assert code == 2
    code, out = run(capsys, "report", "--since", "11/01")
    assert code == 2
    code, out = run(capsys, "export-logs")
    assert code == 0 and Path(out["data"]["path"]).is_file()


def test_human_readable_output(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["init"]) == 0
    assert "salesai doctor" in capsys.readouterr().out
    assert cli.main(["lead", "add", "--data", "[]"]) == 0
    assert cli.main(["lead", "add", "--data", "{"]) == 2
    err = capsys.readouterr().err
    assert "エラー:" in err


def test_global_options_before_or_after_subcommand(
    home: Paths,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    other = tmp_path / "other"
    shutil.copytree(home.profile_example, other / "profile.example")
    monkeypatch.delenv("SALESAI_HOME")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--home", str(other), "--json", "init"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and Path(out["data"]["db"]).is_relative_to(other)
    assert cli.main(["init", "--home", str(other), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["created"] is False


def test_strategy_validate_dir(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = run(capsys, "strategy", "validate", "--dir", str(home.profile_example / "strategy"))
    assert code == 0 and out["data"]["valid"]


def test_account_detect(
    home: Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """メールサービスの判別をコマンドでも使える（AI が設定のしかたを案内するときに使う）。"""
    from salesai import mailsetup

    monkeypatch.setattr(mailsetup, "lookup_mx", lambda d: ["route1.mx.cloudflare.net"])
    real = mailsetup.detect
    monkeypatch.setattr(mailsetup, "detect", lambda a: real(a, mx_lookup=mailsetup.lookup_mx))
    code, out = run(capsys, "account", "detect", "--address", "me@gmail.com")
    assert code == 0 and out["data"]["provider"] == "gmail"
    assert "アプリパスワード" in out["data"]["login_hint"]
    code, out = run(capsys, "account", "detect", "--address", "a@example.jp")
    assert out["data"]["supported"] is False and "転送" in out["data"]["warning"]
    code, out = run(capsys, "account", "detect", "--address", "nobody")
    assert out["data"]["found"] is False and out["data"]["steps"]
    # 人向けの表示
    assert cli.main(["account", "detect", "--address", "me@gmail.com"]) == 0
    text = capsys.readouterr().out
    assert "smtp.gmail.com:465" in text and "作成ページ" in text
    assert "1. " in text and "うまくいかないとき" in text and "個人向け" in text
    assert cli.main(["account", "detect", "--address", "a@example.jp"]) == 0
    assert "注意:" in capsys.readouterr().out
    assert cli.main(["account", "detect", "--address", "nobody"]) == 0
    assert "判別できませんでした" in capsys.readouterr().out


def test_lead_today_collects_up_to_send_capacity(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    """送信の設定から決まる送れる枠に、まだ送っていない送信対象（在庫）が届くまでを目標にする。"""
    from salesai import accounts, drafts, settings, strategy
    from tests.conftest import add_lead

    run(capsys, "init")
    conn = db.open_db(home.db)
    # 送信アドレスなし → フォームは設定の上限（既定20件）
    code, out = run(capsys, "lead", "today")
    # 送信アドレスを登録する前は、1つ登録したときの枠（慣らしの最初の段階）で目標を数える
    assert out["data"]["capacity"] == {"email": 10, "form": 20}
    assert out["data"]["planned_capacity"] is True
    settings.set_value(conn, "daily_cap_forms", "0")
    # 登録したばかりのアドレス（慣らし1週目は10通）
    accounts.add_account(
        conn, address="me@sender.example", password="p", kind="smtp", host="h", port=587
    )
    for n in range(1, 4):
        add_lead(conn, n)
    add_lead(conn, 4, no_solicit_text="営業お断り")
    add_lead(conn, 5, email=None, email_source_url=None, form_url="https://f.example.jp/c")
    code, out = run(capsys, "lead", "today")
    d = out["data"]
    assert code == 0 and d["capacity"] == {"email": 10, "form": 0}
    assert d["stock"] == {"email": 3, "form": 1}
    assert d["need"] == {"email": 7, "form": 0} and d["need_total"] == 7
    assert (d["added_today"], d["sendable_today"]) == (5, 4)
    assert (d["max_candidates"], d["remaining_candidates"], d["done"]) == (150, 145, False)

    # 送った・却下したリードは在庫から外れる
    dr = drafts.put_draft(
        conn, {"lead_id": 1, "subject": "s", "body": "b"}, strategy.Limits(40, 500)
    )
    drafts.reject(conn, int(dr["id"]))
    assert run(capsys, "lead", "today")[1]["data"]["stock"]["email"] == 2

    # 全体の上限で枠が絞られ、在庫がそろえば done
    settings.set_value(conn, "daily_cap_total", "2")
    code, out = run(capsys, "lead", "today")
    assert out["data"]["capacity"]["email"] == 2 and out["data"]["done"] is True
    assert out["data"]["reason"] == "送れる枠の分だけ送信対象がそろっています"

    # 調べる上限に達したら、足りなくても done
    settings.set_value(conn, "daily_cap_total", "100")
    path = home.strategy / "targeting.md"
    path.write_text(
        path.read_text("utf-8").replace("- 調べる上限: 150 件", "- 調べる上限: 5 件"), "utf-8"
    )
    code, out = run(capsys, "lead", "today")
    assert out["data"]["done"] is True and out["data"]["reason"] == "今日調べる上限に達しました"
    assert cli.main(["lead", "today"]) == 0
    assert "今日調べる上限に達しました" in capsys.readouterr().out


def test_draft_target_and_stock_follow_the_same_rule(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    """下書きを作る数は「送れる枠 − まだ送っていない下書き」。

    在庫は、下書きを作る候補と同じ条件で数える。
    """
    from salesai import accounts, drafts, leads, strategy
    from tests.conftest import add_lead

    run(capsys, "init")
    conn = db.open_db(home.db)
    accounts.add_account(
        conn, address="me@sender.example", password="p", kind="smtp", host="h", port=587
    )
    add_lead(conn, 1, fit_score=80, fit_reason="x")
    add_lead(conn, 2, fit_score=55, fit_reason="x")
    add_lead(conn, 3, fit_score=20, fit_reason="x")  # 低優先は数えない
    add_lead(conn, 4)  # 未採点は数える
    add_lead(conn, 5, fit_score=90, fit_reason="x")
    leads.set_client_eval(conn, 5, "no")  # 営業対象外は数えない
    drafts.put_draft(conn, {"lead_id": 1, "subject": "s", "body": "b"}, strategy.Limits(40, 500))
    _code, out = run(capsys, "lead", "today")
    d = out["data"]
    assert d["stock"]["email"] == 3 and d["min_score"] == leads.MIN_SEND_SCORE
    assert d["pending_drafts"] == {"email": 1, "form": 0}
    assert d["to_draft"] == {"email": 9, "form": 20} and d["regions"] == []


def test_lead_add_requires_region_when_profile_limits_it(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    """対象の都道府県を決めたプロファイルでは、所在地を確かめられないリードは登録しない。"""
    run(capsys, "init")
    path = home.strategy / "targeting.md"
    path.write_text(
        path.read_text("utf-8").replace(
            "## 地域\n", "## 地域\n- 対象の都道府県: 東京都、神奈川県\n", 1
        ),
        "utf-8",
    )
    base: dict[str, object] = {
        "company": "A",
        "url": "https://a.example.jp",
        "source_url": "https://a.example.jp/",
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
    }
    code, out = run(capsys, "lead", "add", "--data", json.dumps(base))
    assert code == 2 and "region" in out["error"]["details"][0]["error"]["hint"]
    code, out = run(capsys, "lead", "add", "--data", json.dumps({**base, "region": "大阪府"}))
    assert code == 2 and "対象の地域ではありません" in out["error"]["details"][0]["error"]["hint"]
    code, out = run(
        capsys, "lead", "add", "--data", json.dumps({**base, "region": "神奈川県横浜市"})
    )
    assert code == 0
    lead_id = out["data"]["leads"][0]["id"]
    code, out = run(
        capsys, "lead", "update", "--data", json.dumps({"id": lead_id, "region": "未確認"})
    )
    assert code == 2 and out["error"]["code"] == "out_of_region"
    assert run(capsys, "lead", "today")[1]["data"]["regions"] == ["東京都", "神奈川県"]


def test_routine_commands_and_doctor(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    checks = {c["name"]: c for c in run(capsys, "doctor")[1]["data"]["checks"]}
    assert checks["routine"]["level"] == "warn" and "セットアップして" in checks["routine"]["hint"]
    code, out = run(capsys, "routine", "register", "--schedule", "毎日 9:00 に毎日の営業作業")
    assert code == 0 and out["data"]["schedule"] == "毎日 9:00 に毎日の営業作業"
    checks = {c["name"]: c for c in run(capsys, "doctor")[1]["data"]["checks"]}
    assert checks["routine"]["level"] == "ok" and "オン" in checks["routine"]["detail"]
    code, out = run(capsys, "routine", "start")
    assert out["data"]["run"] is True and out["data"]["auto_update"] is True
    rid = str(out["data"]["run_id"])
    code, out = run(capsys, "routine", "finish", "--run-id", rid, "--summary", "登録 5 件")
    assert code == 0 and out["data"]["status"] == "done"
    code, out = run(capsys, "routine", "status")
    assert out["data"]["runs"][0]["summary"] == "登録 5 件"
    assert cli.main(["routine", "status"]) == 0
    assert "定期実行: オン" in capsys.readouterr().out
    from salesai import routine

    conn = db.open_db(home.db)
    routine.set_enabled(conn, False)
    assert run(capsys, "routine", "start")[1]["data"]["run"] is False
    checks = {c["name"]: c for c in run(capsys, "doctor")[1]["data"]["checks"]}
    assert "オフ" in checks["routine"]["detail"]


def test_doctor_keychain_unavailable_is_a_warning(
    home: Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI ツールの制限の中ではキーチェーンが使えない。夜の作業を止めないよう、注意にとどめる。"""
    from salesai import credentials

    run(capsys, "init")
    monkeypatch.setattr(credentials, "selftest", lambda: (False, "KeyringError: denied"))
    code, out = run(capsys, "doctor")
    assert code == 0 and out["data"]["ok"], out
    kc = {c["name"]: c for c in out["data"]["checks"]}["keychain"]
    assert kc["level"] == "warn" and "リスト集めと文面作りは続けられます" in kc["hint"]
