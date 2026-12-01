"""salesai send の本体：承認済みの下書きを、固定ルールに通して順に送る（FR-06）。

二重送信の防止（3.6、NFR-05）:
  1. 送信の直前に sends へ result='pending' の行を作る（draft_id は一意）。
  2. SMTP が成功したら 'sent' に更新する。
  3. 'pending' のまま残った行は自動で再送しない。要確認として人が判断する。
"""

from __future__ import annotations

import hashlib
import sqlite3
import time as _time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from salesai import accounts as accounts_mod
from salesai import (
    connectivity,
    credentials,
    deliverability,
    formfill,
    formmap,
    linktag,
    mailer,
    rules,
    terms,
)
from salesai import replies as replies_mod
from salesai import settings as settings_mod
from salesai.clock import Clock, iso, parse_iso, system_clock
from salesai.db import audit
from salesai.errors import SalesAIError

Sleeper = Callable[[float], None]
PasswordLookup = Callable[[str], str | None]


@dataclass
class _State:
    """その日の送信状況。送るたびにメモリ上でも更新する。"""

    local_date: str
    account_sent: Counter[int]
    total_sent: int
    sent_domains: set[str]
    last_sent_at: datetime | None
    forms_sent: int = 0


@dataclass
class Item:
    draft_id: int
    company: str
    domain: str
    result: str  # sent / skipped / failed / would_send / already_processed
    reasons: list[dict[str, str]] = field(default_factory=list)
    account: str = ""
    error: str = ""
    #: 送信に失敗したときの分け方（mailer.failure_kind。recipient / account / connection / other）
    failure: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "company": self.company,
            "domain": self.domain,
            "result": self.result,
            "reasons": self.reasons,
            "account": self.account,
            "error": self.error,
        }


