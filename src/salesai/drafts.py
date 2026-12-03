"""下書き（drafts テーブル）と状態遷移（開発ドキュメント 3.6）。

AI ができるのは put（作成と、再作成依頼への書き直し）だけ。承認・却下・再作成依頼・編集は
人が管理画面で行う（CLI には承認コマンドを置かない）。
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from salesai import strategy
from salesai.clock import iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, StateError, ValidationError

STATUSES = ("draft", "approved", "rejected", "redo_requested", "sending", "sent", "failed")

#: (現在, 操作) -> 次
TRANSITIONS: dict[tuple[str, str], str] = {
    ("draft", "approve"): "approved",
    ("draft", "reject"): "rejected",
    ("draft", "redo"): "redo_requested",
    ("redo_requested", "rewrite"): "draft",
    ("draft", "edit"): "draft",
    ("approved", "edit"): "draft",
    ("approved", "start_send"): "sending",
    ("sending", "succeed"): "sent",
    ("sending", "fail"): "failed",
    # 承認を取り消して下書きに戻す・却下も人の判断で可能にする
    ("approved", "reject"): "rejected",
    # AI が書き直せなかった（相手の事実が見つからないなど）ときも、人が却下できる
    ("redo_requested", "reject"): "rejected",
}


def next_status(current: str, action: str) -> str:
    try:
        return TRANSITIONS[(current, action)]
    except KeyError:
        raise StateError(
            "invalid_transition", f"状態 {current} の下書きには「{action}」を行えません"
        ) from None


def _norm(text: str) -> str:
    """改行を LF にそろえる（ブラウザのフォームは CRLF で送るため）。"""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def get_draft(conn: sqlite3.Connection, draft_id: int) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if r is None:
        raise NotFoundError("draft_not_found", f"下書き id={draft_id} はありません")
    return dict(r)


#: 文面の型の差し込み項目（{{company}} など）。下書きに残っていたら保存しない
_PLACEHOLDER_RE = re.compile(r"\{\{[^{}]*\}\}")


def _check_text(
    subject: str, body: str, limits: strategy.Limits, char_limit: int | None = None
) -> None:
    errors: list[str] = []
    if not subject.strip():
        errors.append("subject（件名）は必須です")
    if not body.strip():
        errors.append("body（本文）は必須です")
    if len(subject) > limits.subject_max:
        errors.append(
            f"件名が {len(subject)} 文字です。{limits.subject_max} 文字以内にしてください"
        )
    body_max = min(limits.body_max, char_limit) if char_limit else limits.body_max
    if len(body) > body_max:
        errors.append(f"本文が {len(body)} 文字です。{body_max} 文字以内にしてください")
    left = sorted(set(_PLACEHOLDER_RE.findall(subject + "\n" + body)))
    if left:
        errors.append(
            f"差し込み項目 {'・'.join(left)} が残っています。相手や送信者の情報で埋めてください"
            "（送信者の会社名・名前は末尾に自動で付くので、分からなければ本文で名乗らなくてよい）"
        )
    if errors:
        raise ValidationError(
            "invalid_draft", "下書きの入力が不正です", hint=" / ".join(errors), details=errors
        )


def _untouched(d: dict[str, Any]) -> bool:
    """承認待ちのまま、人が直していない AI の案か。"""
    return bool(
        d["status"] == "draft"
        and d["body_ai"] == d["body_final"]
        and d["subject_ai"] == d["subject"]
    )


def put_draft(
    conn: sqlite3.Connection,
    obj: Any,
    limits: strategy.Limits,
    now: datetime | None = None,
    actor: str = "ai",
) -> dict[str, Any]:
    """AI の下書きを保存する。draft_id があれば、再作成依頼中の下書きを書き直す。"""
    if not isinstance(obj, dict):
        raise ValidationError("invalid_json", "下書きは JSON オブジェクトで渡してください")
    allowed = {"lead_id", "draft_id", "channel", "subject", "body"}
    unknown = set(obj) - allowed
    if unknown:
        raise ValidationError(
            "invalid_draft",
            f"知らない項目があります: {sorted(unknown)}（使える項目: {sorted(allowed)}）",
        )
    subject = _norm(str(obj.get("subject") or ""))
    body = _norm(str(obj.get("body") or ""))
    channel = str(obj.get("channel") or "email")
    if channel not in ("email", "form"):
        raise ValidationError("invalid_channel", "channel は email か form です")
    stamp = iso(now or system_clock())
    version = strategy.current_version(conn)

    if obj.get("draft_id") is not None:
        d = get_draft(conn, int(obj["draft_id"]))
        # 点検で見つけたところを AI が直せるように、人が触っていない承認待ちも書き直せる
        new = "draft" if _untouched(d) else next_status(d["status"], "rewrite")
        _check_text(subject, body, limits, _char_limit(conn, d["lead_id"], d["channel"]))
        conn.execute(
            "UPDATE drafts SET subject_ai = ?, subject = ?, body_ai = ?, body_final = ?,"
            " status = ?, strategy_version = ?, updated_at = ? WHERE id = ?",
            (subject, subject, body, body, new, version, stamp, d["id"]),
        )
        audit(conn, actor, "draft.rewrite", str(d["id"]), now=now)
        return get_draft(conn, d["id"])

    if obj.get("lead_id") is None:
        raise ValidationError("invalid_draft", "lead_id（新規）か draft_id（書き直し）が必要です")
    lead_id = int(obj["lead_id"])
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if lead is None:
        raise NotFoundError("lead_not_found", f"リード id={lead_id} はありません")
    if lead["eligibility"] != "ok":
        raise StateError(
            "lead_not_eligible",
            f"このリードは送信対象外です（{lead['eligibility']}）",
            hint="適格判定が ok のリードだけ下書きを作れます",
        )
    if channel == "email" and not lead["email"]:
        raise ValidationError("no_email", "このリードにはメールアドレスがありません")
    if channel == "form" and not lead["form_url"]:
        raise ValidationError("no_form", "このリードには問い合わせフォームがありません")
    existing = conn.execute(
        "SELECT id, status FROM drafts WHERE lead_id = ? AND channel = ? AND status != 'rejected'",
        (lead_id, channel),
    ).fetchone()
    if existing is not None:
        raise StateError(
            "draft_exists",
            f"このリードにはすでに下書き id={existing['id']}（{existing['status']}）があります",
            hint="再作成依頼に応える場合は draft_id を指定してください",
        )
    _check_text(subject, body, limits, _char_limit(conn, lead_id, channel))
    cur = conn.execute(
        "INSERT INTO drafts(lead_id, channel, subject_ai, subject, body_ai, body_final, status,"
        " strategy_version, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)",
        (lead_id, channel, subject, subject, body, body, version, stamp, stamp),
    )
    audit(conn, actor, "draft.put", str(cur.lastrowid), now=now)
    return get_draft(conn, int(cur.lastrowid or 0))


def form_footer_length(conn: sqlite3.Connection) -> int:
    """フォームの文面の末尾に付く署名の文字数（本文に使える文字数から引く）。"""
    from salesai import rules, settings

    return len(rules.build_form_footer(settings.load_send_settings(conn).sender))


def _char_limit(conn: sqlite3.Connection, lead_id: int, channel: str) -> int | None:
    """フォームの本文に使える文字数 = フォームの上限 − 署名の文字数。"""
    if channel != "form":
        return None
    r = conn.execute("SELECT char_limit FROM form_maps WHERE lead_id = ?", (lead_id,)).fetchone()
    if not (r and r["char_limit"]):
        return None
    return max(int(r["char_limit"]) - form_footer_length(conn), 1)


def body_limit(conn: sqlite3.Connection, draft: dict[str, Any], limits: strategy.Limits) -> int:
    """画面に出す、本文の文字数の上限。"""
    form = _char_limit(conn, int(draft["lead_id"]), str(draft["channel"]))
    return min(limits.body_max, form) if form else limits.body_max


def list_drafts(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    channel: str | None = None,
    approved_by: str | None = None,
    newest_first: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if status:
        if status not in STATUSES:
            raise ValidationError("invalid_status", f"status は {STATUSES} のどれかです")
        where.append("d.status = ?")
        params.append(status)
    if channel:
        where.append("d.channel = ?")
        params.append(channel)
    if approved_by:
        where.append("d.approved_by = ?")
        params.append(approved_by)
    sql = (
        "SELECT d.*, l.company, l.domain, l.email, l.industry, l.memo, l.url"
        " FROM drafts d JOIN leads l ON l.id = d.lead_id"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.updated_at DESC, d.id DESC" if newest_first else " ORDER BY d.id"
    sql += " LIMIT ? OFFSET ?"
    params += [limit, offset]
    return [dict(r) for r in conn.execute(sql, params)]


# ---- 人の操作（管理画面から呼ぶ） --------------------------------------------------------


def _transition(
    conn: sqlite3.Connection, draft_id: int, action: str, actor: str, detail: str = ""
) -> dict[str, Any]:
    d = get_draft(conn, draft_id)
    new = next_status(d["status"], action)
    # 承認したのが人か自動か（自動送信モード）を残す。承認以外の操作では消す
    approved_by = ("auto" if actor == "auto" else "user") if action == "approve" else ""
    cur = conn.execute(
        "UPDATE drafts SET status = ?, approved_by = ?, updated_at = ? WHERE id = ? AND status = ?",
        (new, approved_by, iso(system_clock()), draft_id, d["status"]),
    )
    if cur.rowcount != 1:
        raise StateError(
            "concurrent_update", "下書きが同時に変更されました。画面を再読み込みしてください"
        )
    audit(conn, actor, f"draft.{action}", str(draft_id), detail)
    return get_draft(conn, draft_id)


def approve(
    conn: sqlite3.Connection,
    draft_id: int,
    actor: str = "user",
    limits: strategy.Limits | None = None,
) -> dict[str, Any]:
    """承認する。フォームの文面が文字数の上限を超えたままなら承認できない（#34）。"""
    d = get_draft(conn, draft_id)
    if d["channel"] == "form":
        limit = _char_limit(conn, int(d["lead_id"]), "form")
        if limit is not None and len(d["body_final"]) > limit:
            raise StateError(
                "over_char_limit",
                f"本文が {len(d['body_final'])} 文字で、"
                f"フォームに書ける {limit} 文字を超えています",
                hint="本文を短くして保存してから承認してください",
            )
    _ = limits
    return _transition(conn, draft_id, "approve", actor)


