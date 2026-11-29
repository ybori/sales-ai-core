"""Google スプレッドシート用の書き出し（クライアント仕様書 9章）。

正本はローカルの DB。ここでは、シートの7つのタブに貼る表（列名と行）を作る。
シートへの書き込みと、シートからのクライアント評価の読み取りは、AI がコネクタで行うか、
管理画面のボタンで .xlsx を書き出し・取り込む。このモジュール自身は外部と通信しない（NFR-02）。

各タブの先頭列は「ID」（リードや下書きの番号）。クライアントがシートに書いた評価を
`salesai lead feedback` で取り込むときの目印にする。
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path
from typing import Any

from salesai import report, settings, strategy
from salesai.errors import SalesAIError, ValidationError
from salesai.leads import CATEGORIES, CLIENT_EVALS, DEAL_STATUSES

UNKNOWN = "未確認"

TABS = (
    "営業リスト",
    "Instagramターゲット",
    "メール管理",
    "フォーム営業管理",
    "返信・商談管理",
    "営業分析",
    "システム設定",
)

ELIGIBILITY_LABELS = {
    "ok": "送信可",
    "no_solicit": "営業お断り",
    "captcha": "CAPTCHAあり",
    "no_contact": "連絡先なし",
    "excluded": "手動で除外",
}
DRAFT_LABELS = {
    "draft": "承認待ち",
    "approved": "承認済み",
    "rejected": "却下",
    "redo_requested": "再作成依頼中",
    "sending": "送信中",
    "sent": "送信済み",
    "failed": "送信失敗",
}
SEND_LABELS = {"pending": "要確認", "sent": "送信済み", "failed": "失敗", "skipped": "送らない"}
REPLY_LABELS = {"reply": "返信", "unsubscribe": "配信停止", "bounce": "不達", "auto": "自動応答"}

Table = dict[str, Any]


def _v(value: Any) -> str:
    """空や NULL は「未確認」にする（推測で埋めない）。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return UNKNOWN
    return str(value)


def _status_of_lead(row: sqlite3.Row) -> str:
    if row["deal_status"] != "none":
        return DEAL_STATUSES[row["deal_status"]]
    if row["send_result"]:
        return SEND_LABELS.get(str(row["send_result"]), str(row["send_result"]))
    if row["draft_status"]:
        return DRAFT_LABELS.get(str(row["draft_status"]), str(row["draft_status"]))
    return "未対応"


_LEAD_SQL = (
    "SELECT l.*,"
    " (SELECT d.status FROM drafts d WHERE d.lead_id = l.id ORDER BY d.id DESC LIMIT 1)"
    "   AS draft_status,"
    " (SELECT s.result FROM sends s JOIN drafts d ON d.id = s.draft_id WHERE d.lead_id = l.id"
    "   AND s.dry_run = 0 ORDER BY s.id DESC LIMIT 1) AS send_result"
    " FROM leads l"
)


def sales_list(conn: sqlite3.Connection, labels: dict[str, str] | None = None) -> Table:
    """① 営業リスト（仕様書 5-2 の収集項目）。"""
    columns = [
        "ID",
        "企業名・屋号",
        "経営者名",
        "事業カテゴリー",
        "事業内容",
        "公式サイト",
        "Instagram",
        "その他SNS",
        "SNS活動状況",
        "年商",
        "従業員数",
        "店舗数",
        "営業用メール",
        "メールの掲載ページ",
        "問い合わせフォーム",
        "営業適合スコア",
        "適合の理由",
        "参考アカウントとの類似性",
        "調査根拠",
        "調査日時",
        "確認状況",
        "送信可否",
        "送信可否の根拠",
        "営業ステータス",
        "クライアント評価",
        "クライアントのコメント",
    ]
    rows = []
    for r in conn.execute(_LEAD_SQL + " ORDER BY l.fit_score IS NULL, l.fit_score DESC, l.id"):
        similarity = (
            f"{r['similarity_score']}点: {r['similarity_reason']}"
            if r["similarity_score"] is not None
            else UNKNOWN
        )
        evidence = "\n".join(filter(None, [r["source_url"], *r["evidence_urls"].split("\n")]))
        rows.append(
            [
                r["id"],
                r["company"],
                _v(r["owner_name"]),
                (labels or CATEGORIES).get(r["category"], r["category"] or UNKNOWN),
                _v(r["business"] or r["memo"]),
                "" if r["source"] == "instagram" and "instagram.com" in r["url"] else r["url"],
                _v(r["instagram_url"]),
                _v(r["other_sns"]),
                _v(r["sns_activity"]),
                _v(r["revenue"]),
                _v(r["employees"]),
                _v(r["stores"]),
                _v(r["email"]),
                _v(r["email_source_url"]),
                _v(r["form_url"]),
                _v(r["fit_score"]),
                _v(r["fit_reason"]),
                similarity,
                evidence,
                r["updated_at"],
                "確認済み" if r["verified"] else UNKNOWN,
                ELIGIBILITY_LABELS.get(r["eligibility"], r["eligibility"]),
                r["eligibility_evidence"],
                _status_of_lead(r),
                CLIENT_EVALS.get(r["client_eval"] or "", ""),
                r["client_eval_note"],
            ]
        )
    return {"columns": columns, "rows": rows}