@dataclass
class Report:
    dry_run: bool
    preview: bool
    items: list[Item]

    def summary(self) -> dict[str, Any]:
        results = Counter(i.result for i in self.items)
        reasons: Counter[str] = Counter()
        for i in self.items:
            for r in {r["rule"] for r in i.reasons}:
                reasons[r] += 1
        return {
            "candidates": len(self.items),
            "results": dict(results),
            "skip_reasons": dict(sorted(reasons.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "preview": self.preview,
            "summary": self.summary(),
            "items": [i.to_dict() for i in self.items],
        }


def _day_start_utc(now: datetime, tz: str) -> tuple[str, datetime]:
    local = now.astimezone(ZoneInfo(tz))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return local.date().isoformat(), start.astimezone(UTC)


def _load_state(conn: sqlite3.Connection, now: datetime, tz: str, dry_run: bool) -> _State:
    local_date, start = _day_start_utc(now, tz)
    # 本番の送信では、試験モードの記録は数えない。試験モードでは両方を数える。
    # 以下の SQL に足すのは固定の文字列だけ（利用者の入力は ? で渡す）
    dry_filter = "" if dry_run else " AND dry_run = 0"
    rows = conn.execute(
        "SELECT account_id, COUNT(*) AS n FROM sends WHERE result IN ('sent', 'pending')"
        " AND sent_at >= ?" + dry_filter + " GROUP BY account_id",
        (iso(start),),
    ).fetchall()
    account_sent: Counter[int] = Counter(
        {int(r["account_id"]): int(r["n"]) for r in rows if r["account_id"] is not None}
    )
    # 送った相手の鍵（rules.recipient_key）。以前の記録は共有のドメイン（gmail.com など）を
    # そのまま持っているので、そのときはリードのアドレスに置き換えて読む
    domains = set()
    for r in conn.execute(
        "SELECT s.recipient_domain, l.email FROM sends s"
        " LEFT JOIN drafts d ON d.id = s.draft_id LEFT JOIN leads l ON l.id = d.lead_id"
        " WHERE s.result IN ('sent', 'pending')" + dry_filter.replace("dry_run", "s.dry_run")
    ):
        key = str(r["recipient_domain"] or "")
        if key and "@" not in key and rules.is_shared_mail_domain(key) and r["email"]:
            key = rules.recipient_key(str(r["email"]))
        if key:
            domains.add(key)
    domains |= {
        str(r["domain"])
        for r in conn.execute(
            "SELECT l.domain FROM sends s JOIN drafts d ON d.id = s.draft_id"
            " JOIN leads l ON l.id = d.lead_id WHERE s.result IN ('sent', 'pending')"
            + dry_filter.replace("dry_run", "s.dry_run")
        )
    }
    last = conn.execute(
        "SELECT MAX(sent_at) FROM sends WHERE result IN ('sent', 'pending') AND dry_run = 0"
    ).fetchone()[0]
    forms_sent = conn.execute(
        "SELECT COUNT(*) FROM sends WHERE channel = 'form' AND result IN ('sent', 'pending')"
        " AND sent_at >= ?" + dry_filter,
        (iso(start),),
    ).fetchone()[0]
    return _State(
        forms_sent=int(forms_sent),
        local_date=local_date,
        account_sent=account_sent,
        total_sent=sum(account_sent.values()),
        sent_domains=domains,
        last_sent_at=None if dry_run or last is None else parse_iso(last),
    )


def _suppressions(conn: sqlite3.Connection) -> tuple[frozenset[str], frozenset[str]]:
    emails: set[str] = set()
    domains: set[str] = set()
    for r in conn.execute("SELECT value, kind FROM suppressions"):
        (emails if r["kind"] == "email" else domains).add(str(r["value"]).lower())
    return frozenset(emails), frozenset(domains)


def _candidates(
    conn: sqlite3.Connection, limit: int | None, channel: str | None = None
) -> list[sqlite3.Row]:
    sql = (
        "SELECT d.*, l.company, l.domain, l.email, l.email_source_url, l.eligibility, l.business,"
        " l.form_url FROM drafts d"
        " JOIN leads l ON l.id = d.lead_id WHERE d.status = 'approved'"
    )
    params: list[str] = []
    if channel:
        sql += " AND d.channel = ?"
        params.append(channel)
    sql += " ORDER BY d.updated_at, d.id"
    rows = conn.execute(sql, params).fetchall()
    return rows if limit is None else rows[:limit]


def daily_capacity(conn: sqlite3.Connection, now: datetime) -> dict[str, int]:
    """1日に送れる枠（設定と固定ルールから、送信のときと同じ計算で出す）。

    メール: 有効な送信アドレスごとの実効上限（慣らし段階を含む）の合計を、
    全体の実効上限で抑えたもの。
    フォーム: フォームの1日上限。
    """
    accs = accounts_mod.list_accounts(conn, enabled_only=True)
    per_account = sum(
        rules.effective_account_cap(a.daily_cap, a.warmup_stage_at(now)) for a in accs
    )
    total = rules.effective_total_cap(
        int(settings_mod.get(conn, "daily_cap_total") or 0), len(accs)
    )
    form = rules.effective_form_cap(int(settings_mod.get(conn, "daily_cap_forms") or 0))
    return {"email": min(per_account, total), "form": form}


#: 送信アドレスを登録する前に、リスト集めの目標に使う1アドレスの上限
#: （新しいアドレスの慣らしの最初の段階で抑えられる）
PLANNED_DEFAULT_CAP = 50


def planning_capacity(conn: sqlite3.Connection, now: datetime) -> tuple[dict[str, int], bool]:
    """リスト集めの目標に使う枠。送信アドレスがまだなければ、1つ登録したときの枠で数える。

    送れる枠そのもの（daily_capacity）は変えない（送信は、登録したアドレスがあるときだけ）。
    2つ目は、仮の枠かどうか。
    """
    cap = daily_capacity(conn, now)
    if accounts_mod.list_accounts(conn, enabled_only=True):
        return cap, False
    planned = rules.effective_account_cap(PLANNED_DEFAULT_CAP, 0)
    return {"email": planned, "form": cap["form"]}, True


def _pick_account(
    accs: list[accounts_mod.Account], state: _State, now: datetime
) -> accounts_mod.Account | None:
    """上限に空きのある有効なアドレスのうち、今日の送信数が少ないものを選ぶ。"""
    best: accounts_mod.Account | None = None
    best_left = 0
    for a in accs:
        cap = rules.effective_account_cap(a.daily_cap, a.warmup_stage_at(now))
        left = cap - state.account_sent[a.id]
        if left > best_left:
            best, best_left = a, left
    return best


def _record_skip(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    reasons: tuple[rules.Reason, ...],
    now: datetime,
    dry_run: bool,
) -> bool:
    """送らなかった理由を sends に skipped として残す。すでに送信済み・送信中の行は触らない。"""
    text = " / ".join(f"{r.rule}: {r.message}" for r in reasons)
    cur = conn.execute(
        "INSERT INTO sends(draft_id, channel, result, error, strategy_version, dry_run, sent_at)"
        " VALUES (?, ?, 'skipped', ?, ?, ?, ?)"
        " ON CONFLICT(draft_id) DO UPDATE SET error = excluded.error, sent_at = excluded.sent_at,"
        " dry_run = excluded.dry_run WHERE sends.result = 'skipped'",
        (row["id"], row["channel"], text, row["strategy_version"], int(dry_run), iso(now)),
    )
    return cur.rowcount == 1


def _claim(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    account_id: int | None,
    recipient: str,
    now: datetime,
    dry_run: bool,
) -> int | None:
    """pending の行を作って送信権を得る。すでに pending / sent / failed なら None。"""
    domain = rules.recipient_key(recipient)
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "INSERT INTO sends(draft_id, account_id, channel, result, strategy_version, dry_run,"
            " recipient_domain, sent_at) VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)"
            " ON CONFLICT(draft_id) DO UPDATE SET result = 'pending', error = '',"
            " account_id = excluded.account_id, dry_run = excluded.dry_run,"
            " recipient_domain = excluded.recipient_domain, sent_at = excluded.sent_at"
            " WHERE sends.result = 'skipped'",
            (
                row["id"],
                account_id,
                row["channel"],
                row["strategy_version"],
                int(dry_run),
                domain,
                iso(now),
            ),
        )
        if cur.rowcount != 1:
            conn.execute("ROLLBACK")
            return None
        moved = conn.execute(
            "UPDATE drafts SET status = 'sending', updated_at = ?"
            " WHERE id = ? AND status = 'approved'",
            (iso(now), row["id"]),
        )
        if moved.rowcount != 1:
            conn.execute("ROLLBACK")
            return None
        send_id = conn.execute("SELECT id FROM sends WHERE draft_id = ?", (row["id"],)).fetchone()
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return int(send_id["id"])


def _finish(
    conn: sqlite3.Connection,
    send_id: int,
    draft_id: int,
    ok: bool,
    *,
    message_id: str = "",
    body_hash: str = "",
    error: str = "",
    now: datetime,
) -> None:
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "UPDATE sends SET result = ?, message_id = ?, body_hash = ?, error = ?, sent_at = ?"
        " WHERE id = ? AND result = 'pending'",
        ("sent" if ok else "failed", message_id or None, body_hash, error, iso(now), send_id),
    )
    conn.execute(
        "UPDATE drafts SET status = ?, updated_at = ? WHERE id = ? AND status = 'sending'",
        ("sent" if ok else "failed", iso(now), draft_id),
    )
    conn.execute("COMMIT")