def reject(conn: sqlite3.Connection, draft_id: int, actor: str = "user") -> dict[str, Any]:
    return _transition(conn, draft_id, "reject", actor)


#: 直してほしい点を書かずに作り直しを頼んだときに、AI に伝えること
DEFAULT_REDO = (
    "別の書き方で作り直してください"
    "（切り口と言い回しを変える。相手の事実・実績の数字・決まりは今のまま）"
)


def request_redo(
    conn: sqlite3.Connection, draft_id: int, comment: str = "", actor: str = "user"
) -> dict[str, Any]:
    """作り直しを頼む。直してほしい点が空なら、別の書き方で作り直すよう頼む。"""
    text = comment.strip() or DEFAULT_REDO
    d = _transition(conn, draft_id, "redo", actor, text)
    conn.execute("UPDATE drafts SET redo_comment = ? WHERE id = ?", (text, draft_id))
    return {**d, "redo_comment": text}


@dataclass(frozen=True)
class RedoResult:
    """まとめて作り直しを頼んだ結果。"""

    asked: list[int]
    edited: list[int]  # 人が直していたので、作り直さなかった
    other: list[int]  # 承認待ちではなかった（承認済み・送信済みなど）


def redo_selected(
    conn: sqlite3.Connection, ids: list[int], comment: str = "", actor: str = "user"
) -> RedoResult:
    """選んだ承認待ちの作り直しを頼む。人が直した文面は、直したところを消さないよう作り直さない。"""
    asked: list[int] = []
    edited: list[int] = []
    other: list[int] = []
    for draft_id in dict.fromkeys(ids):
        try:
            d = get_draft(conn, draft_id)
        except NotFoundError:
            other.append(draft_id)
            continue
        if d["status"] != "draft":
            other.append(draft_id)
        elif not _untouched(d):
            edited.append(draft_id)
        else:
            request_redo(conn, draft_id, comment, actor=actor)
            asked.append(draft_id)
    return RedoResult(asked, edited, other)