def instagram_targets(conn: sqlite3.Connection, strategy_dir: Path) -> Table:
    """② Instagram ターゲット（参考アカウントと、AI が見つけた類似アカウント）。"""
    columns = [
        "ID",
        "種別",
        "Instagram URL",
        "アカウント名",
        "経営者・事業者",
        "提供サービス",
        "参考アカウントとの類似理由",
        "類似度",
        "営業適合度",
        "調査元URL",
        "クライアント評価",
        "クライアントのコメント",
    ]
    rows: list[list[Any]] = []
    for url in strategy.reference_accounts(strategy_dir):
        handle = url.rstrip("/").rsplit("/", 1)[-1]
        rows.append(["", "参考", url, "@" + handle, "", "", "", "", "", "", "", ""])
    for r in conn.execute(
        "SELECT * FROM leads WHERE instagram_url IS NOT NULL AND"
        " (source = 'instagram' OR similarity_score IS NOT NULL)"
        " ORDER BY similarity_score IS NULL, similarity_score DESC, id"
    ):
        handle = str(r["instagram_url"]).rstrip("/").rsplit("/", 1)[-1]
        rows.append(
            [
                r["id"],
                "候補",
                r["instagram_url"],
                "@" + handle,
                _v(r["owner_name"] or r["company"]),
                _v(r["business"] or r["memo"]),
                _v(r["similarity_reason"]),
                _v(r["similarity_score"]),
                _v(r["fit_score"]),
                "\n".join(filter(None, [r["source_url"], *r["evidence_urls"].split("\n")])),
                CLIENT_EVALS.get(r["client_eval"] or "", ""),
                r["client_eval_note"],
            ]
        )
    return {"columns": columns, "rows": rows}


def mail_management(conn: sqlite3.Connection) -> Table:
    """③ メール管理。"""
    columns = [
        "ID",
        "営業先",
        "宛先",
        "送信元アカウント",
        "件名",
        "本文",
        "承認状況",
        "送信日時",
        "送信結果",
        "試験モード",
    ]
    rows = []
    for r in conn.execute(
        "SELECT d.id, d.subject, d.body_final, d.status, l.company, l.email, s.result,"
        " s.sent_at, s.dry_run, a.address FROM drafts d JOIN leads l ON l.id = d.lead_id"
        " LEFT JOIN sends s ON s.draft_id = d.id LEFT JOIN accounts a ON a.id = s.account_id"
        " WHERE d.channel = 'email' ORDER BY d.id"
    ):
        sent = r["result"] in ("sent", "pending", "failed")
        rows.append(
            [
                r["id"],
                r["company"],
                _v(r["email"]),
                r["address"] or "",
                r["subject"],
                r["body_final"],
                DRAFT_LABELS.get(r["status"], r["status"]),
                r["sent_at"] if sent else "",
                SEND_LABELS.get(r["result"] or "", ""),
                "はい" if r["dry_run"] else "",
            ]
        )
    return {"columns": columns, "rows": rows}