def run(
    conn: sqlite3.Connection,
    *,
    dry_run: bool = False,
    preview: bool = False,
    limit: int | None = None,
    clock: Clock = system_clock,
    sleep: Sleeper = _time.sleep,
    password_lookup: PasswordLookup = credentials.get_password,
    smtp_factory: mailer.SmtpFactory | None = None,
    channel: str | None = None,
    screenshots_dir: Path | None = None,
    form_submitter: FormSubmitter | None = None,
) -> Report:
    """承認済みを送る。preview=True なら DB を変えずに事前判定だけを返す。

    channel を指定すると、メール（email）かフォーム（form）だけを送る。
    """
    cfg = settings_mod.load_send_settings(conn)
    dry_run = dry_run or cfg.test_mode
    if not dry_run and not preview:
        # 利用条件に同意するまで、本番の送信はしない（FR-27）
        terms.require(conn)
    supp_emails, supp_domains = _suppressions(conn)
    # 届き方の問題で止めているアドレス（#6）からは送らない
    accs = [
        a for a in accounts_mod.list_accounts(conn, enabled_only=True) if not a.paused_at(clock())
    ]
    domains = tracked_domains(conn, accs)
    # 自分のサイトへのリンクに、アクセス解析用の目印を付ける（署名はフッターに入るので先に付ける）
    cfg = replace(
        cfg,
        sender=replace(
            cfg.sender,
            signature=linktag.tag_links(cfg.sender.signature, domains),
            url=linktag.tag_links(cfg.sender.url, domains),
        ),
    )
    now = clock()
    state = _load_state(conn, now, cfg.timezone, dry_run)
    interval = rules.effective_min_interval(cfg.min_interval_seconds)
    items: list[Item] = []

    for row in _candidates(conn, limit, channel):
        now = clock()
        if not preview and not dry_run and state.last_sent_at is not None:
            wait = (state.last_sent_at + timedelta(seconds=interval) - now).total_seconds()
            if wait > 0:
                sleep(wait)
                now = clock()
        if _day_start_utc(now, cfg.timezone)[0] != state.local_date:
            state = _load_state(conn, now, cfg.timezone, dry_run)
        is_form = row["channel"] == "form"
        account = None if is_form else _pick_account(accs, state, now)
        form_facts = _form_facts(conn, row, cfg, state) if is_form else None
        ctx = rules.SendContext(
            draft_id=row["id"],
            draft_status=row["status"],
            channel=row["channel"],
            lead_eligibility=row["eligibility"],
            lead_domain=row["domain"],
            lead_has_business=bool((row["business"] or "").strip()),
            recipient=row["email"],
            recipient_published=bool(row["email_source_url"]),
            suppressed_emails=supp_emails,
            suppressed_domains=supp_domains,
            sent_domains=frozenset(state.sent_domains),
            account_id=account.id if account else None,
            account_address=account.address if account else None,
            account_sent_today=state.account_sent[account.id] if account else 0,
            account_daily_cap=account.daily_cap if account else 0,
            account_warmup_stage=account.warmup_stage_at(now) if account else 0,
            total_sent_today=state.total_sent,
            total_daily_cap=cfg.total_daily_cap,
            enabled_accounts=len(accs),
            now=now,
            window=cfg.window,
            last_sent_at=None if preview else state.last_sent_at,
            min_interval_seconds=cfg.min_interval_seconds,
            sender=cfg.sender,
            form=form_facts,
        )
        decision = rules.evaluate(ctx)
        item = Item(row["id"], row["company"], row["domain"], "skipped")
        if decision.clearance is not None and is_form:
            item.account = "フォーム"
            if preview:
                item.result = "would_send"
            else:
                item.result = _send_form(
                    conn,
                    row,
                    decision.clearance,
                    cfg,
                    accs,
                    now,
                    dry_run,
                    item,
                    clock,
                    screenshots_dir or Path.cwd() / "data" / "screenshots",
                    form_submitter,
                )
            if item.result in ("sent", "would_send", "failed"):
                state.forms_sent += 1
                state.sent_domains |= {row["domain"]}
                if not dry_run and not preview:
                    state.last_sent_at = clock()
            items.append(item)
            continue
        if decision.clearance is None or account is None:
            item.reasons = [{"rule": r.rule, "message": r.message} for r in decision.reasons]
            if not preview:
                _record_skip(conn, row, decision.reasons, now, dry_run)
            items.append(item)
            continue
        clearance = decision.clearance
        item.account = account.address
        if preview:
            item.result = "would_send"
        else:
            item.result = _send_one(
                conn,
                row,
                account,
                clearance,
                cfg,
                now,
                dry_run,
                item,
                clock,
                password_lookup,
                smtp_factory,
            )
        if item.result in ("sent", "would_send", "failed"):
            state.account_sent[account.id] += 1
            state.total_sent += 1
            state.sent_domains |= {row["domain"], rules.recipient_key(clearance.recipient)}
            if not dry_run and not preview:
                state.last_sent_at = clock()
        if item.failure and _stop_account(conn, account, item, cfg.timezone, clock()):
            # 送信アドレス側の問題では、断られ続けて送信アカウントが止められる前に止める（#6）
            accs = [a for a in accs if a.id != account.id]
        items.append(item)

    if not preview:
        audit(
            conn,
            "system",
            "send.run",
            "dry_run" if dry_run else "live",
            str(Report(dry_run, preview, items).summary()["results"]),
        )
    return Report(dry_run=dry_run, preview=preview, items=items)