def edit(
    conn: sqlite3.Connection,
    draft_id: int,
    subject: str,
    body: str,
    limits: strategy.Limits,
    actor: str = "user",
) -> dict[str, Any]:
    """人が件名と本文を編集する。承認済みを編集すると下書きに戻る（T-07）。"""
    d = get_draft(conn, draft_id)
    subject, body = _norm(subject), _norm(body)
    _check_text(subject, body, limits, _char_limit(conn, d["lead_id"], d["channel"]))
    new = next_status(d["status"], "edit")
    conn.execute(
        "UPDATE drafts SET subject = ?, body_final = ?, status = ?, approved_by = '',"
        " updated_at = ? WHERE id = ?",
        (subject, body, new, iso(system_clock()), draft_id),
    )
    audit(conn, actor, "draft.edit", str(draft_id), f"{d['status']} -> {new}")
    return get_draft(conn, draft_id)


# ---- 人の直しを、次の文面作りに生かす --------------------------------------------------------

#: 文面を作る AI に渡す、最近の直しの数
RECENT_EDITS = 5
RECENT_REDOS = 10
_DIFF_LINES = 30


def recent_edits(conn: sqlite3.Connection, limit: int = RECENT_EDITS) -> list[dict[str, Any]]:
    """人が AI の案から直した文面（新しい順）。件名の直しと、本文の差分（足した行・消した行）。"""
    rows = conn.execute(
        "SELECT id, subject_ai, subject, body_ai, body_final FROM drafts"
        " WHERE status IN ('approved', 'sending', 'sent', 'failed')"
        " AND (body_ai != body_final OR subject_ai != subject)"
        " ORDER BY updated_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        lines = [
            line
            for line in difflib.unified_diff(
                r["body_ai"].splitlines(), r["body_final"].splitlines(), lineterm="", n=0
            )
            if line[:1] in "+-" and not line.startswith(("---", "+++"))
        ]
        out.append(
            {
                "draft_id": r["id"],
                "subject": None
                if r["subject_ai"] == r["subject"]
                else {"ai": r["subject_ai"], "final": r["subject"]},
                "body_changes": lines[:_DIFF_LINES],
            }
        )
    return out


