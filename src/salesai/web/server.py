"""管理画面（FastAPI + Jinja2 + htmx）。127.0.0.1 でのみ待ち受ける（NFR-02、T-14）。

- 外部への通信はしない。htmx は static/ に同梱している。
- 他のサイトからの書き込み（CSRF）と DNS リバインディングを防ぐため、
  Host ヘッダーの確認と、起動ごとに作るトークンの確認を行う。
- 承認・却下・再作成依頼・編集は人がこの画面で行う。
"""

from __future__ import annotations

import difflib
import html
import secrets
import sqlite3
import threading
import webbrowser
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from salesai import accounts as accounts_mod
from salesai import db, drafts, formmap, leads, report, rules, sender, sheets, strategy
from salesai import settings as settings_mod
from salesai.clock import Clock, system_clock
from salesai.errors import SalesAIError
from salesai.paths import Paths

#: 待ち受けるアドレス。これ以外は使わない（T-14）
BIND_HOST = "127.0.0.1"
HERE = Path(__file__).parent
PAGE_SIZE = 100
DAY_NAMES = ["月", "火", "水", "木", "金", "土", "日"]


class _Guard:
    """Host ヘッダーと、書き込み時のトークンを確かめる ASGI ミドルウェア。

    本文を読んだら、後段のアプリがもう一度読めるように同じ内容を渡し直す。
    """

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost", "testserver"):
            await Response("許可されていないホストです", status_code=400)(scope, receive, send)
            return
        if scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        body = b""
        more = True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = bool(message.get("more_body"))
        sent = headers.get("x-csrf-token")
        if sent is None and headers.get("content-type", "").startswith(
            "application/x-www-form-urlencoded"
        ):
            values = parse_qs(body.decode("utf-8", errors="replace")).get("csrf_token")
            sent = values[0] if values else None
        if not sent or not secrets.compare_digest(sent, self.token):
            await Response("画面を再読み込みしてから、もう一度操作してください", status_code=403)(
                scope, receive, send
            )
            return
        replayed = False

        async def replay() -> Any:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class _SendJob:
    """画面から始めた送信（本番は送信間隔があるので裏で動かす）。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.last: dict[str, Any] | None = None
        self.error: str = ""


def create_app(paths: Paths, token: str | None = None, clock: Clock = system_clock) -> FastAPI:
    """管理画面を作る。clock はテストで時刻を固定するために渡す。"""
    token = token or secrets.token_urlsafe(32)
    app = FastAPI(title="営業AI 管理画面", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(_Guard, token=token)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(csrf_token=token, day_names=DAY_NAMES)
    job = _SendJob()
    app.state.send_job = job

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = db.open_db(paths.db)
        strategy.ensure_profile(paths.profile, paths.profile_source)
        strategy.ensure_baseline(conn, paths.profile)
        try:
            yield conn
        finally:
            conn.close()

    def render(request: Request, name: str, conn: sqlite3.Connection, **ctx: Any) -> HTMLResponse:
        counts = {
            "queue": conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE status IN ('draft', 'approved')"
            ).fetchone()[0],
            "pending": conn.execute(
                "SELECT COUNT(*) FROM sends WHERE result = 'pending'"
            ).fetchone()[0],
        }
        base = {
            "request": request,
            "counts": counts,
            "setup_done": settings_mod.setup_complete(conn),
            "test_mode": settings_mod.get(conn, "test_mode") == "1",
            "strategy_version": strategy.current_version(conn),
        }
        base.update(ctx)
        return templates.TemplateResponse(request, name, base)

    def needs_setup(conn: sqlite3.Connection) -> RedirectResponse | None:
        if not settings_mod.setup_complete(conn):
            return RedirectResponse("/setup", status_code=303)
        return None

    def flash_redirect(url: str, msg: str = "", error: str = "") -> RedirectResponse:
        from urllib.parse import urlencode

        q = urlencode({k: v for k, v in (("msg", msg), ("error", error)) if v})
        return RedirectResponse(
            f"{url}{'&' if '?' in url else '?'}{q}" if q else url, status_code=303
        )

    # ---- 初回セットアップ -------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        return needs_setup(conn) or RedirectResponse("/queue", status_code=303)

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        return render(
            request,
            "setup.html",
            conn,
            s=settings_mod.get_all(conn),
            accounts=accounts_mod.list_accounts(conn),
            msg=msg,
            error=error,
            hard_max=rules.HARD_MAX_PER_ACCOUNT,
            hard_total=rules.HARD_MAX_TOTAL,
            hard_interval=rules.HARD_MIN_INTERVAL_SECONDS,
        )

    @app.post("/setup/sender")
    async def setup_sender(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        back = str(form.get("back") or "/setup")
        try:
            for key in (
                "sender_name",
                "sender_company",
                "sender_address",
                "sender_contact",
                "daily_cap_total",
                "min_interval_seconds",
                "window_start",
                "window_end",
                "timezone",
            ):
                if key in form:
                    settings_mod.set_value(conn, key, str(form[key]))
            if "window_days_present" in form:
                days = ",".join(str(v) for v in form.getlist("window_days"))
                settings_mod.set_value(conn, "window_days", days)
            if "test_mode_present" in form:
                settings_mod.set_value(conn, "test_mode", "1" if form.get("test_mode") else "0")
        except SalesAIError as e:
            return flash_redirect(back, error=f"{e.message}。{e.hint}")
        return flash_redirect(back, msg="保存しました")

    def _account_from_form(form: Any) -> dict[str, Any]:
        kind = str(form.get("kind") or "gmail")
        out: dict[str, Any] = {
            "address": str(form.get("address") or ""),
            "password": str(form.get("password") or ""),
            "kind": kind,
            "host": str(form.get("host") or ""),
            "port": int(str(form.get("port") or 0) or 0),
            "security": str(form.get("security") or ""),
            "imap_host": str(form.get("imap_host") or ""),
            "imap_port": int(str(form.get("imap_port") or 0) or 0),
            "daily_cap": int(str(form.get("daily_cap") or rules.HARD_MAX_PER_ACCOUNT)),
        }
        return out

    @app.post("/setup/account")
    async def setup_account(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        back = str(form.get("back") or "/setup")
        try:
            acc = accounts_mod.add_account(conn, **_account_from_form(form))
        except (SalesAIError, ValueError) as e:
            msg = (
                f"{e.message}。{e.hint}"
                if isinstance(e, SalesAIError)
                else "数値の欄を確認してください"
            )
            return flash_redirect(back, error=msg)
        return flash_redirect(
            back, msg=f"{acc.address} を登録しました（パスワードはキーチェーンに保存）"
        )

    @app.post("/setup/test", response_class=HTMLResponse)
    async def setup_test(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """接続テスト。登録前の入力値でも、登録済みのアドレスでも試せる。"""
        from salesai import connectivity

        form = await request.form()
        results: list[tuple[str, bool, str]] = []
        account_id = form.get("account_id")
        try:
            if account_id:
                acc = accounts_mod.get_account(conn, int(str(account_id)))
                password = None
            else:
                f = _account_from_form(form)
                if f["kind"] == "gmail":
                    f = {**accounts_mod.GMAIL_DEFAULTS, **{k: v for k, v in f.items() if v}}
                acc = accounts_mod.Account(
                    id=0,
                    address=f["address"],
                    kind=f["kind"],
                    host=str(f["host"]),
                    port=int(f["port"]),
                    security=str(
                        f.get("security") or ("ssl" if int(f["port"]) == 465 else "starttls")
                    ),
                    imap_host=str(f["imap_host"]),
                    imap_port=int(f["imap_port"] or 993),
                    imap_security=str(f.get("imap_security") or "ssl"),
                    daily_cap=0,
                    warmup_stage=0,
                    enabled=True,
                    created_at=datetime.now().astimezone(),
                )
                password = f["password"]
            ok, detail = connectivity.check_smtp(acc, password)
            results.append(("送信（SMTP）", ok, detail))
            if acc.imap_host:
                ok, detail = connectivity.check_imap(acc, password)
                results.append(("受信（IMAP）", ok, detail))
        except (SalesAIError, ValueError) as e:
            results.append(("入力", False, str(e)))
        rows = "".join(
            f'<li class="{"ok" if ok else "ng"}">{html.escape(name)}: '
            f"{'成功' if ok else '失敗'} — {html.escape(detail)}</li>"
            for name, ok, detail in results
        )
        return HTMLResponse(f'<ul class="test-result">{rows}</ul>')

    # ---- 承認待ち ----------------------------------------------------------------------

    def _limits() -> strategy.Limits:
        try:
            return strategy.load_limits(paths.strategy)
        except SalesAIError:
            return strategy.Limits(200, 5000)

    @app.get("/queue", response_class=HTMLResponse)
    def queue(
        request: Request,
        id: int | None = None,
        status: str = "draft",
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        if (r := needs_setup(conn)) is not None:
            return r
        if status not in ("draft", "approved", "redo_requested", "rejected", "failed"):
            status = "draft"
        items = drafts.list_drafts(conn, status=status, limit=PAGE_SIZE)
        current = None
        if id is not None:
            try:
                current = drafts.get_draft(conn, id)
            except SalesAIError:
                current = None
        elif items:
            current = drafts.get_draft(conn, int(items[0]["id"]))
        lead = leads.get_lead(conn, int(current["lead_id"])) if current else None
        cfg = settings_mod.load_send_settings(conn)
        accs = accounts_mod.list_accounts(conn, enabled_only=True)
        optout = accs[0].address if accs else "（送信アドレス）"
        footer = ""
        if cfg.sender.is_complete():
            footer = (
                rules.build_form_footer(cfg.sender)
                if current and current["channel"] == "form"
                else rules.build_footer(cfg.sender, optout)
            )
        body_max = drafts.body_limit(conn, current, _limits()) if current else 0
        tabs = {
            s: conn.execute("SELECT COUNT(*) FROM drafts WHERE status = ?", (s,)).fetchone()[0]
            for s in ("draft", "approved", "redo_requested", "rejected", "failed")
        }
        return render(
            request,
            "queue.html",
            conn,
            items=items,
            current=current,
            lead=lead,
            status=status,
            tabs=tabs,
            footer=footer,
            limits=_limits(),
            body_max=body_max,
            form_map=formmap.get(conn, int(current["lead_id"])) if current else None,
            msg=msg,
            error=error,
            diff_body=_diff(current["body_ai"], current["body_final"]) if current else "",
            diff_subject=_diff(current["subject_ai"], current["subject"]) if current else "",
            job=job,
        )

    @app.post("/drafts/{draft_id}/{action}")
    async def draft_action(
        draft_id: int, action: str, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        status = str(form.get("status") or "draft")
        back = f"/queue?status={status}&id={draft_id}"
        try:
            if action == "save":
                drafts.edit(
                    conn,
                    draft_id,
                    str(form.get("subject") or ""),
                    str(form.get("body") or ""),
                    _limits(),
                )
                msg = "保存しました（承認済みだった場合は、下書きに戻りました）"
            elif action == "approve":
                # 画面の内容に変更があれば、保存してから承認する
                d = drafts.get_draft(conn, draft_id)
                subj, body = form.get("subject"), form.get("body")
                if (
                    subj is not None
                    and body is not None
                    and (
                        drafts._norm(str(subj)) != d["subject"]
                        or drafts._norm(str(body)) != d["body_final"]
                    )
                ):
                    drafts.edit(conn, draft_id, str(subj), str(body), _limits())
                drafts.approve(conn, draft_id)
                msg = "承認しました"
                back = f"/queue?status={status}"
            elif action == "reject":
                drafts.reject(conn, draft_id)
                msg = "却下しました"
                back = f"/queue?status={status}"
            elif action == "redo":
                drafts.request_redo(conn, draft_id, str(form.get("comment") or ""))
                msg = (
                    "再作成を依頼しました。AI に「再作成依頼の下書きを書き直して」と伝えてください"
                )
                back = f"/queue?status={status}"
            else:
                return Response(status_code=404)
        except SalesAIError as e:
            return flash_redirect(back, error=f"{e.message}。{e.hint}".rstrip("。"))
        return flash_redirect(back, msg=msg)

    @app.post("/send/preview", response_class=HTMLResponse)
    def send_preview(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        rep = sender.run(conn, preview=True, clock=clock)
        return templates.TemplateResponse(
            request, "_send_result.html", {"request": request, "rep": rep.to_dict(), "job": job}
        )

    @app.post("/send/start")
    def send_start(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        with job.lock:
            if job.running:
                return flash_redirect(
                    "/queue?status=approved", error="送信中です。終わるまでお待ちください"
                )
            job.running = True
            job.error = ""

        def work() -> None:
            c = db.open_db(paths.db)
            try:
                job.last = sender.run(c, clock=clock).to_dict()
            except Exception as e:  # 画面に出すだけで、落とさない
                job.error = f"{type(e).__name__}: {str(e)[:200]}"
            finally:
                c.close()
                job.running = False

        t = threading.Thread(target=work, daemon=True)
        t.start()
        if settings_mod.get(conn, "test_mode") == "1":
            t.join(timeout=30)
        return flash_redirect("/queue?status=approved", msg="送信を開始しました")

    # ---- リスト ------------------------------------------------------------------------

    @app.get("/leads", response_class=HTMLResponse)
    def leads_page(
        request: Request,
        eligibility: str = "",
        q: str = "",
        category: str = "",
        evaluation: str = "",
        sort: str = "score",
        page: int = 1,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        if (r := needs_setup(conn)) is not None:
            return r
        page = max(page, 1)
        try:
            rows = leads.list_leads(
                conn,
                categories=strategy.categories(paths.strategy),
                eligibility=eligibility or None,
                query=q or None,
                category=category or None,
                client_eval=evaluation or None,
                sort=sort,
                limit=PAGE_SIZE + 1,
                offset=(page - 1) * PAGE_SIZE,
            )
        except SalesAIError as e:
            return flash_redirect("/leads", error=e.message)
        counts = dict(
            conn.execute("SELECT eligibility, COUNT(*) FROM leads GROUP BY eligibility").fetchall()
        )
        return render(
            request,
            "leads.html",
            conn,
            rows=rows[:PAGE_SIZE],
            has_next=len(rows) > PAGE_SIZE,
            page=page,
            eligibility=eligibility,
            q=q,
            category=category,
            evaluation=evaluation,
            sort=sort,
            categories=strategy.categories(paths.strategy),
            evals=leads.CLIENT_EVALS,
            deal_statuses=leads.DEAL_STATUSES,
            elig_labels=sheets.ELIGIBILITY_LABELS,
            error=error,
            counts=counts,
            msg=msg,
        )

    @app.post("/leads/{lead_id}/exclude")
    async def lead_exclude(
        lead_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        leads.exclude_lead(conn, lead_id, str(form.get("reason") or "手動で除外"))
        return flash_redirect("/leads", msg="送信対象から外しました")

    @app.post("/leads/{lead_id}/eval")
    async def lead_eval(
        lead_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        try:
            leads.set_client_eval(
                conn,
                lead_id,
                str(form.get("evaluation") or "") or None,
                str(form.get("note") or ""),
                actor="user",
            )
        except SalesAIError as e:
            return flash_redirect("/leads", error=e.message)
        return flash_redirect(str(form.get("back") or "/leads"), msg="評価を保存しました")

    @app.post("/leads/{lead_id}/deal")
    async def lead_deal(
        lead_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        try:
            leads.set_deal(
                conn,
                lead_id,
                str(form.get("status") or ""),
                str(form.get("next_action") or ""),
                str(form.get("note") or ""),
                actor="user",
            )
        except SalesAIError as e:
            return flash_redirect("/report", error=e.message)
        return flash_redirect(str(form.get("back") or "/report"), msg="商談の状況を保存しました")

    # ---- レポート ----------------------------------------------------------------------

    @app.get("/report", response_class=HTMLResponse)
    def report_page(
        request: Request,
        since: str = "",
        until: str = "",
        account: str = "",
        dry: int | None = None,
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        if (r := needs_setup(conn)) is not None:
            return r
        tz = ZoneInfo(settings_mod.get(conn, "timezone"))

        def parse(v: str) -> datetime | None:
            try:
                d = date.fromisoformat(v)
            except ValueError:
                return None
            return datetime(d.year, d.month, d.day, tzinfo=tz)

        if dry is None:  # 試験モードのあいだは、試験モードの記録も既定で表示する
            dry = 1 if settings_mod.get(conn, "test_mode") == "1" else 0
        data = report.build(
            conn,
            since=parse(since),
            until=parse(until),
            account=account or None,
            include_dry_run=bool(dry),
            labels=strategy.categories(paths.strategy),
        )
        return render(
            request,
            "report.html",
            conn,
            data=data,
            summary=report.summary_text(data),
            since=since,
            until=until,
            account=account,
            dry=dry,
            accounts=accounts_mod.list_accounts(conn),
            pending=sender.pending_sends(conn),
            deals=sheets.deal_rows(conn),
            reply_labels=sheets.REPLY_LABELS,
            deal_statuses=leads.DEAL_STATUSES,
        )

    @app.post("/sends/{send_id}/resolve")
    async def resolve(
        send_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        sender.resolve_pending(conn, send_id, delivered=form.get("delivered") == "1")
        return flash_redirect("/report")

    # ---- ロジック履歴 ------------------------------------------------------------------

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        if (r := needs_setup(conn)) is not None:
            return r
        versions = strategy.list_versions(conn)
        stats = {
            row["key"]: row
            for row in report.build(
                conn, by=("version",), labels=strategy.categories(paths.strategy)
            )["by"]["version"]
        }
        items = []
        prev = None
        for v in versions:
            commit = str(v["git_commit"] or "")
            diff = ""
            if prev and commit:
                try:
                    diff = strategy._git(
                        paths.profile, "diff", f"{prev}..{commit}", "--", "strategy/"
                    )
                except SalesAIError:
                    diff = ""
            items.append({**v, "stats": stats.get(f"v{v['version']}"), "diff": diff})
            prev = commit or prev
        return render(
            request,
            "history.html",
            conn,
            items=list(reversed(items)),
            current=strategy.current_version(conn),
        )

    # ---- 設定 --------------------------------------------------------------------------

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        supp = [dict(r) for r in conn.execute("SELECT * FROM suppressions ORDER BY id DESC")]
        return render(
            request,
            "settings.html",
            conn,
            s=settings_mod.get_all(conn),
            accounts=accounts_mod.list_accounts(conn),
            suppressions=supp,
            msg=msg,
            error=error,
            hard_max=rules.HARD_MAX_PER_ACCOUNT,
            hard_total=rules.HARD_MAX_TOTAL,
            hard_interval=rules.HARD_MIN_INTERVAL_SECONDS,
        )

    @app.post("/settings/account/{account_id}")
    async def settings_account(
        account_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        try:
            action = str(form.get("action") or "update")
            if action in ("enable", "disable"):
                accounts_mod.set_enabled(conn, account_id, action == "enable")
            else:
                fields: dict[str, Any] = {}
                if form.get("daily_cap"):
                    fields["daily_cap"] = int(str(form["daily_cap"]))
                accounts_mod.update_account(
                    conn, account_id, password=str(form.get("password") or "") or None, **fields
                )
        except (SalesAIError, ValueError) as e:
            msg = (
                f"{e.message}。{e.hint}"
                if isinstance(e, SalesAIError)
                else "数値を入力してください"
            )
            return flash_redirect("/settings", error=msg)
        return flash_redirect("/settings", msg="送信アドレスを更新しました")

    @app.post("/settings/suppression")
    async def settings_suppression(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        from salesai.replies import add_suppression

        form = await request.form()
        action = str(form.get("action") or "add")
        if action == "delete":
            row = conn.execute(
                "SELECT * FROM suppressions WHERE id = ?", (int(str(form.get("id") or 0)),)
            ).fetchone()
            if row is not None:
                conn.execute("DELETE FROM suppressions WHERE id = ?", (row["id"],))
                db.audit(conn, "user", "suppression.delete", f"{row['kind']}:{row['value']}")
            return flash_redirect("/settings", msg="停止リストから外しました")
        kind = str(form.get("kind") or "domain")
        value = str(form.get("value") or "").strip().lower()
        if kind == "email" and not rules.is_valid_email(value):
            return flash_redirect("/settings", error="メールアドレスの形式が不正です")
        if kind == "domain":
            value = leads.normalize_domain(value)
            if "." not in value:
                return flash_redirect(
                    "/settings", error="ドメインの形式が不正です（例: example.co.jp）"
                )
        reason = str(form.get("reason") or ("除外ドメイン" if kind == "domain" else "手動で停止"))
        add_suppression(conn, value, kind, reason, actor="user")
        return flash_redirect("/settings", msg="停止リストに追加しました")

    @app.post("/settings/export")
    def settings_export(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        from salesai import export

        path = export.write(conn, paths.exports)
        return flash_redirect("/settings", msg=f"診断ファイルを書き出しました: {path}")

    return app


def _diff(a: str, b: str) -> str:
    """AI案（a）と最終版（b）の差分を HTML で返す。同じなら空。"""
    if a == b:
        return ""
    out: list[str] = []
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out.append(html.escape(a[i1:i2]))
        if op in ("delete", "replace"):
            out.append(f"<del>{html.escape(a[i1:i2])}</del>")
        if op in ("insert", "replace"):
            out.append(f"<ins>{html.escape(b[j1:j2])}</ins>")
    return "".join(out)


def serve(paths: Paths, port: int = 8765, open_browser: bool = True) -> None:
    import uvicorn

    if not paths.db.exists():
        raise SalesAIError(
            "not_initialized", "まだ初期化されていません", hint="salesai init を実行してください"
        )
    app = create_app(paths)
    url = f"http://{BIND_HOST}:{port}/"
    print(f"管理画面: {url}  （終了するには Ctrl+C）", flush=True)
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=BIND_HOST, port=port, log_level="warning", access_log=False)
