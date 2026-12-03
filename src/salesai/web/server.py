"""管理画面（FastAPI + Jinja2 + htmx）。127.0.0.1 でのみ待ち受ける（NFR-02、T-14）。

- 外部への通信はしない。htmx は static/ に同梱している。
- 他のサイトからの書き込み（CSRF）と DNS リバインディングを防ぐため、
  Host ヘッダーの確認と、起動ごとに作るトークンの確認を行う。
- 承認・却下・再作成依頼・編集は人がこの画面で行う。
"""

from __future__ import annotations

import difflib
import html
import json
import os
import re
import secrets
import sqlite3
import threading
import webbrowser
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from salesai import (
    __version__,
    aichat,
    aihelp,
    airun,
    aitools,
    db,
    deliverability,
    drafts,
    formmap,
    leads,
    mailguide,
    onboarding,
    procjob,
    profile_io,
    progress,
    proposals,
    readiness,
    report,
    rules,
    scheduler,
    sender,
    sheets,
    strategy,
    strategy_form,
    terms,
    upgrades,
    workspace,
)
from salesai import accounts as accounts_mod
from salesai import reset as reset_mod
from salesai import routine as routine_mod
from salesai import settings as settings_mod
from salesai.clock import Clock, iso, system_clock
from salesai.errors import SalesAIError
from salesai.paths import Paths

#: 待ち受けるアドレス。これ以外は使わない（T-14）
BIND_HOST = "127.0.0.1"
HERE = Path(__file__).parent
PAGE_SIZE = 100
#: 承認待ちの画面のタブ
QUEUE_STATUSES = ("draft", "approved", "redo_requested", "rejected", "failed", "sent")
DAY_NAMES = ["月", "火", "水", "木", "金", "土", "日"]
#: 下書きの状態（画面に出す名前）
DRAFT_STATUS_LABELS = {
    "draft": "承認待ち",
    "approved": "送信待ち",
    "redo_requested": "作り直し中",
    "rejected": "却下",
    "sending": "送信中",
    "sent": "送信済み",
    "failed": "送信失敗",
}
#: 送信の結果（画面に出す名前）
SEND_RESULT_LABELS = {
    "sent": "送信",
    "would_send": "送信予定",
    "skipped": "送らない",
    "failed": "失敗",
    "already_processed": "処理済み",
    "pending": "要確認",
}
#: 作り直しを頼んだときのお知らせ
REDO_ASKED = (
    "{n} 件の作り直しを頼みました。AI が作り直すと、承認待ちに戻ります"
    "（毎晩の準備か、下の「今すぐ AI に作り直してもらう」）"
)
#: 送信者情報の欄。会社名（屋号）は任意、ほかは空では保存できない（特定電子メール法の表示）
SENDER_KEYS = ("sender_name", "sender_company", "sender_address", "sender_contact")
REQUIRED_SENDER_KEYS = ("sender_name", "sender_address", "sender_contact")
SENDER_KEY_LABELS = {
    "sender_name": "送信者名",
    "sender_company": "会社名",
    "sender_address": "住所",
    "sender_contact": "連絡先",
}
#: 文面の型で使える差し込み項目（画面の説明）
TEMPLATE_FIELD_LABELS = {
    "company": "相手の会社名・屋号",
    "owner_name": "相手の経営者名",
    "business": "相手の事業内容",
    "industry": "相手の業種",
    "region": "相手の所在地",
    "memo": "調査メモ",
    "sender_company": "自分の会社名",
    "sender_name": "自分の名前",
}
#: 設定画面から保存できる項目
FORM_SETTING_KEYS = (
    *SENDER_KEYS,
    "sender_signature",
    "sender_title",
    "sender_url",
    "signature_line",
    "signature_line_custom",
    "tracked_domains",
    "daily_cap_total",
    "daily_cap_forms",
    "min_interval_seconds",
    "window_start",
    "window_end",
    "timezone",
)


def _safe_back(value: object, default: str) -> str:
    """戻り先は、この画面の中のパスだけにする（外のサイトへ飛ばさない）。"""
    back = str(value or "")
    if not back.startswith("/") or back.startswith("//") or "\\" in back:
        return default
    return back


def _next_tries(address: str, results: list[tuple[str, bool, str]]) -> str:
    """接続テストが失敗したとき、そのメールサービスに合った「次に試すこと」を HTML で返す。"""
    from salesai import mailsetup

    smtp_ok, smtp_detail = results[0][1], results[0][2]
    imap_ok = results[1][1] if len(results) > 1 else None
    if smtp_ok and imap_ok is not False:
        return ""
    preset = mailsetup.detect(address)
    troubles = mailsetup.troubles_after_test(preset, smtp_ok, smtp_detail, imap_ok)
    if not troubles:
        return ""
    items = "".join(
        "<li>"
        + html.escape(t.fix)
        + (
            f' <a class="btn small" href="{html.escape(t.url)}" target="_blank"'
            f' rel="noopener noreferrer">{html.escape(t.link_label or "開く")}</a>'
            if t.url
            else ""
        )
        + "</li>"
        for t in troubles
    )
    return f'<div class="next-try"><strong>次に試すこと</strong><ul>{items}</ul></div>'