def recent_redo_comments(conn: sqlite3.Connection, limit: int = RECENT_REDOS) -> list[str]:
    """人が書き直しを頼んだときのコメント（新しい順。同じものは1つにする）。"""
    rows = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'draft.redo' AND detail != ''"
        # まとめての依頼は先に除く（何十件もあると、人のコメントが読む範囲から押し出される）
        " AND detail NOT LIKE ? AND detail NOT LIKE ? ORDER BY id DESC LIMIT ?",
        (*(f"{p}%" for p in BULK_REDO_PREFIXES), limit * 3),
    ).fetchall()
    out: list[str] = []
    for r in rows:
        text = str(r["detail"]).strip()
        if text and text not in out:
            out.append(text)
    return out[:limit]


# ---- 書き直したほうがよい下書き（前の版・名乗りなし・事実なし） ----------------------------

#: まとめて書き直しを頼むときのコメントの頭（人の直しの傾向には数えない）
OUTDATED_REDO_PREFIX = "営業の設定が新しくなったので"
INTRO_REDO_PREFIX = "まとめての書き直し："
BULK_REDO_PREFIXES = (OUTDATED_REDO_PREFIX, INTRO_REDO_PREFIX)

#: 書き直したほうがよい理由（この順に並べる）
OUTDATED_REASONS = ("old_version", "no_intro", "no_grounds")
#: 理由ごとの言い方（つなぐとき・「も」でつなぐとき・言い切るとき・「も」で言い切るとき）
_REASON_WORDS = {
    "old_version": ("前の版で作り", "前の版で作り", "前の版で作った", "前の版で作った"),
    "no_intro": ("名乗りがなく", "名乗りもなく", "名乗りがない", "名乗りもない"),
    "no_grounds": (
        "相手の事実に触れておらず",
        "相手の事実にも触れておらず",
        "相手の事実に触れていない",
        "相手の事実にも触れていない",
    ),
}
#: 文面の根拠（調査メモの事実）を確かめるのに使う、リードの欄
_GROUND_FIELDS = ("memo", "company", "industry", "region", "business", "owner_name")