def form_management(conn: sqlite3.Connection) -> Table:
    """④ フォーム営業管理（フォーム送信は M6。今はフォームの有無と可否を管理する）。"""
    columns = [
        "ID",
        "営業先",
        "フォームURL",
        "営業利用可否",
        "根拠",
        "文章",
        "送信状況",
        "対応履歴",
    ]
    rows = []
    for r in conn.execute(
        "SELECT l.*, (SELECT d.body_final FROM drafts d WHERE d.lead_id = l.id AND"
        " d.channel = 'form' ORDER BY d.id DESC LIMIT 1) AS body,"
        " (SELECT d.status FROM drafts d WHERE d.lead_id = l.id AND d.channel = 'form'"
        " ORDER BY d.id DESC LIMIT 1) AS status FROM leads l WHERE l.form_url IS NOT NULL"
        " ORDER BY l.id"
    ):
        usable = "可" if r["eligibility"] == "ok" else ELIGIBILITY_LABELS.get(r["eligibility"], "")
        rows.append(
            [
                r["id"],
                r["company"],
                r["form_url"],
                usable,
                r["eligibility_evidence"],
                r["body"] or "",
                DRAFT_LABELS.get(r["status"] or "", "未対応"),
                r["deal_note"],
            ]
        )
    return {"columns": columns, "rows": rows}


def deal_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """返信があったか、商談の状況が記録されたリード（最新の返信つき）。"""
    out = []
    for r in conn.execute(
        "SELECT l.id, l.company, l.deal_status, l.next_action, l.deal_note,"
        " (SELECT r.kind FROM replies r JOIN sends s ON s.id = r.send_id JOIN drafts d"
        "  ON d.id = s.draft_id WHERE d.lead_id = l.id ORDER BY r.id DESC LIMIT 1) AS kind,"
        " (SELECT r.snippet FROM replies r JOIN sends s ON s.id = r.send_id JOIN drafts d"
        "  ON d.id = s.draft_id WHERE d.lead_id = l.id ORDER BY r.id DESC LIMIT 1) AS snippet,"
        " (SELECT r.received_at FROM replies r JOIN sends s ON s.id = r.send_id JOIN drafts d"
        "  ON d.id = s.draft_id WHERE d.lead_id = l.id ORDER BY r.id DESC LIMIT 1) AS received"
        " FROM leads l ORDER BY l.id"
    ):
        if r["kind"] is None and r["deal_status"] == "none":
            continue
        out.append(dict(r))
    return out


def replies_and_deals(conn: sqlite3.Connection) -> Table:
    """⑤ 返信・商談管理。"""
    columns = [
        "ID",
        "営業先",
        "返信状況",
        "返信内容",
        "受信日時",
        "商談設定状況",
        "次回対応",
        "成約状況",
        "メモ",
    ]
    rows = []
    for r in deal_rows(conn):
        status = r["deal_status"]
        meeting = (
            DEAL_STATUSES[status]
            if status in ("meeting_set", "proposal")
            else ("商談済み" if status in ("won", "lost") else "")
        )
        closed = {"won": "成約", "lost": "失注"}.get(status, "")
        rows.append(
            [
                r["id"],
                r["company"],
                REPLY_LABELS.get(r["kind"] or "", "返信なし"),
                r["snippet"] or "",
                r["received"] or "",
                meeting,
                r["next_action"],
                closed,
                r["deal_note"],
            ]
        )
    return {"columns": columns, "rows": rows}


def analysis(conn: sqlite3.Connection, labels: dict[str, str] | None = None) -> Table:
    """⑥ 営業分析。"""
    f = report.funnel(conn, include_dry_run=settings.get(conn, "test_mode") == "1", labels=labels)
    rows: list[list[Any]] = [
        ["収集企業数", f["leads"]],
        ["Instagram候補収集数", f["instagram_candidates"]],
        ["クライアント評価済み", f["evaluated"]],
        ["営業先としての適合率（営業したい／評価済み）", f"{f['want_rate']:.1%}"],
        ["メール送信数", f["mail_sent"]],
        ["フォーム送信数", f["form_sent"]],
        ["返信数", f["replies"]],
        ["返信率", f"{f['reply_rate']:.1%}"],
        ["商談獲得数", f["meetings"]],
        ["商談化率", f"{f['meeting_rate']:.1%}"],
        ["成約数", f["won"]],
    ]
    for c in f["by_category"]:
        avg = "" if c["avg_fit_score"] is None else c["avg_fit_score"]
        rows.append(
            [
                f"ターゲット別: {c['key']}",
                f"収集 {c['leads']} / 平均スコア {avg} / 営業したい率 {c['want_rate']:.0%}"
                f" / 商談 {c['meetings']} / 成約 {c['won']}",
            ]
        )
    return {"columns": ["項目", "値"], "rows": rows}


