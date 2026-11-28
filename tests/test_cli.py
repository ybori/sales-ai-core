"""コマンドの骨格（イシュー #4、#6）。--json の形と終了コードの規約、init と doctor。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from salesai import cli, db
from salesai.paths import Paths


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
        },
        {
            "company": "株式会社B",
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
            {"company": "A", "url": "https://a.example.jp", "source_url": "https://a.jp"},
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
    assert out["data"] == {"found": False}
    # 人向けの表示
    assert cli.main(["account", "detect", "--address", "me@gmail.com"]) == 0
    text = capsys.readouterr().out
    assert "smtp.gmail.com:465" in text and "作成ページ" in text
    assert cli.main(["account", "detect", "--address", "a@example.jp"]) == 0
    assert "注意:" in capsys.readouterr().out
    assert cli.main(["account", "detect", "--address", "nobody"]) == 0
    assert "判別できませんでした" in capsys.readouterr().out


def test_lead_today_counts_against_daily_target(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    """今日登録したリードと送信対象の数を、毎日の収集の目標と比べる。"""
    from tests.conftest import add_lead

    run(capsys, "init")
    conn = db.open_db(home.db)
    for n in range(1, 4):
        add_lead(conn, n)
    add_lead(conn, 4, no_solicit_text="営業お断り")
    code, out = run(capsys, "lead", "today")
    d = out["data"]
    assert code == 0 and d["added"] == 4 and d["sendable"] == 3
    assert d["by_eligibility"] == {"ok": 3, "no_solicit": 1}
    assert d["target"] == {"sendable": 10, "max_candidates": 40}
    assert (d["remaining_sendable"], d["remaining_candidates"], d["done"]) == (7, 36, False)

    path = home.strategy / "targeting.md"
    path.write_text(
        path.read_text("utf-8").replace("- 送信対象: 10 件", "- 送信対象: 3 件"), "utf-8"
    )
    code, out = run(capsys, "lead", "today")
    assert out["data"]["done"] is True and out["data"]["reason"] == "目標に達しました"
    path.write_text(
        path.read_text("utf-8")
        .replace("- 送信対象: 3 件", "- 送信対象: 4 件")
        .replace("- 調べる上限: 40 件", "- 調べる上限: 4 件"),
        "utf-8",
    )
    code, out = run(capsys, "lead", "today")
    assert out["data"]["done"] is True and out["data"]["reason"] == "調べる上限に達しました"
    assert cli.main(["lead", "today"]) == 0
    assert "調べる上限に達しました" in capsys.readouterr().out