FormSubmitter = Callable[..., "formfill.FormResult"]


def tracked_domains(
    conn: sqlite3.Connection, accs: list[accounts_mod.Account] | None = None
) -> tuple[str, ...]:
    """目印を付けるサイトのドメイン。計測がオフなら空。設定がなければ送信アドレスのドメイン。"""
    if settings_mod.get(conn, "link_tracking") != "1":
        return ()
    configured = linktag.parse_domains(settings_mod.get(conn, "tracked_domains") or "")
    if configured:
        return configured
    if accs is None:
        accs = accounts_mod.list_accounts(conn, enabled_only=True)
    return linktag.default_domains(a.address for a in accs)


def _tagged_body(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    """承認された本文に、送るときだけ目印を付ける（保存されている本文は変えない）。"""
    return linktag.tag_links(str(row["body_final"]), tracked_domains(conn))


def _form_facts(
    conn: sqlite3.Connection, row: sqlite3.Row, cfg: settings_mod.SendSettings, state: _State
) -> rules.FormFacts:
    fmap = formmap.get(conn, int(row["lead_id"]))
    footer = rules.build_form_footer(cfg.sender)
    return rules.FormFacts(
        form_url=row["form_url"],
        has_map=fmap is not None,
        captcha=bool(fmap and fmap.get("captcha")) or row["eligibility"] == "captcha",
        body_length=len(_tagged_body(conn, row).rstrip() + footer),
        char_limit=fmap.get("char_limit") if fmap else None,
        sent_today=state.forms_sent,
        daily_cap=int(settings_mod.get(conn, "daily_cap_forms") or 0),
    )


def _send_form(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    clearance: rules.Clearance,
    cfg: settings_mod.SendSettings,
    accs: list[accounts_mod.Account],
    now: datetime,
    dry_run: bool,
    item: Item,
    clock: Clock,
    shots_dir: Path,
    form_submitter: FormSubmitter | None,
) -> str:
    """フォームに入力して送る。

    CAPTCHA や営業お断りを画面で見つけたら送らず、リードを対象外にする。
    """
    fmap = formmap.get(conn, int(row["lead_id"]))
    if fmap is None:  # 判定のあとで消された場合
        item.error = "フォームの対応表がありません"
        return "skipped"
    send_id = _claim(conn, row, None, row["domain"], now, dry_run)
    if send_id is None:
        item.error = "すでに送信済みか、送信中のまま残っています（要確認）"
        return "already_processed"
    body = _tagged_body(conn, row).rstrip() + clearance.footer
    values = {
        "sender_name": cfg.sender.name,
        "sender_company": cfg.sender.company,
        "sender_address": cfg.sender.address,
        "sender_contact": cfg.sender.contact,
        "sender_email": accs[0].address if accs else "",
        "sender_phone": settings_mod.get(conn, "sender_phone"),
        "subject": row["subject"],
        "body": body,
    }
    submit = form_submitter or formfill.submit
    try:
        result = submit(clearance, fmap, values, shots_dir=shots_dir, dry_run=dry_run)
    except Exception as e:  # ブラウザが起動できないなど
        result = formfill.FormResult(False, f"{type(e).__name__}: {_safe(str(e))}")
    if result.blocked in ("captcha", "no_solicit"):
        conn.execute(
            "UPDATE leads SET eligibility = ?, eligibility_evidence = ? WHERE id = ?",
            (result.blocked, result.error, row["lead_id"]),
        )
    item.error = result.error
    shots = " ".join(str(p) for p in (result.before, result.after) if p)
    _finish(
        conn,
        send_id,
        row["id"],
        result.submitted,
        error=result.error,
        body_hash=hashlib.sha256(body.encode("utf-8")).hexdigest() if result.submitted else "",
        now=clock(),
    )
    if shots:
        audit(conn, "system", "form.screenshots", str(row["id"]), shots)
    return "sent" if result.submitted else "failed"


def _send_one(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    account: accounts_mod.Account,
    clearance: rules.Clearance,
    cfg: settings_mod.SendSettings,
    now: datetime,
    dry_run: bool,
    item: Item,
    clock: Clock,
    password_lookup: PasswordLookup,
    smtp_factory: mailer.SmtpFactory | None,
) -> str:
    send_id = _claim(conn, row, account.id, clearance.recipient, now, dry_run)
    if send_id is None:
        item.error = "すでに送信済みか、送信中のまま残っています（要確認）"
        return "already_processed"
    composed = mailer.compose(
        clearance,
        from_addr=account.address,
        from_name=f"{cfg.sender.company} {cfg.sender.name}".strip(),
        subject=row["subject"],
        body=_tagged_body(conn, row),
    )
    try:
        password = "" if dry_run else password_lookup(account.address)
        if password is None:
            raise _KeychainMissing(
                f"{account.address} のパスワードがキーチェーンにありません。"
                "設定画面でパスワードを登録し直してください"
            )
        config = mailer.SmtpConfig(
            host=account.host,
            port=account.port,
            security=account.security,
            username=account.address,
            password=password,
        )
        message_id = mailer.deliver(
            clearance, composed, config, dry_run=dry_run, smtp_factory=smtp_factory
        )
    except Exception as e:  # 送信失敗は記録して次へ進む
        item.failure = "account" if isinstance(e, _KeychainMissing) else mailer.failure_kind(e)
        item.error = (
            str(e) if isinstance(e, _KeychainMissing) else _safe(mailer.describe_failure(e))
        )
        if item.failure == "recipient":
            # 存在しないアドレスなど。二度と送らず、届かなかった数に入れる
            item.error = deliverability.RECIPIENT_REFUSED + item.error
            replies_mod.add_suppression(conn, clearance.recipient, "email", "不達", now=clock())
        _finish(conn, send_id, row["id"], False, error=item.error, now=clock())
        return "failed"
    _finish(
        conn,
        send_id,
        row["id"],
        True,
        message_id=message_id,
        body_hash=composed.body_hash,
        now=clock(),
    )
    return "sent"


class _KeychainMissing(RuntimeError):
    """キーチェーンにパスワードがない（送信アドレス側の問題）。"""


def _next_local_midnight(now: datetime, tz: str) -> datetime:
    local = now.astimezone(ZoneInfo(tz)) + timedelta(days=1)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def _stop_account(
    conn: sqlite3.Connection,
    account: accounts_mod.Account,
    item: Item,
    tz: str,
    now: datetime,
) -> bool:
    """送信の失敗から、このアドレスを今回の送信で使わないか決める（使わないなら True）。

    account：その日は止める（記録して、画面に出す）。connection：今回だけ使わない。
    recipient：届かなかった割合を確かめ、高ければ止める（人が再開するまで）。
    """
    if item.failure == "account":
        accounts_mod.pause(
            conn,
            account.id,
            "送信を断られたため、今日はこのアドレスから送りません（"
            + item.error[:120]
            + "）。明日、自動で再開します",
            until=_next_local_midnight(now, tz),
            now=now,
        )
        return True
    if item.failure == "connection":
        return True
    if item.failure == "recipient":
        return bool(deliverability.check_health(conn, account.id, now)["verdict"] == "stop")
    return False


def _safe(message: str) -> str:
    """エラーメッセージに宛先や長い本文が混ざらないよう短くする。"""
    return message.replace("\n", " ")[:200]


def pending_sends(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """pending のまま残った送信（要確認）。自動では再送しない。"""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT s.id, s.draft_id, s.sent_at, s.dry_run, l.company, l.domain, a.address"
            " FROM sends s JOIN drafts d ON d.id = s.draft_id JOIN leads l ON l.id = d.lead_id"
            " LEFT JOIN accounts a ON a.id = s.account_id WHERE s.result = 'pending' ORDER BY s.id"
        )
    ]