def system_settings(conn: sqlite3.Connection, strategy_dir: Path) -> Table:
    """⑦ システム設定（閲覧用。変更は管理画面と strategy/ で行う）。"""
    from salesai import accounts as accounts_mod
    from salesai import rules

    s = settings.load_send_settings(conn)
    accs = accounts_mod.list_accounts(conn, enabled_only=True)
    days = "・".join("月火水木金土日"[d] for d in sorted(s.window.days))
    rows: list[list[Any]] = [
        [
            "ターゲット条件",
            (strategy_dir / "targeting.md").read_text(encoding="utf-8")
            if (strategy_dir / "targeting.md").is_file()
            else "",
        ],
        ["参考Instagramアカウント", "\n".join(strategy.reference_accounts(strategy_dir))],
        [
            "営業文章の基本方針",
            (strategy_dir / "messaging.md").read_text(encoding="utf-8")
            if (strategy_dir / "messaging.md").is_file()
            else "",
        ],
        ["営業ロジックのバージョン", f"v{strategy.current_version(conn)}"],
        ["送信アドレス数（有効）", len(accs)],
        ["全体の1日上限（実効）", rules.effective_total_cap(s.total_daily_cap, len(accs))],
        ["1アドレスの1日上限（最大）", rules.HARD_MAX_PER_ACCOUNT],
        ["送信時間帯", f"{days} {s.window.start:%H:%M}〜{s.window.end:%H:%M}"],
        ["送信間隔（秒）", rules.effective_min_interval(s.min_interval_seconds)],
        ["試験モード", "オン" if s.test_mode else "オフ"],
    ]
    supp = conn.execute("SELECT value, kind, reason FROM suppressions ORDER BY id").fetchall()
    rows.append(["営業除外リスト（件数）", len(supp)])
    for x in supp:
        rows.append(
            [
                f"除外: {'ドメイン' if x['kind'] == 'domain' else 'アドレス'}",
                f"{x['value']}（{x['reason']}）",
            ]
        )
    return {"columns": ["項目", "内容"], "rows": rows}


def build(conn: sqlite3.Connection, strategy_dir: Path) -> dict[str, Table]:
    labels = strategy.categories(strategy_dir)
    return {
        "営業リスト": sales_list(conn, labels),
        "Instagramターゲット": instagram_targets(conn, strategy_dir),
        "メール管理": mail_management(conn),
        "フォーム営業管理": form_management(conn),
        "返信・商談管理": replies_and_deals(conn),
        "営業分析": analysis(conn, labels),
        "システム設定": system_settings(conn, strategy_dir),
    }


