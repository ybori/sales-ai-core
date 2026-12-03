"""自動送信モード：自動チェックと自動の承認（autosend.py、salesai draft put、管理画面）。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from salesai import autosend, cli, drafts
from salesai.paths import Paths
from tests.conftest import add_lead

MESSAGING = "## 使える実績\n- 導入した養成スクールで、体験会の参加率が1.4倍になった\n## 文字数\n"


def lead(**over: Any) -> dict[str, Any]:
    return {
        "company": "株式会社サンプルジム（Sample GYM）",
        "owner_name": "山田 太郎（代表）",
        "business": "パーソナルジム3店舗",
        "stores": "3店舗",
        **over,
    }


def draft(body: str, subject: str = "ご連絡") -> dict[str, Any]:
    return {"subject": subject, "body_final": body}


def test_check_passes_clean_draft() -> None:
    body = (
        "山田様\n\nサンプルジム様の3店舗の運営を拝見しました。参加率が1.4倍になった例があります。"
    )
    assert autosend.check(draft(body), lead(), MESSAGING) == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("山田様 提供サービスは確認中です", "書きかけの印"),
        ("山田様 {{memo}} を拝見しました", "書きかけの印"),
        ("〇〇様 はじめまして", "相手"),
        ("山田様 導入企業は100社を超えます", "100社"),
        ("山田様 売上が30%伸びました", "30%"),
    ],
)
def test_check_stops_risky_drafts(body: str, expected: str) -> None:
    problems = autosend.check(draft(body), lead(), MESSAGING)
    assert problems and expected in " ".join(problems)


def test_recipient_tokens() -> None:
    assert autosend.recipient_tokens(lead()) == ["サンプルジム", "Sample", "GYM", "山田"]
    assert autosend.recipient_tokens({"company": "株式会社A"}) == []


def run(capsys: pytest.CaptureFixture[str], *args: str) -> Any:
    code = cli.main([*args, "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]


def test_draft_put_auto_approves_only_when_mode_is_on(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    add_lead(conn, 1)
    add_lead(conn, 2)
    good = {
        "lead_id": 1,
        "subject": "株式会社テスト1様へ",
        "body": "株式会社テスト1様の、新工場の開設を拝見しました。",
    }
    out = run(capsys, "draft", "put", "--data", json.dumps(good, ensure_ascii=False))
    d = out["drafts"][0]
    assert d["status"] == "draft" and d["auto_send"] is False and d["approved_by"] == ""

    autosend.set_enabled(conn, True)
    good["lead_id"] = 2
    good["subject"] = "株式会社テスト2様へ"
    good["body"] = "株式会社テスト2様の、新工場の開設を拝見しました。"
    d = run(capsys, "draft", "put", "--data", json.dumps(good, ensure_ascii=False))["drafts"][0]
    assert d["status"] == "approved" and d["approved_by"] == "auto" and d["auto_approved"]
    # チェックで止まったものは承認待ちに残り、理由が残る
    add_lead(conn, 3)
    bad = {"lead_id": 3, "subject": "ご案内", "body": "提供サービスは確認中です。"}
    d = run(capsys, "draft", "put", "--data", json.dumps(bad, ensure_ascii=False))["drafts"][0]
    assert d["status"] == "draft" and not d["auto_approved"]
    assert "確認中" in " ".join(d["auto_check"])
    assert drafts.NO_GROUNDS_USED in d["auto_check"]  # どの会社にも当てはまる文は、自動で承認しない
    # 人が承認すれば approved_by は user。編集で承認待ちに戻ると消える
    assert drafts.approve(conn, int(d["id"]))["approved_by"] == "user"
    from salesai import strategy

    back = drafts.edit(
        conn, int(d["id"]), "件名", "株式会社テスト3様へ。", strategy.Limits(40, 500)
    )
    assert back["status"] == "draft" and back["approved_by"] == ""
    # 定期実行の始まりで、自動送信モードかどうかが分かる
    assert run(capsys, "routine", "start")["auto_send"] is True
    checks = {c["name"]: c for c in run(capsys, "doctor")["checks"]}
    assert "オン" in checks["auto_send"]["detail"]