def resolve_pending(
    conn: sqlite3.Connection, send_id: int, delivered: bool, actor: str = "user"
) -> None:
    """要確認の送信を人が判断する。届いていたなら sent、届いていないなら failed にする。"""
    row = conn.execute(
        "SELECT * FROM sends WHERE id = ? AND result = 'pending'", (send_id,)
    ).fetchone()
    if row is None:
        return
    _finish(
        conn,
        send_id,
        int(row["draft_id"]),
        delivered,
        error="" if delivered else "要確認から人が未送信と判断",
        now=system_clock(),
    )
    audit(conn, actor, "send.resolve_pending", str(send_id), "sent" if delivered else "failed")


SELF_TEST_SUBJECT = "【テスト送信】営業AI からの確認用のメール"
SELF_TEST_BODY = (
    "営業AI の送信テストです。このメールは、登録した送信アドレス自身にだけ送っています。\n\n"
    "確かめてほしいこと:\n"
    "- 迷惑メールのフォルダではなく、受信トレイに届いているか\n"
    "- 差出人の名前と、末尾の送信者情報（会社名・名前・住所・お問い合わせ先）が正しいか\n"
    "- 配信停止の案内と受付先が載っているか\n\n"
    "営業先へのメールも、この末尾の表示を付けて送ります。"
)