@dataclass(frozen=True)
class Outdated:
    """書き直したほうがよい承認待ちと、その理由。"""

    id: int
    #: 前の版で作った（文面の方針・型が今の版と違う。採点・探し方だけの違いは数えない）
    old_version: bool
    #: 送信者の名乗りがない
    no_intro: bool
    #: 相手の調査メモに事実と URL がないか、本文がその事実に触れていない
    no_grounds: bool
    edited: bool

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(k for k in OUTDATED_REASONS if getattr(self, k))


def find_outdated(conn: sqlite3.Connection, home: Path) -> list[Outdated]:
    """承認待ちのうち、前の版の営業の設定で作ったもの、名乗りが入っていないもの、
    相手の事実に触れていないもの。home は営業の設定の置き場所（版の写しを比べる）。

    前の版は、文面の方針・型が今の版と違うときだけ数える（採点・探し方だけの変更は数えない）。
    名乗りは、送信者の名前が決まっているときだけ確かめる（会社名は任意）。
    """
    from salesai import leads, mailguide, settings

    current = strategy.current_version(conn)
    who = settings.load_send_settings(conn).sender
    company, name = who.company.strip(), who.name.strip()
    changed: dict[int, bool] = {}
    out: list[Outdated] = []
    for r in conn.execute(
        "SELECT d.id, d.strategy_version, d.body_ai, d.body_final, d.subject_ai, d.subject,"
        " l.memo, l.company, l.industry, l.region, l.business, l.owner_name"
        " FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.status = 'draft' ORDER BY d.id"
    ):
        version = int(r["strategy_version"])
        if version not in changed:
            changed[version] = strategy.writing_changed(home, version, current)
        body = str(r["body_final"])
        no_intro = bool(name and not mailguide.has_intro(body, company, name))
        lead = {k: r[k] for k in _GROUND_FIELDS}
        no_grounds = not (leads.has_grounds(lead) and leads.uses_grounds(body, lead))
        if changed[version] or no_intro or no_grounds:
            edited = r["body_ai"] != r["body_final"] or r["subject_ai"] != r["subject"]
            out.append(Outdated(r["id"], changed[version], no_intro, no_grounds, edited))
    return out


def outdated_drafts(conn: sqlite3.Connection, home: Path) -> dict[str, list[int]]:
    """書き直したほうがよい承認待ちの番号。人が直したものは分けて返す。"""
    found = find_outdated(conn, home)
    return {
        "untouched": [o.id for o in found if not o.edited],
        "edited": [o.id for o in found if o.edited],
    }


