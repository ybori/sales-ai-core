"""通しのシナリオ（開発ドキュメント 5章「通し」）。

コマンドと管理画面だけを使って、リスト収集 → 文面 → 承認 → 送信 → 返信 → レポート → シート → 改善
までを、ダミーのメールサーバーと試験用フォームに対して動かす。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import accounts, cli, db, sender
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import NOT_EXCLUDED, UNCHECKED, FakeClock
from tests.support.forms import LocalForms
from tests.support.mailservers import DummyImap, DummySmtp

USER, PW = "me@sender.example", "app-pass"


def run(capsys: pytest.CaptureFixture[str], *args: str) -> Any:
    code = cli.main([*args, "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out["data"]


def test_full_sales_cycle(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    clock = FakeClock()
    with (
        DummySmtp(username=USER, password=PW) as smtp,
        DummyImap(USER, PW) as imap,
        LocalForms() as forms,
    ):
        # 1. 導入
        run(capsys, "init")
        conn = db.open_db(home.db)
        token = "e2e"
        client = TestClient(
            server.create_app(home, token=token, clock=clock), base_url="http://127.0.0.1"
        )

        def post(url: str, data: dict[str, Any]) -> Any:
            r = client.post(url, data={"csrf_token": token, **data}, follow_redirects=False)
            assert "error=" not in r.headers.get("location", ""), r.headers.get("location")
            return r

        # 2. 初回セットアップ（画面）
        post(
            "/setup/sender",
            {
                "back": "/setup",
                "sender_name": "山田",
                "sender_company": "テスト株式会社",
                "sender_address": "東京都千代田区1-1-1",
                "sender_contact": "03-0000-0000",
                "min_interval_seconds": "60",
            },
        )
        accounts.add_account(
            conn,
            address=USER,
            password=PW,
            kind="smtp",
            host="127.0.0.1",
            port=smtp.port,
            security="plain",
            imap_host="127.0.0.1",
            imap_port=imap.port,
            imap_security="plain",
            now=datetime(2026, 1, 1, tzinfo=UTC),
        )

        # 3. リスト収集（AI がコマンドで登録する）
        leads = [
            {
                "company": "株式会社スクールA",
                "url": "https://school-a.example.jp",
                "source_url": "https://school-a.example.jp/about",
                "category": "A",
                "business": "トレーナー養成スクール",
                "email": "info@school-a.example.jp",
                "email_source_url": "https://school-a.example.jp/contact",
                "fit_score": 85,
                "fit_reason": "業種: 30",
                "evidence_urls": ["https://school-a.example.jp/about"],
            },
            {
                "company": "コーチングB",
                "url": "https://coach-b.example.jp",
                "source_url": "https://coach-b.example.jp",
                "category": "B",
                "business": "コーチング",
                "email": "hello@coach-b.example.jp",
                "email_source_url": "https://coach-b.example.jp/",
                "fit_score": 70,
                "fit_reason": "業種: 28",
            },
            {
                "company": "ジムC",
                "url": "https://gym-c.example.jp",
                "source_url": "https://gym-c.example.jp",
                "category": "C",
                "business": "パーソナルジム3店舗",
                "form_url": forms.url("/normal"),
                "fit_score": 65,
                "fit_reason": "業種: 25",
            },
            {
                "company": "お断りD",
                "url": "https://d.example.jp",
                "source_url": "https://d.example.jp",
                "category": "A",
                "business": "スクール",
                "no_solicit_text": "営業お断り",
            },
        ]
        for item in leads:
            item["memo"] = f"2026年に新しい講座を公開（{item['url']}/news/）"
            item["priority_checks"] = [
                {**c, "met": True, "evidence": "会社概要で確認", "url": item["url"]}
                for c in UNCHECKED
            ]
            item["exclusion_checks"] = NOT_EXCLUDED
        added = run(capsys, "lead", "add", "--data", json.dumps(leads, ensure_ascii=False))
        assert [x["eligibility"] for x in added["leads"]] == ["ok", "ok", "ok", "no_solicit"]

        # 4. クライアント評価（シートから取り込み）
        run(
            capsys,
            "lead",
            "feedback",
            "--data",
            json.dumps(
                [{"id": 1, "evaluation": "営業したい"}, {"id": 2, "evaluation": "条件次第"}],
                ensure_ascii=False,
            ),
        )

        # 5. フォームの対応表と下書き（AI）
        run(
            capsys,
            "form",
            "map-put",
            "--data",
            json.dumps(
                {
                    "lead_id": 3,
                    "form_url": forms.url("/normal"),
                    "fields": [
                        {"selector": "#company", "value": "sender_company"},
                        {"selector": "#name", "value": "sender_name"},
                        {"selector": "#email", "value": "sender_email"},
                        {"selector": "#message", "value": "body"},
                    ],
                    "submit": "#submit",
                    "success_text": "送信完了",
                }
            ),
        )
        targets = run(
            capsys, "lead", "list", "--eligibility", "ok", "--without-draft", "--sort", "score"
        )
        assert [x["id"] for x in targets["leads"]] == [1, 2, 3]
        run(
            capsys,
            "draft",
            "put",
            "--data",
            json.dumps(
                [
                    {
                        "lead_id": 1,
                        "subject": "スクールA様へ",
                        "body": "養成講座についてのご案内です。",
                    },
                    {
                        "lead_id": 2,
                        "subject": "コーチングB様へ",
                        "body": "コーチング事業についてのご案内です。",
                    },
                    {
                        "lead_id": 3,
                        "channel": "form",
                        "subject": "ジムC様へ",
                        "body": "ジム運営についてのご案内です。",
                    },
                ],
                ensure_ascii=False,
            ),
        )

        # 6. 人が画面で編集・承認・再作成依頼
        post(
            "/drafts/1/save",
            {"subject": "スクールA様へのご案内", "body": "養成講座についてご案内します。"},
        )
        post(
            "/drafts/1/approve",
            {"subject": "スクールA様へのご案内", "body": "養成講座についてご案内します。"},
        )
        post("/drafts/2/redo", {"comment": "もっと短く"})
        post("/drafts/3/approve", {})
        redo = run(capsys, "draft", "list", "--status", "redo_requested")
        assert redo["drafts"][0]["redo_comment"] == "もっと短く"
        run(
            capsys,
            "draft",
            "put",
            "--data",
            json.dumps(
                {"draft_id": 2, "subject": "ご案内", "body": "短いご案内です。"}, ensure_ascii=False
            ),
        )
        post("/drafts/2/approve", {})

        # 7. 送信（メールはダミー SMTP、フォームは試験用フォームへ実際に送る）
        report = sender.run(
            conn, clock=clock, sleep=clock.sleep, screenshots_dir=home.data / "screenshots"
        )
        assert sorted(i.result for i in report.items) == ["sent", "sent", "sent"], report.to_dict()
        assert len(smtp.messages) == 2 and len(forms.submissions) == 1
        assert "配信停止の受付先：me@sender.example" in smtp.messages[0].message.get_content()

        # 8. 返信：1件は返信、1件は配信停止
        ids = {
            r["company"]: r["message_id"]
            for r in conn.execute(
                "SELECT l.company, s.message_id FROM sends s JOIN drafts d ON d.id = s.draft_id"
                " JOIN leads l ON l.id = d.lead_id WHERE s.channel = 'email'"
            )
        }
        for company, body in (
            ("株式会社スクールA", "ぜひ話を聞きたいです"),
            ("コーチングB", "配信停止してください"),
        ):
            m = EmailMessage()
            m["From"] = "info@school-a.example.jp" if "A" in company else "hello@coach-b.example.jp"
            m["Subject"] = "Re: ご案内"
            m["In-Reply-To"] = ids[company]
            m.set_content(body)
            imap.deliver(m)
        synced = run(capsys, "replies", "sync")
        assert synced["counts"] == {"reply": 1, "unsubscribe": 1, "bounce": 0, "auto": 0}
        run(
            capsys,
            "deal",
            "set",
            "--data",
            json.dumps(
                {"lead_id": 1, "status": "meeting_set", "next_action": "来週面談"},
                ensure_ascii=False,
            ),
        )
        supp = conn.execute("SELECT value FROM suppressions").fetchall()
        assert ("hello@coach-b.example.jp",) in [tuple(r) for r in supp]

        # 9. レポートとシート
        rep = run(capsys, "report")
        assert rep["funnel"]["mail_sent"] == 2 and rep["funnel"]["form_sent"] == 1
        assert rep["funnel"]["meetings"] == 1 and rep["funnel"]["want_rate"] == 0.5
        sheet = run(capsys, "sheet", "export")
        assert len(sheet["tabs"]["メール管理"]["rows"]) == 2
        assert sheet["tabs"]["フォーム営業管理"]["rows"][0][6] == "送信済み"

        # 10. 改善：営業ロジックを確定し、巻き戻せる。上限はコードで決まっていて変わらない
        msg = home.strategy / "messaging.md"
        msg.write_text(msg.read_text("utf-8").replace("件名: 40", "件名: 25"), "utf-8")
        assert run(capsys, "strategy", "commit", "--note", "件名を短く")["version"] == 2
        assert run(capsys, "strategy", "rollback", "1")["version"] == 1
        assert client.get("/report").status_code == 200