def send_self_test(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    clock: Clock = system_clock,
    password_lookup: PasswordLookup = credentials.get_password,
    smtp_factory: mailer.SmtpFactory | None = None,
) -> dict[str, Any]:
    """送信アドレス自身に、営業のメールと同じ形のテストメールを1通送る。

    送信の記録（レポート・上限・慣らし）には数えない。監査ログには残す。試験モードでも実際に送る
    （宛先が自分だけなので）。送れないときは SalesAIError を投げる。
    """
    account = accounts_mod.get_account(conn, account_id)
    cfg = settings_mod.load_send_settings(conn)
    now = clock()
    day_start = iso(now - timedelta(days=1))
    sent_today = int(
        conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'account.self_test'"
            " AND target = ? AND created_at > ?",
            (str(account.id), day_start),
        ).fetchone()[0]
    )
    decision = rules.clear_self_test(account.id, account.address, cfg.sender, sent_today)
    if decision.clearance is None:
        raise SalesAIError(
            "self_test_blocked",
            "テストメールを送れません",
            hint=" / ".join(r.message for r in decision.reasons),
        )
    password = password_lookup(account.address)
    if password is None:
        raise SalesAIError(
            "password_missing",
            f"{account.address} のパスワードがキーチェーンにありません",
            hint="管理画面の「設定」で、このアドレスのパスワードを登録し直してください",
        )
    composed = mailer.compose(
        decision.clearance,
        from_addr=account.address,
        from_name=f"{cfg.sender.company} {cfg.sender.name}".strip(),
        subject=SELF_TEST_SUBJECT,
        body=SELF_TEST_BODY,
    )
    config = mailer.SmtpConfig(
        host=account.host,
        port=account.port,
        security=account.security,
        username=account.address,
        password=password,
    )
    try:
        mailer.deliver(
            decision.clearance, composed, config, dry_run=False, smtp_factory=smtp_factory
        )
    except Exception as e:
        raise SalesAIError(
            "self_test_failed", "テストメールを送れませんでした", hint=connectivity.explain(e)
        ) from e
    audit(conn, "user", "account.self_test", str(account.id), composed.message_id, now=now)
    return {"to": account.address, "message_id": composed.message_id, "sent_today": sent_today + 1}
