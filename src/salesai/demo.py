"""デモ用のデータ（クライアントへのデモンストレーション用）。

すべて架空の事業者で、ドメインは例示用の example.jp だけを使う。実在の会社・人物は含めない。
試験モードを必ずオンにするので、デモの DB からは1通も送られない。
本番の DB（data/salesai.db）とは分けて、data/demo.db に作る（salesai --db data/demo.db demo seed）。

収集 → 採点 → クライアント評価 → 下書き → 承認 → 送信（試験モード）→ 返信 → 商談 → 成約
までがひと通りそろい、管理画面の全画面とスプレッドシートの7タブに中身が入る。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from salesai import accounts, drafts, formmap, leads, replies, sender, settings, strategy
from salesai.errors import StateError
from salesai.paths import Paths

DEMO_ACCOUNT = "demo-sales@demo-sender.example.jp"

SENDER = {
    "sender_name": "営業 太郎（デモ）",
    "sender_company": "デモ株式会社",
    "sender_address": "東京都千代田区丸の内0-0-0（デモ用の架空の住所）",
    "sender_contact": "03-0000-0000 / demo-sales@demo-sender.example.jp",
}

#: 架空の事業者。区分・事業内容・規模・スコアと理由・類似度・クライアント評価を持つ
LEADS: list[dict[str, Any]] = [
    {
        "category": "A",
        "company": "株式会社サンプルトレーナーズアカデミー",
        "slug": "trainers-academy",
        "owner_name": "山本 健（架空）",
        "business": "パーソナルトレーナー養成スクール、開業支援コンサル",
        "sns_activity": "代表が Instagram で週3回発信（デモ）",
        "revenue": "年商1.2億円（会社概要・デモ）",
        "employees": "18名",
        "stores": "2校",
        "fit_score": 86,
        "fit_reason": "業種・事業内容: 30（養成スクール）\n事業規模: 20（年商1億円超）\n"
        "SNS: 18\n相性: 10\n類似: 8",
        "similarity_score": 82,
        "similarity_reason": "トレーナー養成と開業支援の両方を販売",
        "eval": "want",
    },
    {
        "category": "A",
        "company": "株式会社サンプルピラティス協会",
        "slug": "pilates-assoc",
        "owner_name": "佐藤 美咲（架空）",
        "business": "ピラティスインストラクター養成講座",
        "sns_activity": "Instagram・YouTube で講座の様子を発信",
        "revenue": None,
        "employees": "9名",
        "stores": "3スタジオ",
        "fit_score": 74,
        "fit_reason": "業種: 30\n規模: 10（年商は未確認）\nSNS: 16\n相性: 10\n類似: 8",
        "similarity_score": 76,
        "similarity_reason": "インストラクター養成講師。参考事例と同じく養成講座が主力",
        "eval": "want",
    },
    {
        "category": "A",
        "company": "サンプルWebデザイン塾",
        "slug": "webdesign-juku",
        "owner_name": None,
        "business": "Webデザイナー養成のオンラインスクール",
        "sns_activity": "X で毎日発信",
        "revenue": None,
        "employees": None,
        "stores": None,
        "fit_score": 58,
        "fit_reason": "業種: 30\n規模: 0（未確認）\nSNS: 14\n相性: 8\n類似: 6",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": "conditional",
    },
    {
        "category": "B",
        "company": "サンプルコーチング合同会社",
        "slug": "coaching-llc",
        "owner_name": "高橋 誠（架空）",
        "business": "経営者向けコーチング、オンライン講座の販売",
        "sns_activity": "Instagram ライブを毎週配信",
        "revenue": "年商6,000万円（インタビュー記事・デモ）",
        "employees": "4名",
        "stores": None,
        "fit_score": 79,
        "fit_reason": "業種: 28\n規模: 15\nSNS: 18\n相性: 10\n類似: 8",
        "similarity_score": 70,
        "similarity_reason": "発信からオンライン講座へ誘導する導線が参考事例と同じ",
        "eval": "want",
    },
    {
        "category": "B",
        "company": "サンプル語学コーチング",
        "slug": "language-coach",
        "owner_name": "鈴木 花子（架空）",
        "business": "英語コーチング（オンライン）",
        "sns_activity": "Instagram 週1回",
        "revenue": None,
        "employees": "3名",
        "stores": None,
        "fit_score": 52,
        "fit_reason": "業種: 25\n規模: 5\nSNS: 10\n相性: 8\n類似: 4",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": "no",
    },
    {
        "category": "B",
        "company": "サンプル恋愛コンサル",
        "slug": "love-consulting",
        "owner_name": None,
        "business": "恋愛コンサルティング、動画教材の販売",
        "sns_activity": "TikTok と Instagram で発信",
        "revenue": None,
        "employees": None,
        "stores": None,
        "fit_score": 61,
        "fit_reason": "業種: 28\n規模: 0（未確認）\nSNS: 18\n相性: 8\n類似: 7",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": None,
    },
    {
        "category": "C",
        "company": "株式会社サンプルフィットネス",
        "slug": "fitness-group",
        "owner_name": "田中 大輔（架空）",
        "business": "パーソナルジム5店舗の運営、トレーナー研修",
        "sns_activity": "店舗アカウントで毎日投稿",
        "revenue": "年商2.5億円（求人ページ・デモ）",
        "employees": "45名",
        "stores": "5店舗",
        "fit_score": 81,
        "fit_reason": "業種: 30\n規模: 20\nSNS: 14\n相性: 10\n類似: 7",
        "similarity_score": 68,
        "similarity_reason": "ジム経営とトレーナー研修を両方行う",
        "eval": "want",
    },
    {
        "category": "C",
        "company": "サンプル整体院グループ",
        "slug": "seitai-group",
        "owner_name": None,
        "business": "整体院3店舗の運営",
        "sns_activity": "LINE 公式で配信",
        "revenue": None,
        "employees": "12名",
        "stores": "3店舗",
        "fit_score": 55,
        "fit_reason": "業種: 25\n規模: 12\nSNS: 6\n相性: 8\n類似: 4",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": "conditional",
    },
    {
        "category": "C",
        "company": "サンプルビューティーサロン",
        "slug": "beauty-salon",
        "owner_name": "伊藤 由美（架空）",
        "business": "美容サロン4店舗とスクール運営",
        "sns_activity": "代表が Instagram で発信",
        "revenue": None,
        "employees": "20名",
        "stores": "4店舗",
        "fit_score": 72,
        "fit_reason": "業種: 28\n規模: 15\nSNS: 15\n相性: 8\n類似: 6",
        "similarity_score": 60,
        "similarity_reason": "サロン経営と開業スクールを提供",
        "eval": None,
        "form_only": True,
    },
    {
        "category": "other",
        "company": "株式会社サンプルテック",
        "slug": "small-tech",
        "owner_name": None,
        "business": "業務システムの受託開発",
        "sns_activity": None,
        "revenue": "年商1.5億円（会社概要・デモ）",
        "employees": "8名",
        "stores": None,
        "fit_score": 48,
        "fit_reason": "業種: 10\n規模: 20\nSNS: 0（未確認）\n相性: 10\n類似: 0",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": "no",
    },
    {
        "category": "A",
        "company": "サンプル資格スクール",
        "slug": "license-school",
        "owner_name": None,
        "business": "資格取得スクール",
        "sns_activity": None,
        "revenue": None,
        "employees": None,
        "stores": None,
        "fit_score": None,
        "fit_reason": "",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": None,
        "no_solicit_text": "営業目的のご連絡はご遠慮ください",
    },
    {
        "category": "C",
        "company": "サンプルヨガスタジオ",
        "slug": "yoga-studio",
        "owner_name": None,
        "business": "ヨガスタジオ2店舗",
        "sns_activity": "Instagram で発信",
        "revenue": None,
        "employees": None,
        "stores": "2店舗",
        "fit_score": 50,
        "fit_reason": "業種: 25\n規模: 8\nSNS: 10\n相性: 5\n類似: 2",
        "similarity_score": None,
        "similarity_reason": "",
        "eval": None,
        "no_email": True,
    },
]

#: Instagram だけで見つけた候補（公式サイトなし）
INSTAGRAM_ONLY = [
    (
        "sample_trainer_kenta",
        "トレーナー 健太（架空）",
        "パーソナルトレーナー、開業セミナー",
        78,
        "トレーナー活動と開業セミナー。参考事例と事業内容が近い",
    ),
    (
        "sample_pilates_mai",
        "ピラティス講師 舞（架空）",
        "ピラティス講師養成のオンライン講座",
        72,
        "インストラクター養成講座を販売",
    ),
    (
        "sample_gym_owner_ryo",
        "ジムオーナー 亮（架空）",
        "パーソナルジム経営、開業コンサル",
        80,
        "ジム経営と開業支援を両方行う",
    ),
]

DRAFT_BODY = (
    "{company}\nご担当者様\n\n"
    "突然のご連絡失礼いたします。デモ株式会社の営業 太郎（デモ）と申します。\n"
    "{business}の取り組みを拝見し、ご連絡いたしました。\n\n"
    "（ここにクライアントの提供サービスの説明が入ります。デモでは仮の文面です）\n\n"
    "15分ほどオンラインでご紹介させていただけないでしょうか。\n"
    "何卒よろしくお願いいたします。"
)


def _url(slug: str) -> str:
    return f"https://www.{slug}.example.jp/"


def seed(conn: sqlite3.Connection, paths: Paths, *, force: bool = False) -> dict[str, int]:
    """デモ用のデータを入れる。すでにリードがある DB には、force=True でないと入れない。"""
    if conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] and not force:
        raise StateError(
            "demo_db_not_empty",
            "この DB にはすでにデータがあります",
            hint="デモ用の DB（--db data/demo.db）で実行してください。"
            "作り直すときは data/demo.db を消してから実行します",
        )
    strategy.ensure_profile(paths.profile, paths.profile_source)
    strategy.ensure_baseline(conn, paths.profile)
    for k, v in SENDER.items():
        settings.set_value(conn, k, v, actor="demo")
    settings.set_value(conn, "test_mode", "1", actor="demo")
    # デモは曜日・時間に関係なく流れを見せられるようにする（試験モードなので送られない）
    settings.set_value(conn, "window_days", "0,1,2,3,4,5,6", actor="demo")
    settings.set_value(conn, "window_start", "00:00", actor="demo")
    settings.set_value(conn, "window_end", "23:59", actor="demo")
    if not conn.execute("SELECT 1 FROM accounts").fetchone():
        accounts.add_account(
            conn,
            address=DEMO_ACCOUNT,
            password="demo-not-a-real-password",  # noqa: S106 - デモ用（試験モードで送らない）
            kind="smtp",
            host="smtp.demo-sender.example.jp",
            port=587,
            security="starttls",
            now=datetime(2026, 1, 1, tzinfo=UTC),
            actor="demo",
        )

    ids: dict[str, int] = {}
    for d in LEADS:
        base = _url(d["slug"])
        obj: dict[str, Any] = {
            "company": d["company"],
            "url": base,
            "source_url": base + "company/",
            "category": d["category"],
            "owner_name": d["owner_name"],
            "business": d["business"],
            "sns_activity": d["sns_activity"],
            "revenue": d["revenue"],
            "employees": d["employees"],
            "stores": d["stores"],
            "instagram_url": f"https://www.instagram.com/{d['slug'].replace('-', '_')}/",
            "industry": {"A": "スクール", "B": "コンテンツ販売", "C": "ジム・サロン"}.get(
                d["category"], "その他"
            ),
            "region": "東京都",
            "evidence_urls": [base + "company/", base + "contact/"],
            "verified": True,
            "memo": "デモ用の架空の事業者",
        }
        if not d.get("no_email") and not d.get("form_only"):
            obj["email"] = f"info@{d['slug']}.example.jp"
            obj["email_source_url"] = base + "contact/"
        if d.get("form_only") or d.get("no_email"):
            obj["form_url"] = base + "contact/"
        if d.get("no_solicit_text"):
            obj["no_solicit_text"] = d["no_solicit_text"]
        if d["fit_score"] is not None:
            obj["fit_score"] = d["fit_score"]
            obj["fit_reason"] = d["fit_reason"]
        if d["similarity_score"] is not None:
            obj["similarity_score"] = d["similarity_score"]
            obj["similarity_reason"] = d["similarity_reason"]
        lead = leads.add_lead(conn, leads.parse_input(obj), actor="demo", verify=False)
        ids[d["slug"]] = int(lead["id"])
        if d["eval"]:
            leads.set_client_eval(conn, int(lead["id"]), d["eval"], actor="demo")

    for handle, owner, business, sim, reason in INSTAGRAM_ONLY:
        url = f"https://www.instagram.com/{handle}/"
        lead = leads.add_lead(
            conn,
            leads.parse_input(
                {
                    "company": owner,
                    "url": url,
                    "source_url": url,
                    "source": "instagram",
                    "category": "A",
                    "owner_name": owner,
                    "business": business,
                    "similarity_score": sim,
                    "similarity_reason": reason,
                    "fit_score": sim - 10,
                    "fit_reason": f"業種: 28\nSNS: 18\n類似: {sim // 10}\n規模: 未確認",
                    "evidence_urls": [url],
                }
            ),
            actor="demo",
            verify=False,
        )
        ids[handle] = int(lead["id"])

    limits = strategy.load_limits(paths.strategy)
    # フォームで送る相手の対応表（デモ）
    salon = ids["beauty-salon"]
    formmap.put(
        conn,
        {
            "lead_id": salon,
            "form_url": _url("beauty-salon") + "contact/",
            "fields": [
                {"selector": "#company", "value": "sender_company"},
                {"selector": "#name", "value": "sender_name"},
                {"selector": "#email", "value": "sender_email"},
                {"selector": "#message", "value": "body"},
            ],
            "submit": "#submit",
            "success_text": "送信完了",
            "char_limit": 800,
        },
        actor="demo",
    )

    def make_draft(slug: str, channel: str = "email") -> dict[str, Any]:
        d = next(x for x in LEADS if x["slug"] == slug)
        subject = f"{d['company'][:18]}様へのご案内"
        return drafts.put_draft(
            conn,
            {
                "lead_id": ids[slug],
                "channel": channel,
                "subject": subject,
                "body": DRAFT_BODY.format(company=d["company"], business=d["business"]),
            },
            limits,
            actor="demo",
        )

    # 送信済み（試験モード）にする相手を、日をずらして送る
    sent_slugs = [
        "trainers-academy",
        "coaching-llc",
        "fitness-group",
        "seitai-group",
        "webdesign-juku",
    ]
    # 時刻は日本時間の昼に決める（実行した時刻によって送信時間帯の外にならないように）
    start = datetime.now(UTC).replace(hour=1, minute=0, second=0, microsecond=0) - timedelta(
        days=12
    )
    for i, slug in enumerate(sent_slugs):
        d = make_draft(slug)
        drafts.approve(conn, int(d["id"]), actor="demo")
        clock_now = start + timedelta(days=i * 2, hours=1)

        def fixed_clock(t: datetime = clock_now) -> datetime:
            return t

        sender.run(conn, dry_run=True, clock=fixed_clock, sleep=lambda s: None)

    # 返信（試験モードの送信に、返信が来たことにする）
    def reply_to(slug: str, body: str, subject: str = "Re: ご案内", **headers: str) -> None:
        row = conn.execute(
            "SELECT s.message_id FROM sends s JOIN drafts d ON d.id = s.draft_id"
            " WHERE d.lead_id = ?",
            (ids[slug],),
        ).fetchone()
        m = EmailMessage()
        m["From"] = f"info@{slug}.example.jp"
        m["To"] = DEMO_ACCOUNT
        m["Subject"] = subject
        m["In-Reply-To"] = row["message_id"]
        for k, v in headers.items():
            m[k.replace("_", "-")] = v
        m.set_content(body)
        replies.ingest(conn, 1, 9000 + ids[slug], m.as_bytes())

    reply_to("trainers-academy", "資料を拝見したいです。来週オンラインでお話を伺えますか。")
    reply_to("coaching-llc", "ご連絡ありがとうございます。詳細を教えてください。")
    reply_to("seitai-group", "今後のご案内は不要です。配信停止をお願いします。")
    reply_to(
        "fitness-group",
        "ただいま不在にしております。",
        subject="自動返信: ご案内",
        Auto_Submitted="auto-replied",
    )
    leads.set_deal(
        conn, ids["trainers-academy"], "won", "", "デモ：初回面談の後に成約", actor="demo"
    )
    leads.set_deal(
        conn, ids["coaching-llc"], "meeting_set", "来週水曜 14時 オンライン面談", actor="demo"
    )

    # 承認待ち・再作成依頼・フォーム用の下書き
    make_draft("pilates-assoc")
    redo = make_draft("love-consulting")
    drafts.request_redo(
        conn, int(redo["id"]), "もっと短く。教材の特徴に触れてください", actor="demo"
    )
    make_draft("beauty-salon", channel="form")
    make_draft("language-coach")

    return {
        "leads": conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0],
        "drafts": conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0],
        "sends": conn.execute("SELECT COUNT(*) FROM sends").fetchone()[0],
        "replies": conn.execute("SELECT COUNT(*) FROM replies").fetchone()[0],
    }