class _CodeVersion:
    """動いている営業AI の版（pyproject.toml の version）。起動した後に更新されたかを見分ける。

    Git がなくても分かるように、版の番号で比べる（自動更新は版の番号が上がる）。
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.started = self._read()
        self._cached = self.started
        self._at = 0.0

    def _read(self) -> str:
        try:
            text = (self.home / "pyproject.toml").read_text(encoding="utf-8")
        except OSError:
            return ""
        m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        return m.group(1) if m else ""

    def current(self) -> str:
        import time

        if time.monotonic() - self._at > 60:
            self._cached, self._at = self._read(), time.monotonic()
        return self._cached

    def updated(self) -> bool:
        """起動した後に、別の版に更新されたか（自動更新のあと、開き直しを促す）。"""
        now = self.current()
        return bool(self.started and now and now != self.started)


def _error_text(e: SalesAIError) -> str:
    """エラーの文と対処を1つの文にする（句点が重ならないように）。"""
    parts = [p.strip().rstrip("。") for p in (e.message, e.hint) if p and p.strip()]
    return "。".join(parts)


def _localtime(value: object, tz: str = "Asia/Tokyo") -> str:
    """DB の UTC の時刻（ISO 形式）を、画面用に「2026-11-28 12:30」の形にする。"""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%d %H:%M")
    return dt.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")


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
        self.test_mode = False
        #: 送信を始めた時刻（UTC の ISO 形式）。進み具合の数え始め
        self.started_at = ""


def _today_label(now: datetime, tz: str) -> str:
    """ホームの見出しの日付（例「11月29日（土）」）。"""
    local = now.astimezone(ZoneInfo(tz))
    return f"{local.month}月{local.day}日（{'月火水木金土日'[local.weekday()]}）"


#: ホームの「AI に頼む」に出す作業と、その説明
HOME_TASKS = {
    "collect": "今日の上限に届くまで探す。10〜30分",
    "draft": "送れる相手に1社ずつ。数分〜20分",
}
#: 押したときの確かめ（何が起きるか・どのくらいかかるか）
HOME_TASK_CONFIRM = {
    "collect": (
        "AI がリストを集めます。\n\n"
        "営業の設定に合う相手を公開の Web で探し、今日送れる上限に届くまでリストに登録します。"
        "10〜30分ほどかかり、AI のサブスクの利用量を使います。メールは送りません。\n\n始めますか？"
    ),
    "draft": (
        "AI が文面を作ります。\n\n"
        "送れる相手に、文面の型に沿って1社ずつ文面を作ります。"
        "数分〜20分ほどかかり、AI のサブスクの利用量を使います。承認するまで送られません。"
        "\n\n始めますか？"
    ),
}

_URL_RE = re.compile(r"https://[^\s<>\"']+")


def _linkify(text: str) -> Markup:
    """出力の中の https の URL をリンクにする（ほかは文字のまま）。"""
    out: list[str] = []
    last = 0
    for m in _URL_RE.finditer(text):
        out.append(html.escape(text[last : m.start()]))
        url = html.escape(m.group(0))
        out.append(f'<a href="{url}" target="_blank" rel="noopener">{url}</a>')
        last = m.end()
    out.append(html.escape(text[last:]))
    # どの部分も html.escape 済み
    return Markup("".join(out))  # noqa: S704


#: 右下の AI に添える吹き出し（key は、閉じたことを覚える名前）。AI ができないこと（パスワード・
#: 承認・送信・自動送信・利用条件の同意）は勧めない
AI_HINTS: dict[str, dict[str, str]] = {
    "settings-sender": {
        "key": "settings-sender",
        "text": "署名や送信者情報に何を書けばよいか、AI に聞けます",
        "go": "聞いてみる",
        "prompt": "送信者情報の欄に何を書けばよいか、1つずつ教えて",
    },
    "leads-empty": {
        "key": "leads-empty",
        "text": "どんな相手を集めるか、AI に相談できます",
        "go": "相談する",
        "prompt": "どんな相手を集めるとよいか、営業の設定を見て相談したい",
    },
    "queue-drafts": {
        "key": "queue-drafts",
        "text": "「この文面を短くして」など、文面の直しを AI に頼めます",
        "go": "頼んでみる",
        "prompt": "承認待ちの文面を見て、直したほうがよいところを教えて",
    },
    "connect": {
        "key": "connect",
        "text": "AI ツールとつなぐと、分からないことを AI に聞いたり、作業を頼んだりできます",
        "go": "AI ツールとつなぐ",
        "href": "/ai",
    },
}


def create_app(paths: Paths, token: str | None = None, clock: Clock = system_clock) -> FastAPI:
    """管理画面を作る。clock はテストで時刻を固定するために渡す。"""
    token = token or secrets.token_urlsafe(32)
    app = FastAPI(title="営業AI 管理画面", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(_Guard, token=token)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(
        csrf_token=token,
        day_names=DAY_NAMES,
        hard_max=rules.HARD_MAX_PER_ACCOUNT,
        hard_total=rules.HARD_MAX_TOTAL,
        hard_interval=rules.HARD_MIN_INTERVAL_SECONDS,
        hard_forms=rules.HARD_MAX_FORMS_PER_DAY,
        draft_status_labels=DRAFT_STATUS_LABELS,
        send_result_labels=SEND_RESULT_LABELS,
    )
    templates.env.filters["localtime"] = _localtime
    templates.env.filters["linkify"] = _linkify
    # アプリの窓の中で開いているか（外部のページは、アプリがいつものブラウザで開く）
    templates.env.globals["in_app"] = os.environ.get("SALESAI_APP") == "1"
    templates.env.filters["priority_checks"] = leads.priority_list
    templates.env.globals["line_styles"] = rules.LINE_STYLES
    # 更新のあとに古い見た目（CSS）や動き（JS）が残らないよう、版と更新時刻を付けて読み込ませる
    stamp = max(int((HERE / "static" / n).stat().st_mtime) for n in ("app.css", "htmx.min.js"))
    templates.env.globals["asset_v"] = f"{__version__}-{stamp}"
    ai_job = procjob.ProcJob()
    app.state.ai_job = ai_job
    runner = airun.Runner(paths.db, paths.home, clock)
    app.state.ai_runner = runner
    sched = scheduler.Scheduler(paths, runner, clock)
    app.state.scheduler = sched
    code = _CodeVersion(paths.home)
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

    def ai_hint(
        conn: sqlite3.Connection,
        path: str,
        queue: int,
        ai_selected: bool,
        steps: list[dict[str, Any]],
    ) -> dict[str, str] | None:
        """右下の AI に添える吹き出しを1つ選ぶ。

        設定が終わるまでは、次にやることを出し続ける（閉じても、次の画面でまた出す）。
        終わったあとは、困りそうな状態の画面でだけ出す（閉じたら、その画面では二度と出さない）。
        """
        # 次にやることの案内は、ホームにだけ出す（ほかの画面ではボタンにかぶるため。
        # 進み具合は、左の「はじめの準備」に出ている）
        home_page = path in ("/", "/home")
        now = next((st for st in steps if st["now"]), None)
        if now is not None:
            if not home_page:
                return None
            return {
                "key": f"step-{now['key']}",
                "persist": "1",
                # 何番目かは出さない（左の「はじめの準備」は済んだ数なので、飛ばすと食い違う）
                "lead": "次にやること",
                "text": now["name"],
                "sub": now["desc"],
                "go": "続ける",
                "href": "/start",
            }
        if not settings_mod.setup_complete(conn):
            if not home_page:
                return None
            return {
                "key": "sending",
                "persist": "1",
                "lead": "次にやること",
                "text": "送るには、送信者情報と送信アドレスの登録が要ります",
                "go": "登録する",
                "href": "/setup",
            }
        hint: dict[str, str] | None = None
        if path == "/settings" and not all(settings_mod.get(conn, k) for k in REQUIRED_SENDER_KEYS):
            hint = AI_HINTS["settings-sender"]
        elif path == "/leads" and not conn.execute("SELECT 1 FROM leads LIMIT 1").fetchone():
            hint = AI_HINTS["leads-empty"]
        elif path == "/queue" and queue:
            hint = AI_HINTS["queue-drafts"]
        if hint is not None and not ai_selected:
            return AI_HINTS["connect"]
        return hint

    def render(request: Request, name: str, conn: sqlite3.Connection, **ctx: Any) -> HTMLResponse:
        counts = {
            # 人の判断を待っているもの（承認待ち）だけを数える。承認済みは送信の操作で扱う
            "queue": conn.execute("SELECT COUNT(*) FROM drafts WHERE status = 'draft'").fetchone()[
                0
            ],
            # 送信中は pending が正常に生まれるので、止まったもの（要確認）として数えない
            "pending": 0
            if job.running
            else conn.execute("SELECT COUNT(*) FROM sends WHERE result = 'pending'").fetchone()[0],
        }
        base = {
            "request": request,
            "counts": counts,
            "setup_done": settings_mod.setup_complete(conn),
            "test_mode": settings_mod.get(conn, "test_mode") == "1",
            "auto_send": settings_mod.get(conn, "auto_send") == "1",
            "routine_registered": bool(settings_mod.get(conn, "routine_schedule")),
            "strategy_version": strategy.current_version(conn),
            "version": code.started,
            "code_updated": code.updated(),
            "code_new": code.current(),
            "ai_tool_selected": bool(settings_mod.get(conn, "ai_tool")),
            "paused_accounts": [
                a
                for a in accounts_mod.list_accounts(conn, enabled_only=True)
                if a.paused_at(clock())
            ],
        }
        steps = onboarding.steps(conn, paths.strategy)
        finished = sum(1 for st in steps if st["done"] or st["skipped"])
        base["onboard"] = (finished, len(steps), finished == len(steps))
        base["ai_hint"] = ai_hint(
            conn, request.url.path, counts["queue"], bool(base["ai_tool_selected"]), steps
        )
        base.update(ctx)
        return templates.TemplateResponse(request, name, base)

    def flash_redirect(url: str, msg: str = "", error: str = "") -> RedirectResponse:
        from urllib.parse import urlencode

        q = urlencode({k: v for k, v in (("msg", msg), ("error", error)) if v})
        return RedirectResponse(
            f"{url}{'&' if '?' in url else '?'}{q}" if q else url, status_code=303
        )

    # ---- 利用条件への同意（FR-27）-----------------------------------------------------

    @app.middleware("http")
    async def require_terms(request: Request, call_next: Any) -> Response:
        """同意するまでは、どの画面を開いても利用条件の画面を出す。"""
        path = request.url.path
        if (
            request.method == "GET"
            and not path.startswith(("/terms", "/static"))
            and "hx-request" not in request.headers
        ):
            conn = db.open_db(paths.db)
            try:
                ok = terms.agreed(conn)
            finally:
                conn.close()
            if not ok:
                return RedirectResponse("/terms", status_code=303)
        response: Response = await call_next(request)
        return response

    @app.get("/terms", response_class=HTMLResponse)
    def terms_page(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        return render(
            request,
            "terms.html",
            conn,
            agreed_at=terms.agreed_at(conn),
            terms_version=terms.VERSION,
            daily_max=rules.HARD_MAX_PER_ACCOUNT,
        )

    @app.post("/terms")
    def terms_agree(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        terms.agree(conn, clock)
        return RedirectResponse("/", status_code=303)

    # ---- AI ツールと接続（FR-15）---------------------------------------------------------

    CHECK_PROMPT = "営業AI からの接続の確認です。「OK」とだけ答えてください。"

    def ai_job_view(request: Request) -> HTMLResponse:
        job = ai_job.snapshot()
        resp = templates.TemplateResponse(request, "_ai_job.html", {"request": request, "job": job})
        if job.get("label") and not job.get("running") and request.headers.get("HX-Request"):
            # 終わったら画面全体を読み直す（「入っています」やログインのボタンを出すため。
            # 読み直した画面は待ち受けをしないので、繰り返さない）
            resp.headers["HX-Refresh"] = "true"
        return resp

    @app.get("/app/state")
    def app_state(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """アプリが自分を更新してよいかを確かめる（作業の途中で開き直さないため）。"""
        busy = [
            name
            for name, on in (
                ("AI の作業", runner.running),
                ("AI ツールの導入・ログイン", ai_job.running),
                ("送信", job.running),
                ("毎晩の準備", bool(sched.busy)),
            )
            if on
        ]
        return {
            "busy": bool(busy),
            "doing": busy,
            "auto_update": settings_mod.get(conn, "auto_update") == "1",
        }

    @app.get("/ai", response_class=HTMLResponse)
    def ai_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        statuses = [aitools.status(t, workspace=paths.home) for t in aitools.TOOLS]
        return render(
            request,
            "ai.html",
            conn,
            statuses=statuses,
            selected=settings_mod.get(conn, "ai_tool"),
            backup=settings_mod.get(conn, "ai_backup") == "1",
            can_install={t: aitools.install_command(t) is not None for t in aitools.TOOLS},
            docs=aitools.DOCS,
            job=ai_job.snapshot(),
            msg=msg,
            error=error,
        )

    async def _tool(request: Request) -> str | None:
        """画面のボタンから来た AI ツールの名前。知らない値なら None。"""
        form = await request.form()
        value = str(form.get("tool", ""))
        return value if value in aitools.TOOLS else None

    bad_tool = "AI ツールは Claude Code か Codex を選んでください"

    @app.post("/ai/select")
    async def ai_select(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        tool = await _tool(request)
        if tool is None:
            return flash_redirect("/ai", error=bad_tool)
        settings_mod.set_value(conn, "ai_tool", tool)
        if not onboarding.progress(conn, paths.strategy)[2]:
            return flash_redirect("/start", f"{aitools.LABELS[tool]} を使います")
        return flash_redirect("/ai", f"{aitools.LABELS[tool]} を使います")

    @app.post("/ai/backup")
    async def ai_backup(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        """もう片方の AI ツールも併用する（利用枠が上限に達したら引き継ぐ）か。"""
        on = str((await request.form()).get("on", "")) == "1"
        main = settings_mod.get(conn, "ai_tool")
        other = next((t for t in aitools.TOOLS if t != main), "")
        if on:
            if not main or not aitools.status(other, workspace=paths.home).logged_in:
                return flash_redirect(
                    "/ai",
                    error="併用するには、先に両方の AI ツールを入れて、ログインしてください",
                )
            settings_mod.set_value(conn, "ai_backup", "1")
            return flash_redirect(
                "/ai",
                f"{aitools.LABELS[main]} と {aitools.LABELS[other]} を併用します。"
                f"{aitools.LABELS[main]} の利用枠が上限に達したら、"
                f"{aitools.LABELS[other]} が続けます",
            )
        settings_mod.set_value(conn, "ai_backup", "0")
        return flash_redirect(
            "/ai", f"併用をやめました。{aitools.LABELS.get(main, '')} だけを使います"
        )

    @app.post("/ai/install")
    async def ai_install(request: Request) -> Response:
        tool = await _tool(request)
        if tool is None:
            return flash_redirect("/ai", error=bad_tool)
        cmd = aitools.install_command(tool)
        if cmd is None:
            return flash_redirect(
                "/ai", error="この PC では自動で入れられません。公式の案内を開いて入れてください"
            )
        env = {**os.environ, "SALESAI_HOME": str(paths.home), "PYTHONUTF8": "1"}
        if not ai_job.start(f"{aitools.LABELS[tool]} を入れています", cmd, env=env, cwd=paths.home):
            return flash_redirect(
                "/ai", error="ほかの作業が動いています。終わってから試してください"
            )
        return RedirectResponse("/ai", status_code=303)

    @app.post("/ai/login")
    async def ai_login(request: Request) -> Response:
        tool = await _tool(request)
        if tool is None:
            return flash_redirect("/ai", error=bad_tool)
        cmd = aitools.find(tool, workspace=paths.home)
        if cmd is None:
            return flash_redirect("/ai", error=f"{aitools.LABELS[tool]} が入っていません")
        label = f"{aitools.LABELS[tool]} にログインしています（ブラウザが開きます）"
        if not ai_job.start(
            label, [*cmd, *aitools.login_args(tool)], env=aitools.tool_env(cmd), cwd=paths.home
        ):
            return flash_redirect(
                "/ai", error="ほかの作業が動いています。終わってから試してください"
            )
        return RedirectResponse("/ai", status_code=303)

    @app.post("/ai/check")
    async def ai_check(request: Request) -> Response:
        tool = await _tool(request)
        if tool is None:
            return flash_redirect("/ai", error=bad_tool)
        cmd = aitools.find(tool, workspace=paths.home)
        if cmd is None:
            return flash_redirect("/ai", error=f"{aitools.LABELS[tool]} が入っていません")
        args = (
            ["-p", CHECK_PROMPT, "--output-format", "text", "--permission-mode", "dontAsk"]
            if tool == "claude"
            else ["exec", "--skip-git-repo-check", "--sandbox", "read-only", CHECK_PROMPT]
        )
        label = f"{aitools.LABELS[tool]} の接続を確かめています"
        if not ai_job.start(
            label, [*cmd, *args], env=aitools.tool_env(cmd), cwd=paths.home, close_stdin=True
        ):
            return flash_redirect(
                "/ai", error="ほかの作業が動いています。終わってから試してください"
            )
        return RedirectResponse("/ai", status_code=303)

    @app.get("/ai/job", response_class=HTMLResponse)
    def ai_job_status(request: Request) -> HTMLResponse:
        return ai_job_view(request)

    @app.post("/ai/job/input", response_class=HTMLResponse)
    async def ai_job_input(request: Request) -> HTMLResponse:
        form = await request.form()
        ai_job.send(str(form.get("text", ""))[:2000])
        return ai_job_view(request)

    @app.post("/ai/job/stop", response_class=HTMLResponse)
    def ai_job_stop(request: Request) -> HTMLResponse:
        ai_job.stop()
        return ai_job_view(request)

    # ---- 初回セットアップ -------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        _d, _n, complete = onboarding.progress(conn, paths.strategy)
        return RedirectResponse("/home" if complete else "/start", status_code=303)

    # ---- はじめの準備 ------------------------------------------------------------------

    @app.get("/start", response_class=HTMLResponse)
    def start_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        tool = settings_mod.get(conn, "ai_tool")
        chat = aichat.latest_chat(conn)
        current = aichat.current_values(conn, paths.strategy)
        return render(
            request,
            "start.html",
            conn,
            steps=onboarding.steps(conn, paths.strategy),
            ai_label=aitools.LABELS.get(tool, ""),
            sections=aichat.sections(chat) if chat is not None else [],
            preview=aichat.preview_from(conn, current["template"], current["signature"]),
            mail_is_example=_is_example_template(current["template"]),
            mail_chips=aichat.MAIL_CHIPS,
            lead_count=conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0],
            routine_on=routine_mod.enabled(conn),
            schedule_night=settings_mod.get(conn, "schedule_night"),
            collect_confirm=HOME_TASK_CONFIRM["collect"],
            running=runner.running,
            msg=msg,
            error=error,
        )

    def _is_example_template(body: str) -> bool:
        """文面の型が、見本のまま（まだ AI も人も作っていない）か。"""
        example = paths.profile_example / "strategy"
        try:
            got = strategy.list_templates(example)
        except (OSError, SalesAIError):
            return False
        return any(t.body.strip() == body.strip() for t in got)

    @app.post("/start/skip")
    async def start_skip(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        onboarding.skip(conn, str(form.get("key", "")))
        return RedirectResponse("/start", status_code=303)

    @app.post("/start/mail")
    def start_mail(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        onboarding.mark(conn, onboarding.MAIL_KEY)
        return flash_redirect("/start", "メールの文面を決めました")

    @app.post("/start/nightly")
    async def start_nightly(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        on = form.get("action") == "on"
        routine_mod.set_enabled(conn, on)
        onboarding.mark(conn, onboarding.NIGHTLY_KEY)
        _d, _n, complete = onboarding.progress(conn, paths.strategy)
        text = "毎晩の準備をオンにしました" if on else "毎晩の準備はオフのままにしました"
        if complete:
            return flash_redirect("/home", "準備ができました。" + text)
        return flash_redirect("/start", text)

    # ---- ホームと AI への依頼（FR-16）-------------------------------------------------

    def home_numbers(conn: sqlite3.Connection) -> dict[str, Any]:
        now = clock()
        capacity = sender.daily_capacity(conn, now)
        stock = leads.sendable_stock(conn)
        week = iso(now - timedelta(days=7))
        return {
            "capacity": capacity["email"] + capacity["form"],
            "stock": min(stock["email"], capacity["email"]) + min(stock["form"], capacity["form"]),
            "queue": conn.execute("SELECT COUNT(*) FROM drafts WHERE status = 'draft'").fetchone()[
                0
            ],
            "sent_week": conn.execute(
                "SELECT COUNT(*) FROM sends WHERE result = 'sent' AND dry_run = 0 AND sent_at >= ?",
                (week,),
            ).fetchone()[0],
            "replies_week": conn.execute(
                "SELECT COUNT(*) FROM replies WHERE kind = 'reply' AND received_at >= ?", (week,)
            ).fetchone()[0],
        }

    @app.get("/home", response_class=HTMLResponse)
    def home_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        tool = settings_mod.get(conn, "ai_tool")
        return render(
            request,
            "home.html",
            conn,
            numbers=home_numbers(conn),
            today_label=_today_label(clock(), settings_mod.get(conn, "timezone")),
            tasks=[(k, v[0]) for k, v in airun.TASKS.items() if k in HOME_TASKS],
            task_notes=HOME_TASKS,
            task_confirm=HOME_TASK_CONFIRM,
            ai_tool=tool,
            ai_label=aitools.LABELS.get(tool, ""),
            runs=[
                {**r, "outcome": airun.outcome(conn, r, iso(clock()))}
                for r in airun.recent_runs(conn, 5, conversations=False)
            ],
            running=runner.running,
            routine_on=settings_mod.get(conn, "routine_enabled") == "1",
            schedule_night=settings_mod.get(conn, "schedule_night"),
            schedule_morning=settings_mod.get(conn, "schedule_morning"),
            next_times=sched.next_times(conn),
            sched_logs=sched.logs(conn),
            sched_busy=scheduler.JOB_LABELS.get(sched.busy, ""),
            auto_update=settings_mod.get(conn, "auto_update") == "1",
            draft_missing=readiness.draft_blockers(conn, paths.strategy),
            proposal=(prop := proposals.pending(conn)),
            proposal_diff=proposals.diff(paths.profile, prop) if prop else [],
            msg=msg,
            error=error,
        )

    @app.post("/strategy/proposal/{proposal_id}/{action}")
    def strategy_proposal(
        proposal_id: int, action: str, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """改善案（AI の振り返り・アプリの更新）を、人が確定する・見送る（AI 用はない）。"""
        try:
            if action == "apply":
                version = proposals.apply(
                    conn, paths.profile, paths.strategy, proposal_id, now=clock()
                )
                if proposals.get(conn, proposal_id)["kind"] == "system":
                    return flash_redirect(
                        "/home",
                        msg=f"営業の設定を版 {version} に更新しました。"
                        "次に採点する会社から、新しい配点で採点します",
                    )
                n = sum(o.old_version for o in drafts.find_outdated(conn, paths.profile))
                more = (
                    f"承認待ちの {n} 件は前の版で作った文面です。"
                    "承認・送信の画面で書き直しを頼めます"
                    if n
                    else "次に作る文面から、新しい型で作ります"
                )
                return flash_redirect(
                    "/home", msg=f"営業の設定を版 {version} に更新しました。{more}"
                )
            if action == "dismiss":
                proposals.dismiss(conn, proposal_id, now=clock())
                return flash_redirect("/home", msg="改善案を見送りました")
        except SalesAIError as e:
            return flash_redirect("/home", error=_error_text(e))
        raise HTTPException(status_code=404)

    # ---- 営業の設定（FR-18）-----------------------------------------------------------

    @app.get("/strategy", response_class=HTMLResponse)
    def strategy_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        values = strategy_form.read(paths.strategy)
        return render(
            request,
            "strategy.html",
            conn,
            fields=strategy_form.FIELDS,
            values=values,
            blanks=strategy_form.blanks(values),
            categories_example=strategy_form.categories_are_example(
                paths.strategy, paths.profile_example / "strategy"
            ),
            prefectures=strategy_form.PREFECTURES,
            instagram_labels=strategy.INSTAGRAM_LABELS,
            ai_tool=settings_mod.get(conn, "ai_tool"),
            msg=msg,
            error=error,
        )

    # ---- AI と会話して営業の設定を決める -----------------------------------------------------

    def aiset_context(conn: sqlite3.Connection, chat: aichat.Chat) -> dict[str, Any]:
        chat = aichat.refresh(conn, chat, clock)
        msgs = aichat.with_cards(chat, aichat.messages(conn, chat.id))
        pending = aichat.pending_run(conn, chat.id)
        thinking = ""
        if pending:
            row = conn.execute(
                "SELECT e.text FROM ai_run_events e JOIN ai_chat_messages m ON m.run_id = e.run_id"
                " WHERE m.chat_id = ? ORDER BY e.id DESC LIMIT 1",
                (chat.id,),
            ).fetchone()
            thinking = progress.activity(str(row[0])) if row else ""
            if thinking in ("作業しています", "準備しています"):
                thinking = ""
        return {
            "chat": chat,
            "msgs": msgs,
            "pending": pending,
            "thinking": thinking,
            "sections": aichat.sections(chat),
            "done": aichat.chat_done(chat),
            "preview": aichat.mail_preview(conn, chat),
            "status_labels": aichat.STATUS_LABELS,
            "ai_label": aitools.LABELS.get(chat.tool, ""),
            "mail_chips": aichat.MAIL_CHIPS,
        }

    def aiset_view(
        request: Request,
        conn: sqlite3.Connection,
        chat: aichat.Chat,
        msg: str = "",
        error: str = "",
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "_ai_setup.html",
            {"request": request, **aiset_context(conn, chat), "msg": msg, "error": error},
        )

    @app.get("/strategy/ai", response_class=HTMLResponse)
    def aiset_page(
        request: Request,
        new: int = 0,
        focus: str = "",
        file: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        chat = None if new else aichat.latest_chat(conn)
        tool = settings_mod.get(conn, "ai_tool")
        if chat is None or (chat.tool != tool and tool):
            try:
                chat = aichat.start_chat(conn, tool, paths.strategy, clock)
            except SalesAIError as e:
                return flash_redirect("/settings#ai-tool", error=_error_text(e))
        if focus == "mail":
            # 「文面の型」の画面から：開いていた型を AI と話して直す
            try:
                aichat.revise_mail(conn, runner, chat, paths.strategy, clock, template_file=file)
            except SalesAIError as e:
                return flash_redirect("/templates", error=_error_text(e))
            return RedirectResponse("/strategy/ai", status_code=303)
        return render(request, "ai_setup.html", conn, **aiset_context(conn, chat))

    def chat_or_404(conn: sqlite3.Connection, chat_id: int) -> aichat.Chat:
        try:
            return aichat.get_chat(conn, chat_id)
        except SalesAIError as e:
            raise HTTPException(404) from e

    @app.get("/strategy/ai/{chat_id}/part", response_class=HTMLResponse)
    def aiset_part(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        return aiset_view(request, conn, chat_or_404(conn, chat_id))

    @app.get("/strategy/ai/{chat_id}/thinking", response_class=HTMLResponse)
    def aiset_thinking(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """考えている間は、この1行だけを書き換える（会話の全体を描き直すと、ちらつくため）。
        答えが出たら、会話の全体を1回だけ読み直させる。"""
        chat = chat_or_404(conn, chat_id)
        ctx = aiset_context(conn, chat)
        if not ctx["pending"]:
            return HTMLResponse("", headers={"HX-Trigger": "aiset-refresh"})
        return templates.TemplateResponse(
            request, "_ai_setup_thinking.html", {"request": request, **ctx}
        )

    @app.post("/strategy/ai/{chat_id}/say", response_class=HTMLResponse)
    async def aiset_say(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        chat = chat_or_404(conn, chat_id)
        try:
            aichat.say(conn, runner, chat, str(form.get("text", "")), clock)
        except SalesAIError as e:
            return aiset_view(request, conn, chat, error=_error_text(e))
        return aiset_view(request, conn, chat)

    @app.post("/strategy/ai/{chat_id}/field", response_class=HTMLResponse)
    async def aiset_field(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        chat = chat_or_404(conn, chat_id)
        try:
            aichat.edit_field(
                conn, chat, str(form.get("key", "")), str(form.get("value", "")), clock
            )
        except SalesAIError as e:
            return aiset_view(request, conn, chat, error=_error_text(e))
        return aiset_view(request, conn, chat)

    @app.post("/strategy/ai/{chat_id}/save", response_class=HTMLResponse)
    async def aiset_save(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        chat = chat_or_404(conn, chat_id)
        try:
            version = aichat.save_card(conn, runner, chat, paths.profile, paths.strategy, clock)
        except SalesAIError as e:
            return aiset_view(request, conn, chat, error=_error_text(e))
        done = f"保存しました（営業の設定 v{version}）" if version else "保存しました"
        return aiset_view(request, conn, chat, msg=done)

    @app.post("/strategy/ai/{chat_id}/fix", response_class=HTMLResponse)
    async def aiset_fix(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        chat = chat_or_404(conn, chat_id)
        try:
            version = aichat.fix_field(
                conn,
                chat,
                str(form.get("key", "")),
                str(form.get("value", "")),
                paths.profile,
                paths.strategy,
                clock,
            )
        except SalesAIError as e:
            return aiset_view(request, conn, chat, error=_error_text(e))
        done = f"直して保存しました（営業の設定 v{version}）" if version else "変わっていません"
        return aiset_view(request, conn, chat, msg=done)

    @app.post("/strategy/ai/{chat_id}/apply", response_class=HTMLResponse)
    def aiset_apply(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        chat = chat_or_404(conn, chat_id)
        try:
            version = aichat.apply_stage(conn, chat, paths.profile, paths.strategy, clock)
        except SalesAIError as e:
            return aiset_view(request, conn, chat, error=_error_text(e))
        done = f"反映しました（営業の設定 v{version}）" if version else "反映しました"
        return aiset_view(request, conn, chat, msg=done)

    @app.post("/strategy/ai/{chat_id}/stage", response_class=HTMLResponse)
    async def aiset_stage(
        request: Request, chat_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        chat = chat_or_404(conn, chat_id)
        try:
            stage = int(str(form.get("stage", "0")))
        except ValueError:
            stage = chat.stage
        before = chat.stage
        chat = aichat.set_stage(conn, chat, stage, clock)
        if chat.stage == aichat.MAIL_STAGE and before != aichat.MAIL_STAGE:
            # 文面と署名は、AI から案を出す
            try:
                aichat.say(conn, runner, chat, aichat.DRAFT_REQUEST, clock, show=False)
            except SalesAIError as e:
                return aiset_view(request, conn, chat, error=_error_text(e))
        return aiset_view(request, conn, chat)

    @app.get("/strategy/export")
    def strategy_export(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        version = strategy.current_version(conn)
        data = json.dumps(
            profile_io.export(paths.strategy, version, clock()), ensure_ascii=False, indent=2
        )
        name = profile_io.export_name(version, clock())
        return Response(
            data.encode("utf-8"),
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
        )

    @app.post("/strategy/import", response_class=HTMLResponse)
    async def strategy_import(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        upload = form.get("file")
        try:
            if upload is None or isinstance(upload, str) or not upload.filename:
                raise SalesAIError("no_file", "ファイルを選んでください")
            data = await upload.read(profile_io.MAX_BYTES + 1)
            version = profile_io.import_files(
                conn, paths.profile, paths.strategy, data, now=clock()
            )
        except SalesAIError as e:
            return HTMLResponse(f'<p class="flash ng">{html.escape(_error_text(e))}</p>')
        if version is None:
            return HTMLResponse('<p class="flash ok">今の営業の設定と同じ内容でした</p>')
        return HTMLResponse(
            f'<p class="flash ok">読み込んで v{version} にしました。'
            "画面を再読み込みすると反映されます</p>"
        )

    @app.post("/strategy")
    async def strategy_save(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        data: dict[str, str | list[str]] = {k: str(v) for k, v in form.items()}
        data["regions"] = [str(v) for v in form.getlist("regions")]
        try:
            version = strategy_form.save(conn, paths.profile, paths.strategy, data, now=clock())
        except SalesAIError as e:
            return flash_redirect("/strategy", error=_error_text(e))
        if version is None:
            return flash_redirect("/strategy", "変更はありませんでした")
        return flash_redirect("/strategy", f"保存しました（営業ロジック v{version}）")

    @app.post("/schedule")
    async def schedule_save(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        try:
            for key in ("schedule_night", "schedule_morning"):
                settings_mod.set_value(conn, key, str(form.get(key, "")))
        except SalesAIError as e:
            return flash_redirect("/settings", error=_error_text(e))
        return flash_redirect("/settings", "毎晩の準備の時刻を変えました")

    @app.post("/replies/sync")
    async def replies_sync(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """返信を確認する（パスワードが要るので、AI に頼まず営業AI が自分で行う）。"""
        from salesai import replies

        result = replies.sync(conn)
        c = result.counts
        text = (
            f"返信を確認しました（取り込み {result.fetched} 通：返信 {c.get('reply', 0)}"
            f"・配信停止 {c.get('unsubscribe', 0)}・不達 {c.get('bounce', 0)}）"
        )
        if result.errors:
            return flash_redirect("/home", text, error=" / ".join(result.errors)[:300])
        return flash_redirect("/home", text)

    @app.post("/ai/run")
    async def ai_run(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        form = await request.form()
        task = str(form.get("task", ""))
        screen = str(form.get("screen", ""))[:100]
        question = str(form.get("question", ""))[:4000]
        back = str(form.get("back", "/home"))
        if not back.startswith("/") or back.startswith("//"):
            back = "/home"
        if task == "ask":
            # 質問は右下の AI の会話で、読むだけで答える（作業は確かめてから）
            try:
                aihelp.say(conn, runner, paths.strategy, question, screen, clock)
            except SalesAIError as e:
                return flash_redirect(back, error=_error_text(e))
            sep = "&" if "?" in back else "?"
            return RedirectResponse(f"{back}{sep}ai=open", status_code=303)
        if task == "draft" and (missing := readiness.draft_blockers(conn, paths.strategy)):
            return flash_redirect(
                back,
                error="文面を作る前に、次を入れてください: " + " / ".join(m.text for m in missing),
            )
        try:
            run_id = runner.start(settings_mod.get(conn, "ai_tool"), task, screen, question)
        except SalesAIError as e:
            return flash_redirect(back, error=_error_text(e))
        # 進み具合のバーのために、始めたときの今日の目標を残す
        goal, note = progress.goal_for(conn, task, clock())
        if goal or note:
            with conn:
                conn.execute(
                    "UPDATE ai_runs SET goal = ?, goal_note = ? WHERE id = ?", (goal, note, run_id)
                )
        return RedirectResponse(f"/ai/runs/{run_id}", status_code=303)

    # ---- 右下の AI（その場で続けて話せる会話）---------------------------------------------

    def aihelp_view(request: Request, conn: sqlite3.Connection, error: str = "") -> HTMLResponse:
        tool = settings_mod.get(conn, "ai_tool")
        thread = aihelp.latest_thread(conn)
        msgs: list[dict[str, Any]] = []
        pending = False
        if thread is not None and thread["tool"] == tool:
            aihelp.refresh(conn, thread["id"], clock)
            msgs = aihelp.messages(conn, thread["id"])
            pending = aihelp.pending(conn, thread["id"])
        do_runs = {m["done_run_id"] for m in msgs if m.get("done_run_id")}
        outcomes = {}
        for rid in do_runs:
            run = airun.get_run(conn, int(rid))
            if run is not None and run["status"] != "running":
                outcomes[rid] = airun.outcome(conn, run, iso(clock()))
        last_id = aihelp.last_turn_id(conn, thread["id"]) if thread is not None else 0
        return templates.TemplateResponse(
            request,
            "_ai_help.html",
            {
                "request": request,
                "msgs": msgs,
                "pending": pending,
                "do_runs": do_runs,
                "outcomes": outcomes,
                "last_id": last_id,
                "error": error,
                "screen_title": "この画面",
            },
        )

    @app.get("/ai/help/thinking", response_class=HTMLResponse)
    def aihelp_thinking(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        """待っている間は「考えています…」の1行だけを書き換え、答えが出たら全体を読み直させる。"""
        thread = aihelp.latest_thread(conn)
        if thread is None or not aihelp.pending(conn, thread["id"]):
            return HTMLResponse("", headers={"HX-Trigger": "aihelp-refresh"})
        msgs = aihelp.messages(conn, thread["id"])
        running = [m for m in msgs if m.get("run_status") == "running"]
        m = running[-1] if running else {}
        doing = any(x.get("done_run_id") == m.get("run_id") for x in msgs)
        text = ("作業しています…" if doing else "考えています…") + (
            f"（{m['run_last']}）" if m.get("run_last") else ""
        )
        return HTMLResponse(html.escape(text))

    @app.get("/ai/help/part", response_class=HTMLResponse)
    def aihelp_part(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        return aihelp_view(request, conn)

    @app.post("/ai/help/say", response_class=HTMLResponse)
    async def aihelp_say(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        try:
            aihelp.say(
                conn,
                runner,
                paths.strategy,
                str(form.get("text", "")),
                str(form.get("screen", ""))[:100],
                clock,
            )
        except SalesAIError as e:
            return aihelp_view(request, conn, error=_error_text(e))
        return aihelp_view(request, conn)

    @app.post("/ai/help/do", response_class=HTMLResponse)
    async def aihelp_do(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        form = await request.form()
        try:
            aihelp.do_action(conn, runner, int(str(form.get("message_id", "0")) or 0), clock)
        except (SalesAIError, ValueError) as e:
            text = _error_text(e) if isinstance(e, SalesAIError) else "実行できる作業がありません"
            return aihelp_view(request, conn, error=text)
        return aihelp_view(request, conn)

    @app.post("/ai/help/stop", response_class=HTMLResponse)
    def aihelp_stop(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        thread = aihelp.latest_thread(conn)
        if thread is not None and aihelp.pending(conn, thread["id"]):
            runner.stop()
            runner.wait(10)
        return aihelp_view(request, conn)

    @app.post("/ai/help/new", response_class=HTMLResponse)
    def aihelp_new(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        thread = aihelp.latest_thread(conn)
        if thread is not None and aihelp.pending(conn, thread["id"]):
            return aihelp_view(request, conn, error="AI が答えています。終わってから押してください")
        aihelp.new_thread(conn, settings_mod.get(conn, "ai_tool"), clock)
        return aihelp_view(request, conn)

    def run_context(conn: sqlite3.Connection, run: dict[str, Any]) -> dict[str, Any]:
        now = iso(clock())
        outcome = airun.outcome(conn, run, now)
        return {"run": run, "outcome": outcome, "prog": progress.view(run, outcome, now)}

    def run_or_404(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
        run = airun.get_run(conn, run_id)
        if run is None:
            raise HTTPException(404)
        found: dict[str, Any] = run
        return found

    @app.get("/ai/runs/{run_id}", response_class=HTMLResponse)
    def ai_run_page(
        request: Request, run_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        run = run_or_404(conn, run_id)
        return render(request, "ai_run.html", conn, **run_context(conn, run))

    @app.get("/ai/runs/{run_id}/part", response_class=HTMLResponse)
    def ai_run_part(
        request: Request, run_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        run = run_or_404(conn, run_id)
        return templates.TemplateResponse(
            request, "_ai_run.html", {"request": request, **run_context(conn, run)}
        )

    @app.post("/ai/runs/{run_id}/stop", response_class=HTMLResponse)
    def ai_run_stop(
        request: Request, run_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        run = run_or_404(conn, run_id)
        if run["status"] == "running":
            runner.stop()
            runner.wait(10)
        run = run_or_404(conn, run_id)
        return templates.TemplateResponse(
            request, "_ai_run.html", {"request": request, **run_context(conn, run)}
        )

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
            routine_registered=bool(settings_mod.get(conn, "routine_schedule")),
        )

    def _footer_sample(conn: sqlite3.Connection, values: dict[str, str]) -> tuple[str, str]:
        """入力中の送信者情報から、メールの末尾の見本を作る（保存はしない）。

        空の欄は（会社名）のように見せる。直す点があれば、その一言も返す。
        """
        from dataclasses import replace as _replace

        base = settings_mod.load_send_settings(conn).sender
        fields = {
            "company": ("sender_company", "（会社名）"),
            "name": ("sender_name", "（名前）"),
            "address": ("sender_address", "（住所）"),
            "contact": ("sender_contact", "（連絡先）"),
            "title": ("sender_title", ""),
            "url": ("sender_url", ""),
            "signature": ("sender_signature", ""),
            "line": ("signature_line", "thin"),
            "line_custom": ("signature_line_custom", ""),
        }
        problem = ""
        sample: dict[str, str] = {}
        for attr, (key, blank) in fields.items():
            raw = values.get(key, getattr(base, attr))
            try:
                value = settings_mod.validate(key, raw) if raw.strip() else ""
            except SalesAIError as e:
                problem = problem or e.message
                value = ""
            sample[attr] = value or blank
        accs = accounts_mod.list_accounts(conn, enabled_only=True)
        optout = accs[0].address if accs else "（送信アドレス）"
        footer = rules.build_footer(_replace(base, **sample), optout).strip("\n")
        return footer, problem

    @app.post("/sender/preview", response_class=HTMLResponse)
    async def sender_preview(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> HTMLResponse:
        form = await request.form()
        footer, problem = _footer_sample(conn, {k: str(v) for k, v in form.items()})
        return templates.TemplateResponse(
            request,
            "_footer_sample.html",
            {"request": request, "footer_sample": footer, "footer_problem": problem},
        )

    @app.post("/setup/sender")
    async def setup_sender(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        back = _safe_back(form.get("back"), "/setup")
        # 先に全部の値を確かめ、1つでも不正なら何も保存しない（途中まで保存されるのを防ぐ）
        values: dict[str, str] = {}
        try:
            for key in FORM_SETTING_KEYS:
                if key in form:
                    value = str(form[key])
                    if key in REQUIRED_SENDER_KEYS and not value.strip():
                        return flash_redirect(
                            back, error=f"{SENDER_KEY_LABELS[key]}を入力してください"
                        )
                    values[key] = settings_mod.validate(key, value)
            if "window_days_present" in form:
                days = ",".join(str(v) for v in form.getlist("window_days"))
                if not days:
                    return flash_redirect(back, error="送信する曜日を1つ以上選んでください")
                values["window_days"] = settings_mod.validate("window_days", days)
            if "test_mode_present" in form:
                values["test_mode"] = "1" if form.get("test_mode") == "1" else "0"
            if "link_tracking_present" in form:
                values["link_tracking"] = "1" if form.get("link_tracking") else "0"
            for key, value in values.items():
                settings_mod.set_value(conn, key, value)
        except SalesAIError as e:
            return flash_redirect(back, error=_error_text(e))
        if values.keys() == {"test_mode"}:
            mode = "試験モード" if values["test_mode"] == "1" else "本番モード"
            return flash_redirect(back, msg=f"{mode}にしました")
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
        back = _safe_back(form.get("back"), "/setup")
        try:
            acc = accounts_mod.add_account(conn, **_account_from_form(form))
        except (SalesAIError, ValueError) as e:
            msg = (
                _error_text(e)
                if isinstance(e, SalesAIError)
                else "ポート番号と1日上限は数字で入力してください"
            )
            return flash_redirect(back, error=msg)
        return flash_redirect(
            back, msg=f"{acc.address} を登録しました（パスワードはキーチェーンに保存）"
        )

    @app.post("/setup/detect")
    async def setup_detect(request: Request) -> Response:
        """メールアドレスから送信・受信の設定を判別して返す（登録画面の自動入力）。

        アドレスを URL に載せないよう POST で受け取る。
        """
        from salesai import mailsetup

        form = await request.form()
        preset = mailsetup.detect(str(form.get("address") or ""))
        if preset is None:
            return JSONResponse(mailsetup.unknown_guide())
        return JSONResponse({"found": True, **preset.to_dict()})

    @app.post("/setup/test", response_class=HTMLResponse)
    async def setup_test(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """接続テスト。登録前の入力値でも、登録済みのアドレスでも試せる。"""
        from salesai import connectivity

        form = await request.form()
        results: list[tuple[str, bool, str]] = []
        account_id = form.get("account_id")
        address = ""
        try:
            if account_id:
                acc = accounts_mod.get_account(conn, int(str(account_id)))
                password = None
            else:
                f = _account_from_form(form)
                if not f["address"] or not f["password"]:
                    raise SalesAIError(
                        "missing_input", "メールアドレスとパスワードを入力してください"
                    )
                if f["kind"] == "smtp" and (not f["host"] or not f["port"]):
                    raise SalesAIError(
                        "missing_input",
                        "SMTP のホストとポートを入力してください",
                        hint="「SMTP / IMAP の詳細」を開いて入力します",
                    )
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
                password = accounts_mod.normalize_password(f["kind"], f["password"])
            address = acc.address
            ok, detail = connectivity.check_smtp(acc, password)
            results.append(("送信（SMTP）", ok, detail))
            if acc.imap_host:
                ok, detail = connectivity.check_imap(acc, password)
                results.append(("受信（IMAP）", ok, detail))
        except SalesAIError as e:
            results.append(("入力", False, _error_text(e)))
        except ValueError:
            results.append(("入力", False, "ポート番号は数字で入力してください"))
        rows = "".join(
            f'<li class="{"ok" if ok else "ng"}">{html.escape(name)}: '
            f"{'成功' if ok else '失敗'} — {html.escape(detail)}</li>"
            for name, ok, detail in results
        )
        out = f'<ul class="test-result">{rows}</ul>'
        if address and results and results[0][0] == "送信（SMTP）":
            out += _next_tries(address, results)
        return HTMLResponse(out)

    @app.post("/settings/account/{account_id}/self_test", response_class=HTMLResponse)
    def account_self_test(
        account_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """送信アドレス自身にテストメールを1通送る（見た目と届き方の確認）。"""
        try:
            out = sender.send_self_test(conn, account_id, clock=clock)
        except SalesAIError as e:
            text = f'<li class="ng">テスト送信: 失敗 — {html.escape(_error_text(e))}</li>'
        else:
            text = (
                f'<li class="ok">テスト送信: 成功 — {html.escape(out["to"])} に送りました。'
                "受信トレイ（迷惑メールのフォルダも）で、届き方と末尾の表示を確かめてください"
                f"（今日 {out['sent_today']}/{rules.SELF_TEST_MAX_PER_DAY} 通目）</li>"
            )
            text += _auth_button(account_id, "1分ほど待ってから、届き方の判定を見る")
        return HTMLResponse(f'<ul class="test-result">{text}</ul>')

    def _auth_button(account_id: int, label: str) -> str:
        return (
            f'<li class="auth-check"><button type="button" class="small"'
            f' hx-post="/settings/account/{account_id}/auth_check"'
            f' hx-target="closest .test-out" hx-disabled-elt="this">{html.escape(label)}'
            "</button></li>"
        )

    @app.post("/settings/account/{account_id}/auth_check", response_class=HTMLResponse)
    def account_auth_check(
        account_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """テスト送信で届いたメールの、送信ドメインの認証（SPF・DKIM・DMARC）と届いた場所を見せる。"""
        try:
            out = deliverability.check_auth(conn, account_id)
        except SalesAIError as e:
            return HTMLResponse(
                f'<ul class="test-result"><li class="ng">{html.escape(_error_text(e))}</li></ul>'
            )
        if not out["found"]:
            rows = (
                '<li class="warn">テストメールが、まだ受信箱に見つかりません。'
                "届くまで1分ほどかかることがあります</li>"
                + _auth_button(account_id, "もう一度見る")
            )
            return HTMLResponse(f'<ul class="test-result">{rows}</ul>')
        junk = out["folder"] == "junk"
        place = (
            "迷惑メールのフォルダ。相手にも迷惑メールとして届くおそれがあります"
            if junk
            else "受信トレイ"
        )
        rows = f'<li class="{"ng" if junk else "ok"}">届いた場所: {place}</li>'
        names = {"spf": "SPF（送信元の確認）", "dkim": "DKIM（電子署名）", "dmarc": "DMARC（方針）"}
        words = {"pass": "合格", "unknown": "判定なし"}
        for key, verdict in out["results"].items():
            cls = "ok" if verdict == "pass" else ("warn" if verdict == "unknown" else "ng")
            word = words.get(verdict, f"不合格（{verdict}）")
            advice = out["advice"].get(key, "")
            tip = f'<br><span class="hint">{html.escape(advice)}</span>' if advice else ""
            rows += f'<li class="{cls}">{names[key]}: {word}{tip}</li>'
        if all(v == "unknown" for v in out["results"].values()):
            rows += (
                '<li class="hint">このメールサービスは、自分宛てのメールに判定を付けないことが'
                "あります。その場合は、送信ドメインの DNS を管理している人に、上の3つが"
                "設定されているか確かめてもらってください</li>"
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
        auto: int = 0,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        return _queue_page(request, conn, id, status, msg, error, only_auto=bool(auto))

    def _queue_page(
        request: Request,
        conn: sqlite3.Connection,
        id: int | None,
        status: str,
        msg: str = "",
        error: str = "",
        edits: dict[str, str] | None = None,
        status_code: int = 200,
        only_auto: bool = False,
    ) -> Response:
        if status not in QUEUE_STATUSES:
            status = "draft"
        items = drafts.list_drafts(
            conn,
            status=status,
            approved_by="auto" if only_auto else None,
            newest_first=status == "sent",
            limit=PAGE_SIZE,
        )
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
        link_domains = sender.tracked_domains(conn, accs)
        outdated = drafts.find_outdated(conn, paths.profile) if status == "draft" else []
        tabs = {
            s: conn.execute("SELECT COUNT(*) FROM drafts WHERE status = ?", (s,)).fetchone()[0]
            for s in QUEUE_STATUSES
        }
        auto_sent = conn.execute(
            "SELECT COUNT(*) FROM drafts WHERE status = 'sent' AND approved_by = 'auto'"
        ).fetchone()[0]
        response = render(
            request,
            "queue.html",
            conn,
            items=items,
            current=current,
            lead=lead,
            status=status,
            tabs=tabs,
            footer=footer,
            link_domains=link_domains,
            limits=_limits(),
            body_max=body_max,
            form_map=formmap.get(conn, int(current["lead_id"])) if current else None,
            msg=msg,
            error=error,
            diff_body=_diff(current["body_ai"], current["body_final"]) if current else "",
            diff_subject=_diff(current["subject_ai"], current["subject"]) if current else "",
            advice=drafts.advice(conn, current, strategy.load_messaging(paths.strategy))
            if current
            else [],
            job=job,
            outdated=outdated,
            outdated_text=drafts.outdated_summary(outdated, strategy.current_version(conn))
            if outdated
            else "",
            old_ids={o.id for o in outdated if o.old_version},
            no_intro_ids={o.id for o in outdated if o.no_intro},
            no_grounds_ids={o.id for o in outdated if o.no_grounds},
            intro_ready=bool(cfg.sender.name.strip()),
            draft_missing=readiness.draft_blockers(conn, paths.strategy),
            ai_running=runner.running,
            edits=edits if current and edits else None,
            only_auto=only_auto,
            auto_sent=auto_sent,
            send_info=conn.execute(
                "SELECT result, error, sent_at, dry_run FROM sends WHERE draft_id = ?",
                (int(current["id"]),),
            ).fetchone()
            if current
            else None,
        )
        response.status_code = status_code
        return response

    @app.post("/drafts/redo_selected")
    async def drafts_redo_selected(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """承認待ちの一覧で選んだ文面（すべて選ぶ、も）の作り直しを、まとめて頼む。"""
        form = await request.form()
        ids = [int(str(v)) for v in form.getlist("ids") if str(v).isdigit()]
        if not ids:
            return flash_redirect("/queue", error="作り直す文面を選んでください")
        res = drafts.redo_selected(conn, ids, str(form.get("comment") or ""))
        notes = []
        if res.edited:
            notes.append(f"人が直した {len(res.edited)} 件は、直したところを残すため作り直しません")
        if res.other:
            notes.append(f"承認待ちでない {len(res.other)} 件は、そのままです")
        if not res.asked:
            return flash_redirect("/queue", error="。".join(notes) or "作り直せる文面がありません")
        return flash_redirect(
            "/queue?status=redo_requested",
            msg=REDO_ASKED.format(n=len(res.asked)) + "".join(f"。{n}" for n in notes),
        )

    @app.post("/drafts/redo_outdated")
    def drafts_redo_outdated(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        """前の版で作った・名乗りのない・相手の事実に触れていない承認待ち（人が直していないもの）を
        書き直してもらう。"""
        n = drafts.redo_outdated(conn, paths.profile)
        return flash_redirect(
            "/queue",
            msg=f"{n} 件の書き直しを頼みました。AI が書き直すと、承認待ちに戻ります"
            "（毎晩の準備か、ホームの「文面を作る」）",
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
                msg = REDO_ASKED.format(n=1)
                back = f"/queue?status={status}"
            else:
                return Response(status_code=404)
        except SalesAIError as e:
            # 入力した件名と本文を捨てずに、同じ画面をエラーつきで表示し直す
            edits = None
            if action in ("save", "approve") and form.get("body") is not None:
                edits = {"subject": str(form.get("subject") or ""), "body": str(form.get("body"))}
            if status not in QUEUE_STATUSES:
                status = "draft"
            return _queue_page(
                request, conn, draft_id, status, error=_error_text(e), edits=edits, status_code=400
            )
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
            job.last = None
            job.test_mode = settings_mod.get(conn, "test_mode") == "1"

        job.started_at = clock().astimezone(UTC).isoformat(timespec="seconds")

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
        if job.running:
            return flash_redirect(
                "/queue?status=approved",
                msg="送信を開始しました。送信間隔を空けて1通ずつ送ります。この画面で進み具合を確認できます",
            )
        return flash_redirect("/queue?status=approved", msg="送信が終わりました")

    @app.get("/send/status", response_class=HTMLResponse)
    def send_status(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        """送信の進み具合（承認済みタブが数秒ごとに読み直す）。"""
        done = (
            conn.execute(
                "SELECT COUNT(*) FROM sends WHERE sent_at >= ? AND result != 'pending'",
                (job.started_at,),
            ).fetchone()[0]
            if job.started_at
            else 0
        )
        left = conn.execute("SELECT COUNT(*) FROM drafts WHERE status = 'approved'").fetchone()[0]
        response = templates.TemplateResponse(
            request,
            "_send_status.html",
            {"request": request, "job": job, "done": done, "left": left},
        )
        if not job.running:
            # 終わったら画面ごと読み直して、一覧と件数を新しくする
            response.headers["HX-Refresh"] = "true"
        return response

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
        since: str = "",
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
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
                since=since[:40] or None,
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
            since=since[:40],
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
        back = _safe_back(form.get("back"), "/leads")
        try:
            lead = leads.exclude_lead(conn, lead_id, str(form.get("reason") or "手動で除外"))
        except SalesAIError as e:
            return flash_redirect(back, error=_error_text(e))
        return flash_redirect(back, msg=f"{lead['company']} を送信対象から外しました")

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
            if request.headers.get("hx-request"):
                return Response(_error_text(e), status_code=400)
            return flash_redirect(_safe_back(form.get("back"), "/leads"), error=_error_text(e))
        if request.headers.get("hx-request"):  # 一覧の中で保存したときは、画面を読み直さない
            return Response(status_code=204)
        return flash_redirect(_safe_back(form.get("back"), "/leads"), msg="評価を保存しました")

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
            return flash_redirect(_safe_back(form.get("back"), "/report"), error=_error_text(e))
        return flash_redirect(
            _safe_back(form.get("back"), "/report"), msg="商談の状況を保存しました"
        )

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
            # 画面の終了日はその日を含む（集計は「その日の翌日 0 時より前」）
            until=(u + timedelta(days=1)) if (u := parse(until)) else None,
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
            pending=[] if job.running else sender.pending_sends(conn),
            sending=job.running,
            deals=sheets.deal_rows(conn),
            reply_labels=sheets.REPLY_LABELS,
            deal_statuses=leads.DEAL_STATUSES,
        )

    @app.post("/sends/{send_id}/resolve")
    async def resolve(
        send_id: int, request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        delivered = form.get("delivered") == "1"
        sender.resolve_pending(conn, send_id, delivered=delivered)
        return flash_redirect(
            "/report",
            msg="送信済みとして記録しました"
            if delivered
            else "届いていないものとして記録しました（「承認待ち」の送信失敗に移ります）",
        )

    # ---- ロジック履歴 ------------------------------------------------------------------

    # ---- スプレッドシート（書き出しと評価の取り込み） ------------------------------------------

    @app.get("/export/sheets.xlsx")
    def export_sheets(conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        """シートの7つのタブを1つの .xlsx にしてダウンロードさせる。"""
        from datetime import datetime as _dt

        data = sheets.to_xlsx(sheets.build(conn, paths.strategy))
        name = f"営業AI_シート_{_dt.now().strftime('%Y%m%d')}.xlsx"
        return Response(
            data,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
        )

    # ---- 文面の型 ------------------------------------------------------------------------

    def template_view(
        request: Request,
        conn: sqlite3.Connection,
        *,
        current: strategy.Template | None,
        values: dict[str, str],
        copied: str = "",
        undo: tuple[str, int, str] | None = None,
        msg: str = "",
        error: str = "",
        status_code: int = 200,
    ) -> Response:
        items = strategy.list_templates(paths.strategy)
        messaging = strategy.load_messaging(paths.strategy)
        response = render(
            request,
            "templates.html",
            conn,
            items=items,
            current=current,
            values=values,
            copied=copied,
            undo=undo,
            advice=mailguide.check_numbers(values["body"], messaging) if values["body"] else [],
            target_advice=_target_advice(items),
            categories=[
                label
                for slug, label in strategy.categories(paths.strategy).items()
                if slug != "unset"
            ],
            fields=TEMPLATE_FIELD_LABELS,
            name_max=strategy.TEMPLATE_NAME_MAX,
            target_max=strategy.TEMPLATE_TARGET_MAX,
            body_max=strategy.TEMPLATE_BODY_MAX,
            msg=msg,
            error=error,
        )
        response.status_code = status_code
        return response

    def _target_advice(items: list[strategy.Template]) -> str:
        """「使う相手」の決め方で、AI が型を選べなくなるときの注意。"""
        if len(items) < 2:
            return ""
        blank = [t.name for t in items if not t.target.strip()]
        if len(blank) > 1:
            return (
                f"「使う相手」が空の型が {len(blank)} つあります（{'・'.join(blank)}）。"
                "AI がどれを使うか決められないので、1つ以外は「使う相手」を書いてください"
            )
        if not blank:
            return (
                "どの型の「使う相手」にも合わない相手には、AI が近い型を選びます。"
                "決めておきたいときは、1つの型の「使う相手」を空にしてください"
            )
        return ""

    @app.get("/templates", response_class=HTMLResponse)
    def templates_page(
        request: Request,
        file: str = "",
        new: str = "",
        base: str = "",
        deleted: str = "",
        v: int = 0,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        items = strategy.list_templates(paths.strategy)
        if new:
            # 新しい型は、開いていた型の写しから始める（一から書かなくてよいように）
            source = next((t for t in items if t.file == base), None)
            return template_view(
                request,
                conn,
                current=None,
                values={
                    "name": "",
                    "target": "",
                    "body": source.body if source else "",
                },
                copied=source.name if source else "",
                msg=msg,
                error=error,
            )
        current = next((t for t in items if t.file == file), items[0] if items else None)
        undo = None
        if deleted and v:
            gone = strategy.snapshot_dir(paths.profile, v) / "templates" / deleted
            if Path(deleted).name == deleted and gone.is_file():
                name = strategy.parse_template(deleted, gone.read_text(encoding="utf-8")).name
                undo = (deleted, v, name)
        return template_view(
            request,
            conn,
            current=current,
            values={
                "name": current.name if current else "",
                "target": current.target if current else "",
                "body": current.body if current else "",
            },
            undo=undo,
            msg=msg,
            error=error,
        )

    @app.post("/templates/save")
    async def templates_save(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        file = str(form.get("file") or "") or None
        values = {k: str(form.get(k) or "") for k in ("name", "target", "body")}
        try:
            saved, version = strategy.save_template(
                conn,
                paths.profile,
                paths.strategy,
                file=file,
                name=values["name"],
                target=values["target"],
                body=values["body"],
            )
        except SalesAIError as e:
            # 入れた内容を消さずに、そのまま直せるように出し直す
            items = strategy.list_templates(paths.strategy)
            current = next((t for t in items if t.file == file), None) if file else None
            if file and current is None:
                return flash_redirect("/templates", error=_error_text(e))
            return template_view(
                request,
                conn,
                current=current,
                values=values,
                copied=str(form.get("copied") or ""),
                error=_error_text(e),
                status_code=400,
            )
        msg = (
            f"保存しました（営業ロジック v{version}）。次に作る下書きから使われます"
            if version
            else "変更はありませんでした"
        )
        # 実績の数字が営業の設定と合わなくても、保存は止めない（画面に見直す点を出す）
        saved_body = next(
            t.body for t in strategy.list_templates(paths.strategy) if t.file == saved
        )
        if mailguide.check_numbers(saved_body, strategy.load_messaging(paths.strategy)):
            msg += "。実績の数字に、見直すとよい点があります"
        return flash_redirect(f"/templates?file={quote(saved)}", msg=msg)

    @app.post("/templates/delete")
    async def templates_delete(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        file = str(form.get("file") or "")
        try:
            strategy.ensure_baseline(conn, paths.profile)
            before = strategy.current_version(conn)  # 消す前の版（取り消しに使う）
            version = strategy.delete_template(conn, paths.profile, paths.strategy, file)
        except SalesAIError as e:
            return flash_redirect(f"/templates?file={quote(file)}", error=_error_text(e))
        return flash_redirect(
            f"/templates?deleted={quote(file)}&v={before}",
            msg=f"削除しました（営業ロジック v{version}）",
        )

    @app.post("/templates/restore")
    async def templates_restore(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        file = str(form.get("file") or "")
        try:
            version = int(str(form.get("version") or ""))
            restored, new_version = strategy.restore_template(
                conn, paths.profile, paths.strategy, file, version
            )
        except ValueError:
            return flash_redirect("/templates", error="戻す版の番号がおかしいです")
        except SalesAIError as e:
            return flash_redirect("/templates", error=_error_text(e))
        return flash_redirect(
            f"/templates?file={quote(restored)}",
            msg=f"削除を取り消しました（営業ロジック v{new_version}）",
        )

    @app.post("/history/rollback")
    async def history_rollback(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        try:
            version = int(str(form.get("version", "")))
        except ValueError:
            return flash_redirect("/history", error="戻す版の番号がおかしいです")
        try:
            strategy.rollback(
                conn,
                paths.profile,
                paths.strategy,
                version,
                now=clock(),
                actor="user",
                code_home=paths.home,
            )
        except SalesAIError as e:
            return flash_redirect("/history", error=_error_text(e))
        return flash_redirect("/history", f"営業の設定を v{version} の内容に戻しました")

    @app.get("/history", response_class=HTMLResponse)
    def history(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        versions = strategy.list_versions(conn)
        stats = {
            row["key"]: row
            for row in report.build(
                conn, by=("version",), labels=strategy.categories(paths.strategy)
            )["by"]["version"]
        }
        strategy.ensure_baseline(conn, paths.profile)
        items = []
        prev: int | None = None
        for v in versions:
            number = int(str(v["version"]))
            diff = strategy.diff_versions(paths.profile, prev, number) if prev else ""
            items.append({**v, "stats": stats.get(f"v{number}"), "diff": diff})
            prev = number
        return render(
            request,
            "history.html",
            conn,
            items=list(reversed(items)),
            current=strategy.current_version(conn),
            msg=msg,
            error=error,
        )

    # ---- 設定 --------------------------------------------------------------------------

    # ---- 最初からやり直す（リセット。人だけが行う。AI 用のコマンドはない）--------------------

    def _reset_busy() -> str:
        if runner.running:
            return "AI の作業"
        return scheduler.JOB_LABELS.get(sched.busy, "")

    @app.get("/settings/reset", response_class=HTMLResponse)
    def reset_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        return render(
            request,
            "reset.html",
            conn,
            p=reset_mod.preview(conn, paths),
            backups=reset_mod.list_backups(paths),
            word=reset_mod.CONFIRM_WORD,
            preselect=request.query_params.getlist("scope"),
            busy=_reset_busy(),
            msg=msg,
            error=error,
        )

    @app.post("/settings/reset")
    async def reset_run(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
        form = await request.form()
        if busy := _reset_busy():
            return flash_redirect(
                "/settings/reset", error=f"{busy}が動いています。終わってから押してください"
            )
        try:
            scopes = reset_mod.parse_scopes([str(v) for v in form.getlist("scope")])
            reset_mod.run(conn, paths, scopes, str(form.get("confirm", "")), clock())
        except SalesAIError as e:
            return flash_redirect("/settings/reset", error=_error_text(e))
        done = "・".join(reset_mod.SCOPES[s] for s in scopes if s in reset_mod.SCOPES)
        text = f"リセットしました（{done}）。控えを取ってあります"
        if "all" in scopes:
            return flash_redirect("/start", text)
        return flash_redirect("/settings/reset", text)

    @app.post("/settings/reset/restore")
    async def reset_restore(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        name = str((await request.form()).get("name", ""))
        if busy := _reset_busy():
            return flash_redirect(
                "/settings/reset", error=f"{busy}が動いています。終わってから押してください"
            )
        try:
            reset_mod.restore(conn, paths, name)
        except SalesAIError as e:
            return flash_redirect("/settings/reset", error=_error_text(e))
        return flash_redirect(
            "/settings/reset",
            "控えの状態に戻しました。送信アドレスを使うときは、設定でパスワードを入れ直してください",
        )

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(
        request: Request,
        msg: str = "",
        error: str = "",
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> Response:
        supp = [dict(r) for r in conn.execute("SELECT * FROM suppressions ORDER BY id DESC")]
        accs = accounts_mod.list_accounts(conn, enabled_only=True)
        from salesai import linktag

        link_default = linktag.default_domains(a.address for a in accs)
        return render(
            request,
            "settings.html",
            conn,
            s=settings_mod.get_all(conn),
            link_domains=sender.tracked_domains(conn, accs),
            link_default=link_default,
            link_params="&".join(f"{k}={v}" for k, v in linktag.PARAMS.items()),
            accounts=accounts_mod.list_accounts(conn),
            health={a.id: deliverability.health(conn, a) for a in accounts_mod.list_accounts(conn)},
            now=clock(),
            suppressions=supp,
            routine=routine_mod.status(conn),
            ai_label=aitools.LABELS.get(settings_mod.get(conn, "ai_tool"), ""),
            sched_logs=sched.logs(conn),
            next_times=sched.next_times(conn),
            app_version=__version__,
            code_version=code.started,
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
            if action == "resume":
                # 止めたアドレスの再開は、人が画面で決める（AI 用のコマンドはない）
                acc = accounts_mod.resume(conn, account_id, now=clock())
                return flash_redirect(
                    "/settings",
                    msg=f"{acc.address} からの送信を再開しました。"
                    "届かなかった割合は、ここから数え直します",
                )
            if action in ("enable", "disable"):
                accounts_mod.set_enabled(conn, account_id, action == "enable")
                done = (
                    "有効にしました"
                    if action == "enable"
                    else "無効にしました（このアドレスからは送りません）"
                )
                return flash_redirect("/settings", msg=f"送信アドレスを{done}")
            else:
                fields: dict[str, Any] = {}
                if form.get("daily_cap"):
                    fields["daily_cap"] = int(str(form["daily_cap"]))
                accounts_mod.update_account(
                    conn, account_id, password=str(form.get("password") or "") or None, **fields
                )
        except (SalesAIError, ValueError) as e:
            msg = _error_text(e) if isinstance(e, SalesAIError) else "数値を入力してください"
            return flash_redirect("/settings", error=msg)
        return flash_redirect("/settings", msg="送信アドレスを更新しました")

    @app.post("/settings/auto_send")
    async def settings_auto_send(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        """自動送信モードの切り替え。管理画面からだけ行う（AI 用のコマンドはない）。"""
        from salesai import autosend

        form = await request.form()
        on = form.get("action") == "enable"
        autosend.set_enabled(conn, on)
        return flash_redirect(
            "/settings",
            msg="自動送信モードをオンにしました。自動チェックを通った下書きは承認待ちにせず、"
            "定期実行が送信します"
            if on
            else "自動送信モードをオフにしました。これからは人が承認したものだけを送ります",
        )

    @app.post("/settings/routine")
    async def settings_routine(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        on = form.get("action") == "enable"
        routine_mod.set_enabled(conn, on)
        return flash_redirect(
            "/settings",
            msg="毎晩の準備をオンにしました" if on else "毎晩の準備をオフにしました",
        )

    @app.post("/settings/auto_update")
    async def settings_auto_update(
        request: Request, conn: sqlite3.Connection = Depends(get_conn)
    ) -> Response:
        form = await request.form()
        on = form.get("action") == "enable"
        settings_mod.set_value(conn, "auto_update", "1" if on else "0")
        return flash_redirect(
            "/settings",
            msg="自動更新をオンにしました（新しい版が出たら、作業していないときに更新します）"
            if on
            else "自動更新をオフにしました（新しい版が出たら、更新するかをお聞きします）"
            if os.environ.get("SALESAI_APP") == "1"
            else "自動更新をオフにしました（更新は「はじめる」のメニュー 3 で行います）",
        )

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
    conn = db.open_db(paths.db)
    try:
        # 前回、動いている途中で管理画面が止まった依頼を「止まった」にする
        airun.mark_interrupted(conn)
        # 更新の前から使っている営業の設定に足りないものがあれば、改善案を出す（確定は人がする）
        upgrades.offer_on_startup(conn, paths)
    finally:
        conn.close()
    if os.environ.get("SALESAI_APP") == "1":
        # アプリから起動したときだけ、時刻を見て夜の作業・朝の送信を行う（FR-17）
        app.state.scheduler.start()
    url = f"http://{BIND_HOST}:{port}/"
    print(f"管理画面: {url}  （終了するには Ctrl+C）", flush=True)
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    # アプリから起動されたときは、アプリが落ちたら一緒に止まる
    workspace.watch_app(lambda: os._exit(0))
    uvicorn.run(app, host=BIND_HOST, port=port, log_level="warning", access_log=False)