def _reason_label(reasons: tuple[str, ...]) -> str:
    """理由の組み合わせの言い方（例「前の版で作り、名乗りもない」）。"""
    words = []
    for i, k in enumerate(reasons):
        joining, joining_mo, last, last_mo = _REASON_WORDS[k]
        if i < len(reasons) - 1:
            words.append(joining_mo if i else joining)
        else:
            words.append(last_mo if i else last)
    return "、".join(words)


#: 理由が1つだけのときのお知らせの言い方
_SINGLE_REASON = {
    ("old_version",): "前の版の営業の設定で作った文面です（今は版 {version}）",
    ("no_intro",): "送信者の名乗りがない文面です",
    ("no_grounds",): "相手の会社だけの事実（調査メモ）に触れていない文面です",
}


def outdated_summary(found: list[Outdated], version: int) -> str:
    """承認待ちの画面のお知らせの文。理由の組み合わせごとに数える（同じ下書きを二度数えない）。"""
    groups: dict[tuple[str, ...], int] = {}
    for o in found:
        groups[o.reasons] = groups.get(o.reasons, 0) + 1
    if len(groups) == 1:
        reasons, n = next(iter(groups.items()))
        if reasons in _SINGLE_REASON:
            return f"承認待ちのうち {n} 件は、{_SINGLE_REASON[reasons].format(version=version)}。"
    order = sorted(groups, key=lambda rs: (len(rs), [OUTDATED_REASONS.index(k) for k in rs]))
    parts = "、".join(f"{_reason_label(rs)}文面 {groups[rs]} 件" for rs in order)
    return f"承認待ちのうち {len(found)} 件は、今の設定と合っていません（{parts}）。"


_INTRO_REDO = (
    "送信者の名乗りが入っていません。"
    "`salesai draft guide` の「名乗り」のとおりに、本文のはじめに書いてください"
)
_GROUNDS_REDO = (
    "相手の会社だけの事実に触れていません。調査メモ（memo）にその会社だけの事実とページの URL が"
    "なければ、先にその会社のサイトを読み、`salesai lead update` で memo に書き足してから、"
    "その事実に触れて書き直してください。サイトに事実が見つからなければ、書き直さずにそう伝えてください"
)


def _redo_comment(o: Outdated, version: int) -> str:
    parts = []
    if o.old_version:
        parts.append(
            f"{OUTDATED_REDO_PREFIX}（版 {version}）、今の文面の型と方針で書き直してください"
        )
    if o.no_intro:
        parts.append(_INTRO_REDO)
    if o.no_grounds:
        parts.append(_GROUNDS_REDO)
    text = "。".join(parts)
    return text if o.old_version else f"{INTRO_REDO_PREFIX}{text}"


def redo_outdated(conn: sqlite3.Connection, home: Path, actor: str = "user") -> int:
    """書き直したほうがよい承認待ち（人が直していないもの）に、理由を書いて書き直しを頼む。"""
    version = strategy.current_version(conn)
    targets = [o for o in find_outdated(conn, home) if not o.edited]
    for o in targets:
        request_redo(conn, o.id, _redo_comment(o, version), actor=actor)
    return len(targets)


# ---- 送る前の自動の点検 ----------------------------------------------------------------------


def advice(conn: sqlite3.Connection, draft: dict[str, Any], messaging: str) -> list[str]:
    """下書きの直したほうがよい点（保存と承認は止めない）。"""
    from salesai import leads, mailguide

    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (draft["lead_id"],)).fetchone()
    about = "\n".join(str(lead[k] or "") for k in LEAD_FACTS) if lead is not None else ""
    out = mailguide.check(
        str(draft["subject"]), str(draft["body_final"]), messaging=messaging, about_lead=about
    )
    if lead is not None and not leads.uses_grounds(str(draft["body_final"]), dict(lead)):
        out.append(NO_GROUNDS_USED)
    if (similar := _similar_advice(conn, draft)) is not None:
        out.append(similar)
    return out


NO_GROUNDS_USED = (
    "相手の調査メモにある事実が本文に出てきません。どの会社にも当てはまる文ではなく、"
    "メモの事実（施工事例の名前・取り組みなど）に触れてください"
)