#: 先頭がこれだと、表計算ソフトが数式として実行しうる（営業先のサイトから集めた文字列を守る）
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def write_csv(tabs: dict[str, Table], out_dir: Path) -> list[Path]:
    """タブごとに CSV を書き出す（Google スプレッドシートや Excel で開ける UTF-8 BOM 付き）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, (name, table) in enumerate(tabs.items(), start=1):
        path = out_dir / f"{i}_{name}.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(table["columns"])
            w.writerows([_safe_csv(v) for v in row] for row in table["rows"])
        paths.append(path)
    return paths


def to_xlsx(tabs: dict[str, Table]) -> bytes:
    """7つのタブを1つの Excel 形式（.xlsx）にする。

    Google スプレッドシートの「ファイル → インポート → スプレッドシートを置換」で、
    全タブを一度に入れられる。
    文字列はすべて文字として書く（「=」で始まる文字列も数式にしない）。
    """
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    for default in list(wb.worksheets):  # 最初からある空のシートは使わない
        wb.remove(default)
    for name, table in tabs.items():
        ws = wb.create_sheet(title=name[:31])
        ws.append(list(table["columns"]))
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for row in table["rows"]:
            ws.append([None if v is None else v for v in row])
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        ws.freeze_panes = "A2"
        for i, col in enumerate(table["columns"], start=1):
            longest = max([len(str(col))] + [len(str(r[i - 1] or "")) for r in table["rows"][:200]])
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max(8, longest + 2), 50)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---- クライアント評価の取り込み（シートからダウンロードしたファイル） -----------------------

#: 評価を読むタブ
FEEDBACK_TABS = ("営業リスト", "Instagramターゲット")
#: 取り込むファイルの大きさの上限
FEEDBACK_MAX_BYTES = 5 * 1024 * 1024


def _rows_from_csv(data: bytes) -> list[list[Any]]:
    for enc in ("utf-8-sig", "cp932"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValidationError("unreadable_file", "CSV の文字コードを読めませんでした")
    return [list(r) for r in csv.reader(text.splitlines())]


def _tables_from_file(filename: str, data: bytes) -> dict[str, list[list[Any]]]:
    if len(data) > FEEDBACK_MAX_BYTES:
        raise ValidationError("file_too_large", "ファイルが大きすぎます（5MB まで）")
    name = filename.lower()
    if name.endswith(".csv"):
        return {"CSV": _rows_from_csv(data)}
    if not name.endswith(".xlsx"):
        raise ValidationError(
            "unsupported_file",
            "取り込めるのは .xlsx か .csv です",
            hint="Google スプレッドシートの「ファイル → ダウンロード → Microsoft Excel（.xlsx）」"
            "で保存してください",
        )
    import io
    import zipfile

    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise ValidationError("unreadable_file", "Excel のファイルを読めませんでした") from e
    tables = {
        ws.title: [list(r) for r in ws.iter_rows(values_only=True)]
        for ws in wb.worksheets
        if ws.title in FEEDBACK_TABS
    }
    wb.close()
    if not tables:
        raise ValidationError(
            "no_feedback_tab",
            "「営業リスト」か「Instagramターゲット」のタブが見つかりません",
            hint="営業AI から書き出したシートを、タブの名前を変えずにダウンロードしてください",
        )
    return tables


def read_feedback(filename: str, data: bytes) -> list[dict[str, Any]]:
    """シートのファイルから、評価が入っている行（ID・評価・コメント）を取り出す。"""
    out: list[dict[str, Any]] = []
    for tab, rows in _tables_from_file(filename, data).items():
        header_at = next(
            (i for i, r in enumerate(rows[:5]) if "ID" in [str(c or "").strip() for c in r]), None
        )
        if header_at is None:
            raise ValidationError(
                "no_header", f"「{tab}」に ID・クライアント評価の列が見つかりません"
            )
        header = [str(c or "").strip() for c in rows[header_at]]
        if "クライアント評価" not in header:
            raise ValidationError("no_header", f"「{tab}」に「クライアント評価」の列がありません")
        i_id, i_eval = header.index("ID"), header.index("クライアント評価")
        i_note = (
            header.index("クライアントのコメント") if "クライアントのコメント" in header else None
        )
        for n, row in enumerate(rows[header_at + 1 :], start=header_at + 2):
            cells = list(row) + [None] * len(header)
            evaluation = str(cells[i_eval] or "").strip()
            raw_id = str(cells[i_id] or "").strip()
            if not evaluation or not raw_id:
                continue
            try:
                lead_id = int(float(raw_id))
            except ValueError:
                out.append({"tab": tab, "row": n, "error": f"ID「{raw_id}」が数字ではありません"})
                continue
            note = str(cells[i_note] or "").strip() if i_note is not None else ""
            out.append(
                {"tab": tab, "row": n, "id": lead_id, "evaluation": evaluation, "note": note}
            )
    return out


def apply_feedback(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> dict[str, Any]:
    """読み取った評価を取り込む。取り込めない行は飛ばし、理由を返す。"""
    from salesai.leads import set_client_eval

    done: dict[str, int] = {}
    skipped: list[str] = []
    for it in items:
        where = f"{it['tab']} の {it['row']} 行目"
        if "error" in it:
            skipped.append(f"{where}: {it['error']}")
            continue
        try:
            lead = set_client_eval(conn, it["id"], it["evaluation"], it["note"], actor="client")
        except SalesAIError as e:
            skipped.append(f"{where}: {e.message}")
            continue
        label = CLIENT_EVALS.get(str(lead["client_eval"]), str(lead["client_eval"]))
        done[label] = done.get(label, 0) + 1
    return {"imported": sum(done.values()), "by_evaluation": done, "skipped": skipped}