#: 相手について調べた内容の欄
LEAD_FACTS = ("company", "business", "stores", "employees", "revenue", "memo")


# ---- ほかの文面との重なり ---------------------------------------------------------------------

#: 見比べる、最近の文面の数（却下・書き直しを頼んだものは除く）
SIMILAR_RECENT = 30
#: 見比べる文の長さの下限（空白を除いた文字数。短い決まり文句は数えない）
SIMILAR_MIN_CHARS = 15
#: 同じ文が、ほかの何通以上にあれば重なりとして数えるか
SIMILAR_MIN_DRAFTS = 2
#: 重なった文がいくつ以上あれば知らせるか
SIMILAR_MIN_SENTENCES = 3
#: この言葉がある段落（あて名・あいさつ・名乗り）は見比べない
_INTRO_MARKS = ("ご担当者", "初めてご連絡", "申します")
#: この言葉がある文（結び・断りやすい一文）は見比べない
_CLOSING_MARKS = (
    "よろしくお願い",
    "ご返信には及びません",
    "ご不要でしたら",
    "失礼いたします",
    "お忙しいところ",
)
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?\n]+")


def _squash(text: str) -> str:
    """全角・半角と空白の違いをならす。"""
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text))


def _sentences(body: str, skip: tuple[str, ...]) -> list[str]:
    """見比べる文（あて名・あいさつ・名乗り・結び、相手や送信者の名前のある段落を除く）。本文の順。"""
    out: dict[str, None] = {}
    for para in re.split(r"\n\s*\n", _norm(body)):
        flat = _squash(para)
        if any(m in flat for m in (*_INTRO_MARKS, *skip)):
            continue
        for raw in _SENTENCE_SPLIT_RE.split(para):
            s = _squash(raw)
            if len(s) >= SIMILAR_MIN_CHARS and not any(m in s for m in _CLOSING_MARKS):
                out[s] = None
    return list(out)


def similar_sentences(conn: sqlite3.Connection, draft: dict[str, Any]) -> list[str]:
    """この下書きの文のうち、最近のほかの文面の2通以上にも同じ文があるもの。"""
    from salesai import settings

    who = settings.load_send_settings(conn).sender
    names = tuple(n for n in (_squash(who.company), _squash(who.name)) if n)
    rows = conn.execute(
        "SELECT d.body_final, l.company FROM drafts d JOIN leads l ON l.id = d.lead_id"
        " WHERE d.id != ? AND d.lead_id != ? AND d.status NOT IN ('rejected', 'redo_requested')"
        " ORDER BY d.updated_at DESC, d.id DESC LIMIT ?",
        (draft["id"], draft["lead_id"], SIMILAR_RECENT),
    ).fetchall()
    seen: dict[str, int] = {}
    for r in rows:
        for s in _sentences(str(r["body_final"]), names):
            seen[s] = seen.get(s, 0) + 1
    lead = conn.execute("SELECT company FROM leads WHERE id = ?", (draft["lead_id"],)).fetchone()
    company = _squash(str(lead["company"] or "")) if lead is not None else ""
    mine = _sentences(str(draft["body_final"]), (*names, *((company,) if company else ())))
    return [s for s in mine if seen.get(s, 0) >= SIMILAR_MIN_DRAFTS]


def _similar_advice(conn: sqlite3.Connection, draft: dict[str, Any]) -> str | None:
    same = similar_sentences(conn, draft)
    if len(same) < SIMILAR_MIN_SENTENCES:
        return None
    sample = same[0] if len(same[0]) <= 30 else same[0][:30] + "…"
    return (
        f"ほかの文面と同じ文が {len(same)} つあります（「{sample}」など）。"
        "ほぼ同じメールが何通も届くと、迷惑メールと見られやすくなります。"
        "2段落目からも、この会社の様子や調べた事実に合わせて書き分けてください"
    )
