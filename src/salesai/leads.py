"""リード（leads テーブル）。入力の検証、ドメインでの重複排除、適格判定（FR-02、FR-03）。"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from salesai import rules
from salesai.clock import iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, ValidationError
from salesai.textcheck import detect_no_solicit, generic_grams, grams

ELIGIBILITY = ("ok", "no_solicit", "captcha", "no_contact", "excluded")

MAX_MEMO = 2000


def normalize_domain(url: str) -> str:
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _valid_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.hostname) and "." in (p.hostname or "")


#: 区分の見本（プロファイルの targeting.md の「## 区分」が優先される。strategy.categories）
CATEGORIES = {
    "school": "スクール・養成講座の運営者",
    "content": "オンライン講座・コンテンツの販売者",
    "multi_store": "複数店舗の店舗ビジネスの経営者",
    "other": "その他の条件に合う企業",
    "unset": "未分類",
}


def resolve_category(raw: str, categories: dict[str, str]) -> str | None:
    """区分を名前に直す。名前・表示名・上から順の A/B/C… のどれでも受け付ける。"""
    raw = raw.strip()
    if raw in categories:
        return raw
    if raw.lower() in categories:
        return raw.lower()
    names = [k for k in categories if k != "unset"]
    if len(raw) == 1 and raw.isascii() and raw.isalpha():
        index = ord(raw.upper()) - ord("A")
        return names[index] if 0 <= index < len(names) else None
    for k, v in categories.items():
        if raw == v:
            return k
    return None


CLIENT_EVALS = {"want": "営業したい", "conditional": "条件次第で営業したい", "no": "営業対象外"}
_EVAL_ALIASES = {
    **{v: k for k, v in CLIENT_EVALS.items()},
    "条件次第": "conditional",
    "対象外": "no",
}
DEAL_STATUSES = {
    "none": "未対応",
    "replied": "返信あり",
    "meeting_set": "商談設定済み",
    "proposal": "提案中",
    "won": "成約",
    "lost": "失注",
}
#: 「分からない」を表す値。推測で埋めず、NULL（画面では「未確認」）にする
UNKNOWN_WORDS = {"未確認", "不明", "unknown", "n/a", "na", "-", "?", "？"}
#: 確認できた場合だけ入れる任意の文字列項目
TEXT_FIELDS = (
    "owner_name",
    "business",
    "instagram_url",
    "other_sns",
    "sns_activity",
    "revenue",
    "employees",
    "stores",
)
_INSTAGRAM_RE = re.compile(r"^https?://(www\.)?instagram\.com/([A-Za-z0-9_.]{1,30})(/.*)?$")


def normalize_instagram(url: str) -> str | None:
    """Instagram のプロフィール URL をそろえる（/reels/ などは取り除く）。不正なら None。"""
    m = _INSTAGRAM_RE.match(url.strip())
    if not m or m.group(2).lower() in ("p", "reel", "reels", "explore", "stories"):
        return None
    return f"https://www.instagram.com/{m.group(2).lower()}/"


def lead_key(url: str) -> str:
    """重複を見分ける鍵。通常はドメイン、Instagram だけの事業者は instagram.com/<名前>。"""
    insta = normalize_instagram(url)
    if insta:
        return "instagram.com/" + insta.rstrip("/").rsplit("/", 1)[-1]
    return normalize_domain(url)


def is_own_page(
    page_url: str, lead_url: str, instagram_url: str | None, other_sns: str | None
) -> bool:
    """page_url が、その事業者自身のサイトか自身の SNS のページかを確かめる。

    名簿サイト・まとめサイト・他人のページに載っているアドレスは「本人が公表した」とは言えないため使わない。
    """
    insta_page = normalize_instagram(page_url)
    if insta_page:
        return insta_page in {
            normalize_instagram(lead_url),
            normalize_instagram(instagram_url or ""),
        }
    page_host = normalize_domain(page_url)
    lead_host = normalize_domain(lead_url)
    if (
        lead_host
        and not normalize_instagram(lead_url)
        and (page_host == lead_host or page_host.endswith("." + lead_host))
    ):
        return True
    for sns in (other_sns or "").split():
        if _valid_url(sns) and page_url.rstrip("/").lower().startswith(sns.rstrip("/").lower()):
            return True
    return False


def _check_email_source(values: dict[str, Any], lead_url: str, errors: list[str]) -> None:
    """email には、本人のサイトか SNS で公表されていたページが必要（2026-11-27 決定）。"""
    if not values.get("email"):
        values["email_source_url"] = None
        return
    source = values.get("email_source_url")
    if not source:
        errors.append(
            "email を入れるときは、そのアドレスが載っていたページの URL を email_source_url に"
            "入れてください（本人が公表している事業用アドレスだけに送るため）"
        )
    elif not is_own_page(
        str(source), lead_url, values.get("instagram_url"), values.get("other_sns")
    ):
        errors.append(
            f"email_source_url（{source}）が、この事業者自身のサイトや SNS ではありません。"
            "名簿サイトや他人のページに載っているアドレスは使えません"
        )


def _unknown(value: Any) -> bool:
    return value is None or str(value).strip().lower() in UNKNOWN_WORDS or not str(value).strip()


@dataclass(frozen=True)
class LeadInput:
    company: str
    url: str
    source_url: str
    industry: str = ""
    region: str = ""
    size: str = ""
    email: str | None = None
    #: email が載っていたページ（本人のサイトか本人の SNS）。email があるときは必須
    email_source_url: str | None = None
    form_url: str | None = None
    memo: str = ""
    #: サイトで見つけた「営業お断り」の文言（なければ空）
    no_solicit_text: str = ""
    #: フォームに CAPTCHA があるか
    captcha: bool = False
    # ---- クライアント仕様書の項目（確認できたものだけ） ----
    category: str = "unset"
    owner_name: str | None = None
    business: str | None = None
    instagram_url: str | None = None
    other_sns: str | None = None
    sns_activity: str | None = None
    revenue: str | None = None
    employees: str | None = None
    stores: str | None = None
    fit_score: int | None = None
    fit_reason: str = ""
    similarity_score: int | None = None
    similarity_reason: str = ""
    evidence_urls: tuple[str, ...] = ()
    verified: bool = False
    source: str = "web"
    #: 見つけた探し方（search：検索 / list：一覧ページ / instagram）と、その検索語や一覧ページ
    source_kind: str = ""
    source_list: str = ""
    #: 優先条件を確かめた記録（保存する形の JSON）
    priority_checks: str = ""


#: 見つけた探し方
SOURCE_KINDS = ("", "search", "list", "instagram")
_FIELDS = {f for f in LeadInput.__dataclass_fields__}
_UPDATE_FIELDS = _FIELDS - {"company", "url"}


def _parse_priority_checks(value: Any, errors: list[str]) -> str:
    """優先条件を確かめた記録を検証する。当てはまる・当てはまらないには、事実とページが要る。"""
    if not isinstance(value, list) or not all(isinstance(c, dict) for c in value):
        errors.append(
            'priority_checks は [{"condition": "条件", "met": true/false/null, '
            '"evidence": "確かめた事実", "url": "確かめたページ"}] の形にしてください'
        )
        return ""
    out: list[dict[str, Any]] = []
    for c in value:
        condition = str(c.get("condition") or "").strip()
        met = c.get("met")
        evidence = str(c.get("evidence") or "").strip()
        url = str(c.get("url") or "").strip()
        if (
            not condition
            or met not in (True, False, None)
            or isinstance(met, int | float) != (isinstance(met, bool))
        ):
            errors.append("priority_checks の condition は必須、met は true・false・null です")
        elif met is not None and (not evidence or not _valid_url(url)):
            errors.append(
                f"priority_checks「{condition}」は、確かめた事実（evidence）と"
                "ページ（url）を書いてください。確かめられなければ met を null にします"
            )
        else:
            known = {"condition": condition[:200], "met": met}
            out.append({**known, "evidence": evidence[:300], "url": url[:500]})
    return json.dumps(out, ensure_ascii=False)


#: 優先条件を1つも確かめられていない相手の、点数の上限（70点以上が「優先」）
UNPROVEN_SCORE_MAX = 69


def apply_priorities(lead: LeadInput, conditions: tuple[str, ...]) -> LeadInput:
    """優先条件を、すべて確かめた記録があるか調べる。当てはまる証拠がなければ優先の点にしない。"""
    if not conditions:
        return lead
    checks = {c["condition"]: c for c in json.loads(lead.priority_checks or "[]")}
    missing = [c for c in conditions if c not in checks]
    strange = [c for c in checks if c not in conditions]
    if missing or strange:
        raise ValidationError(
            "priority_checks_required",
            "優先条件を確かめた記録が足りません",
            hint="priority_checks に、targeting.md の「## 優先条件」を1つずつ、"
            "書かれたとおりの言葉で入れてください（確かめられなければ met は null）。"
            + (f"足りない: {' / '.join(missing)}。" if missing else "")
            + (f"条件にない: {' / '.join(strange)}。" if strange else ""),
        )
    proven = any(checks[c]["met"] is True for c in conditions)
    if proven or lead.fit_score is None or lead.fit_score <= UNPROVEN_SCORE_MAX:
        return lead
    note = f"\n優先条件に当てはまる証拠がないため、{UNPROVEN_SCORE_MAX}点まで"
    return replace(lead, fit_score=UNPROVEN_SCORE_MAX, fit_reason=lead.fit_reason + note)


def _parse_common(
    obj: dict[str, Any], errors: list[str], categories: dict[str, str] | None = None
) -> dict[str, Any]:
    """新規と更新で共通の項目を検証し、保存する値に変える。渡されなかった項目は含めない。"""
    out: dict[str, Any] = {}
    for key in ("source_url", "form_url", "email_source_url"):
        v = obj.get(key)
        if v and not _valid_url(str(v)):
            errors.append(f"{key} は http(s):// で始まるURLにしてください: {v}")
        elif key in obj:
            out[key] = str(v).strip() if v else None
    email = obj.get("email")
    if email and not rules.is_valid_email(str(email).strip()):
        errors.append(f"email の形式が不正です: {email}")
    elif "email" in obj:
        out["email"] = str(email).strip().lower() if email else None
    for key in ("industry", "region", "size", "memo", "no_solicit_text"):
        if key in obj:
            out[key] = str(obj.get(key) or "").strip()
    if len(str(obj.get("memo") or "")) > MAX_MEMO:
        errors.append(f"memo は {MAX_MEMO} 文字以内にしてください")
    if "captcha" in obj:
        out["captcha"] = bool(obj["captcha"])
    if "verified" in obj:
        out["verified"] = bool(obj["verified"])
    if "category" in obj:
        cats = categories or CATEGORIES
        raw = str(obj.get("category") or "").strip()
        cat = resolve_category(raw, cats)
        if cat is None:
            names = [k for k in cats if k != "unset"]
            errors.append(f"category は {names} のどれかです（上から順に A/B/C… でも可）: {raw}")
        else:
            out["category"] = cat
    if "source_kind" in obj:
        kind = str(obj.get("source_kind") or "").strip()
        if kind not in SOURCE_KINDS:
            errors.append(f"source_kind は {', '.join(k for k in SOURCE_KINDS if k)} のどれかです")
        else:
            out["source_kind"] = kind
    if "source_list" in obj:
        out["source_list"] = str(obj.get("source_list") or "").strip()[:300]
    if "source" in obj:
        if obj["source"] not in ("web", "instagram"):
            errors.append("source は web か instagram です")
        else:
            out["source"] = obj["source"]
    for key in TEXT_FIELDS:
        if key in obj:
            v = obj.get(key)
            if isinstance(v, list | tuple):
                v = " ".join(str(x) for x in v)
            out[key] = None if _unknown(v) else str(v).strip()
    if out.get("instagram_url"):
        insta = normalize_instagram(str(out["instagram_url"]))
        if insta is None:
            errors.append(
                "instagram_url はプロフィールの URL にしてください"
                f"（例: https://www.instagram.com/アカウント名/）: {out['instagram_url']}"
            )
        else:
            out["instagram_url"] = insta
    for score, reason in (("fit_score", "fit_reason"), ("similarity_score", "similarity_reason")):
        if score in obj and obj[score] is not None:
            try:
                n = int(obj[score])
            except (TypeError, ValueError):
                errors.append(f"{score} は 0〜100 の整数です")
                continue
            if not 0 <= n <= 100:
                errors.append(f"{score} は 0〜100 の整数です")
                continue
            if not str(obj.get(reason) or "").strip():
                errors.append(f"{score} を付けるときは {reason}（理由）も書いてください")
                continue
            out[score] = n
            out[reason] = str(obj[reason]).strip()
        elif reason in obj:
            out[reason] = str(obj.get(reason) or "").strip()
    if "priority_checks" in obj:
        out["priority_checks"] = _parse_priority_checks(obj["priority_checks"], errors)
    if "evidence_urls" in obj:
        urls = obj["evidence_urls"]
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list) or not all(isinstance(u, str) for u in urls):
            errors.append("evidence_urls は URL の配列にしてください")
        else:
            bad = [u for u in urls if not _valid_url(u)]
            if bad:
                errors.append(f"evidence_urls に URL でないものがあります: {bad}")
            else:
                out["evidence_urls"] = tuple(dict.fromkeys(u.strip() for u in urls))
    return out


def parse_input(obj: Any, categories: dict[str, str] | None = None) -> LeadInput:
    """AI が渡す JSON を検証する。不正なら保存せず、直し方を返す。"""
    if not isinstance(obj, dict):
        raise ValidationError("invalid_json", "リードは JSON オブジェクトで渡してください")
    errors: list[str] = []
    unknown = set(obj) - _FIELDS
    if unknown:
        errors.append(f"知らない項目があります: {sorted(unknown)}（使える項目: {sorted(_FIELDS)}）")
    for key in ("company", "url", "source_url"):
        if not str(obj.get(key) or "").strip():
            errors.append(f"{key} は必須です")
    if obj.get("url") and not _valid_url(str(obj["url"])):
        errors.append(f"url は http(s):// で始まるURLにしてください: {obj['url']}")
    values = _parse_common(obj, errors, categories)
    if obj.get("url") and _valid_url(str(obj["url"])):
        _check_email_source(values, str(obj["url"]).strip(), errors)
    if errors:
        raise ValidationError(
            "invalid_lead", "リードの入力が不正です", hint=" / ".join(errors), details=errors
        )
    url = str(obj["url"]).strip()
    # 公式サイトがなく Instagram だけの事業者は、url に Instagram を入れてよい
    if normalize_instagram(url) and not values.get("instagram_url"):
        values["instagram_url"] = normalize_instagram(url)
    return LeadInput(company=str(obj["company"]).strip(), url=url, **values)


def verify_email(lead: LeadInput) -> LeadInput:
    """登録時に、掲載ページにアドレスが載っていて拒否の表示がないかを確かめる。

    ページを読めない・アドレスが見つからないときは登録しない（ValidationError）。
    拒否の表示があれば、登録はするが「営業お断り」（送信対象外）にする。
    """
    if not lead.email or not lead.email_source_url:
        return lead
    from salesai import pagecheck

    result = pagecheck.check(lead.email_source_url, lead.email)
    if result.refusal:
        return replace(lead, no_solicit_text=lead.no_solicit_text or result.refusal)
    if not result.ok:
        raise ValidationError(
            "email_not_verified",
            "メールアドレスの掲載ページを確認できませんでした",
            hint=result.reason,
        )
    return lead


_MEMO_PART_RE = re.compile(r"(.*?)[（(]?\s*(https?://[^\s）)]+)\s*[）)]?", re.DOTALL)


def memo_facts(memo: str) -> list[tuple[str, str]]:
    """調査メモを、事実とそのページの組に分ける（URL の前に書いた文が、その URL の事実）。"""
    out = []
    for text, url in _MEMO_PART_RE.findall(memo or ""):
        fact = text.strip(" 　。、,.\n")
        if fact:
            out.append((fact, url.rstrip("。、,.")))
    return out


def verify_claims(
    company: str, memo: str | None, checks: list[dict[str, Any]] | None
) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """メモの事実と、優先条件の証拠が、書かれたページに載っているかを確かめる。

    - メモ：読めたページに、事実が1つも載っていなければ登録しない（ValidationError）。
      載っていない事実があれば、知らせる。ページが読めないときは、確かめずに通す。
    - 優先条件：証拠がページに載っていなければ「未確認」（met を null）に戻す。
    戻り値は、直した優先条件の記録と、知らせること。
    """
    from salesai import pagecheck

    pages: dict[str, tuple[str, str]] = {}

    def page(url: str) -> tuple[str, str]:
        if url not in pages:
            pages[url] = pagecheck.fetch_page(url)
        return pages[url]

    def reader(url: str) -> str:
        return page(url)[0]

    def judge_fact(fact: str, url: str) -> str:
        found = pagecheck.confirm_claim(url, fact, ignore=company, reader=reader)
        if found == "ok" and pagecheck.title_only(fact, page(url)[1], _company_key(company)):
            return "title"
        return found

    notes: list[str] = []
    facts = memo_facts(memo or "")
    if facts:
        results = [(fact, url, judge_fact(fact, url)) for fact, url in facts]
        titles = [f"「{fact[:60]}」" for fact, _, r in results if r == "title"]
        if titles and not any(r == "ok" for _, _, r in results):
            raise ValidationError(
                "memo_is_title",
                "調査メモが、ページの題名や種類の名前を写しただけです",
                hint="その会社だけの中身の事実（事例の名前・場所・工事の内容・最近の取り組み・受賞など）を、"
                "ページで読んだとおりに書いてください。ページの題名（例「施工事例｜〇〇工務店」）や、"
                "「戸建住宅」のようなページの種類の名前だけでは、文面を書けません: "
                + " / ".join(titles),
            )
        missing = [f"「{fact[:60]}」（{url}）" for fact, url, r in results if r == "missing"]
        if missing and not any(r == "ok" for _, _, r in results):
            raise ValidationError(
                "memo_not_on_page",
                "調査メモの事実が、書いたページに見つかりません",
                hint="そのページに載っている言葉で事実を書き直すか、事実が載っているページの URL に"
                "直してください（日付は、ページにある年と月のとおりに）。見つからない: "
                + " / ".join(missing),
            )
        notes += [f"メモの事実がページに見つかりません: {m}" for m in missing]
    if not checks:
        return checks, notes
    fixed = []
    for c in checks:
        if c.get("met") is not None and c.get("evidence") and c.get("url"):
            r = pagecheck.confirm_claim(
                str(c["url"]), str(c["evidence"]), ignore=company, updates_only=True, reader=reader
            )
            if r == "missing":
                notes.append(
                    f"優先条件「{c.get('condition')}」の証拠が、ページに見つからないため未確認にしました"
                    "（日付は、更新の日として載っているものだけを数えます。設立日や画像の名前は数えません）"
                )
                c = {**c, "met": None, "evidence": f"（ページで確かめられず）{c['evidence']}"[:300]}
        fixed.append(c)
    return fixed, notes


def check_lead_claims(lead: LeadInput) -> tuple[LeadInput, list[str]]:
    """登録の前に、メモと優先条件の証拠をページで確かめる。"""
    checks = priority_list(lead.priority_checks) if lead.priority_checks else None
    fixed, notes = verify_claims(lead.company, lead.memo, checks)
    if fixed is not None and fixed != checks:
        lead = replace(lead, priority_checks=json.dumps(fixed, ensure_ascii=False))
    return lead, notes


def exclusion_reason(value: Any, conditions: tuple[str, ...]) -> str | None:
    """除外の条件を確かめた記録を調べ、当てはまる条件があればその理由を返す。

    条件ごとの記録（当てはまる true・当てはまらない false・未確認 null）が必須。
    当てはまるときは、確かめた事実とページが要る。
    """
    if not conditions:
        return None
    rows = value if isinstance(value, list) else None
    if rows is None or not all(isinstance(c, dict) for c in rows):
        rows = []
    checks = {str(c.get("condition") or "").strip(): c for c in rows}
    missing = [c for c in conditions if c not in checks]
    bad = [
        c
        for c in conditions
        if c in checks
        and (
            checks[c].get("met") not in (True, False, None)
            or (
                checks[c].get("met") is True
                and (
                    not checks[c].get("evidence") or not _valid_url(str(checks[c].get("url") or ""))
                )
            )
        )
    ]
    if missing or bad:
        raise ValidationError(
            "exclusion_checks_required",
            "除外の条件を確かめた記録が足りません",
            hint='exclusion_checks に [{"condition": "条件", "met": true/false/null}] の形で、'
            "targeting.md の「## 足切り」「## 除外条件」の次の条件を1つずつ、書かれたとおりの言葉で"
            "入れてください。当てはまる（true）ときは evidence（確かめた事実）と"
            " url（ページ）も書きます。"
            + (f"足りない: {' / '.join(missing)}。" if missing else "")
            + (f"直す: {' / '.join(bad)}。" if bad else ""),
        )
    hit = next((c for c in conditions if checks[c].get("met") is True), None)
    return f"除外: {hit[:60]}" if hit else None


#: 下調べ（lead precheck）を登録の前に済ませている必要があるか（テストで切り替える）
PRECHECK_REQUIRED = True
#: 下調べの記録を使える日数
PRECHECK_DAYS = 7


def record_precheck(conn: sqlite3.Connection, url: str, now: datetime | None = None) -> None:
    """下調べをした相手を記録する（登録のときに確かめる）。"""
    domain = normalize_domain(url)
    if not domain:
        return
    with conn:
        conn.execute(
            "INSERT INTO lead_prechecks(domain, checked_at) VALUES (?, ?)"
            " ON CONFLICT(domain) DO UPDATE SET checked_at = excluded.checked_at",
            (domain, iso(now or system_clock())),
        )


def require_precheck(
    conn: sqlite3.Connection, lead: LeadInput, now: datetime | None = None
) -> None:
    """公式サイトのある相手は、下調べを済ませてからでないと登録しない（1社ずつ読ませるため）。"""
    if not PRECHECK_REQUIRED or normalize_instagram(lead.url):
        return
    from datetime import timedelta

    since = iso((now or system_clock()) - timedelta(days=PRECHECK_DAYS))
    row = conn.execute(
        "SELECT 1 FROM lead_prechecks WHERE domain = ? AND checked_at >= ?",
        (normalize_domain(lead.url), since),
    ).fetchone()
    if row is None:
        raise ValidationError(
            "not_prechecked",
            f"{lead.company} のサイトを、まだ下調べしていません",
            hint=f"先に salesai lead precheck {lead.url} --json で下調べし、"
            "見つかったページを読んで確かめてから登録してください",
        )


_REASON_LINE_RE = re.compile(r"^\s*[-*]?\s*(.+?)\s*[:：]\s*(\d+)\s*点?\s*[（(](.+)[）)]\s*$")
#: 理由の文が、これより短ければ見比べない（「SNS は問わない」など、同じでよい短い文）
_COPY_MIN = 12
#: 最近の何社と見比べるか
COPY_RECENT = 100


def _reason_texts(fit_reason: str) -> set[str]:
    """点を付けた項目の根拠の文（0点の項目と短い文は除く）。"""
    out = set()
    for line in (fit_reason or "").splitlines():
        m = _REASON_LINE_RE.match(line)
        if m and int(m.group(2)) > 0:
            text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", m.group(3)))
            if len(text) >= _COPY_MIN:
                out.add(text)
    return out


def _flat_text(text: str | None) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


def copied_texts(
    conn: sqlite3.Connection,
    url: str,
    fit_reason: str | None,
    business: str | None,
    earlier: list[LeadInput] | None = None,
) -> list[str]:
    """採点の理由や事業内容が、ほかの2社以上と同じ文になっているもの（使い回しの文）。"""
    rows = conn.execute(
        "SELECT domain, fit_reason, business FROM leads ORDER BY id DESC LIMIT ?", (COPY_RECENT,)
    ).fetchall()
    domain = lead_key(url)
    others = [
        (str(r["fit_reason"] or ""), str(r["business"] or ""))
        for r in rows
        if r["domain"] != domain
    ]
    others += [(e.fit_reason, e.business or "") for e in earlier or [] if lead_key(e.url) != domain]
    problems = []
    for text in sorted(_reason_texts(fit_reason or "")):
        if sum(text in _reason_texts(reason) for reason, _ in others) >= 2:
            problems.append(f"採点の理由「{text[:40]}」")
    flat = _flat_text(business)
    if len(flat) >= _COPY_MIN and sum(flat == _flat_text(b) for _, b in others) >= 2:
        problems.append(f"事業内容「{flat[:40]}」")
    return problems


def refuse_copied(problems: list[str]) -> None:
    if problems:
        raise ValidationError(
            "copied_text",
            "ほかの会社と同じ文を使い回しています",
            hint="その会社のページで確かめたことを、その会社の言葉で書いてください"
            "（まとめて機械的に登録しない）。同じ文: " + " / ".join(problems),
        )


def counts_toward_target(lead: dict[str, Any]) -> bool:
    """送れる数（lead today の stock）に数えるリードか（sendable_stock と同じ条件）。"""
    score = lead.get("fit_score")
    return lead.get("eligibility") == "ok" and (score is None or int(score) >= MIN_SEND_SCORE)


def judge(lead: LeadInput) -> tuple[str, str]:
    """適格判定と、その根拠の文言を返す（FR-03）。"""
    found = detect_no_solicit(lead.no_solicit_text, lead.memo)
    if lead.no_solicit_text or found:
        return "no_solicit", found or lead.no_solicit_text
    if not lead.email and not lead.form_url:
        return "no_contact", "公開メールアドレスと問い合わせフォームが見つかりません"
    if not lead.email and lead.captcha:
        return "captcha", "問い合わせフォームに CAPTCHA があります"
    return "ok", ""


#: 既存のリードにまとめるとき、空いていれば補う項目
_FILL = ("industry", "region", "size", "form_url", "memo", *TEXT_FIELDS)
#: 新しい調査結果があれば上書きする項目
_OVERWRITE = (
    "fit_score",
    "fit_reason",
    "similarity_score",
    "similarity_reason",
    "priority_checks",
)


def _merge_updates(existing: sqlite3.Row, lead: LeadInput) -> dict[str, Any]:
    updates: dict[str, Any] = {}
    # メールアドレスと、その掲載ページは必ず組で入れる
    if lead.email and lead.email_source_url and not existing["email"]:
        updates["email"] = lead.email
        updates["email_source_url"] = lead.email_source_url
    elif lead.email and lead.email == existing["email"] and not existing["email_source_url"]:
        updates["email_source_url"] = lead.email_source_url
    for key in _FILL:
        new = getattr(lead, key)
        if new and not existing[key]:
            updates[key] = new
    for key in _OVERWRITE:
        new = getattr(lead, key)
        if new not in (None, ""):
            updates[key] = new
    if lead.category != "unset" and existing["category"] == "unset":
        updates["category"] = lead.category
    if lead.verified and not existing["verified"]:
        updates["verified"] = 1
    if lead.evidence_urls:
        merged = list(
            dict.fromkeys(
                [*filter(None, existing["evidence_urls"].split("\n")), *lead.evidence_urls]
            )
        )
        if merged != existing["evidence_urls"].split("\n"):
            updates["evidence_urls"] = "\n".join(merged)
    return updates


def _find_existing(conn: sqlite3.Connection, key: str, instagram: str | None) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM leads WHERE domain = ?", (key,)
    ).fetchone()
    if row is None and instagram:
        # 公式サイトの事業者と Instagram だけの候補が同じ事業者なら、1件として扱う
        row = conn.execute(
            "SELECT * FROM leads WHERE instagram_url = ? ORDER BY id LIMIT 1", (instagram,)
        ).fetchone()
    return row


def add_lead(
    conn: sqlite3.Connection,
    lead: LeadInput,
    now: datetime | None = None,
    actor: str = "ai",
    verify: bool = True,
) -> dict[str, Any]:
    """リードを保存する。

    同じドメイン（または同じ Instagram）があれば1件にまとめ、空の項目だけ補い、
    duplicate=true を返す。適合スコアなどの評価は新しい値で上書きする。
    """
    domain = lead_key(lead.url)
    if not domain:
        raise ValidationError("invalid_url", f"URL からドメインを取り出せません: {lead.url}")
    if verify:
        lead = verify_email(lead)
    stamp = iso(now or system_clock())
    eligibility, evidence = judge(lead)
    existing = _find_existing(conn, domain, lead.instagram_url)
    if existing is not None:
        updates = _merge_updates(existing, lead)
        # 一度「対象外」と判定されたものは、後からの追加で ok に戻さない
        if existing["eligibility"] == "ok" and eligibility != "ok":
            updates["eligibility"] = eligibility
            updates["eligibility_evidence"] = evidence
        elif existing["eligibility"] == "no_contact" and eligibility == "ok":
            updates["eligibility"] = "ok"
            updates["eligibility_evidence"] = ""
        if updates:
            updates["updated_at"] = stamp
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(
                f"UPDATE leads SET {cols} WHERE id = ?",  # noqa: S608
                (*updates.values(), existing["id"]),
            )
        out = get_lead(conn, int(existing["id"]))
        out["duplicate"] = True
        return out
    cur = conn.execute(
        "INSERT INTO leads(company, domain, url, industry, region, size, email, form_url,"
        " source_url, memo, eligibility, eligibility_evidence, created_at, updated_at,"
        " category, owner_name, business, instagram_url, other_sns, sns_activity, revenue,"
        " employees, stores, fit_score, fit_reason, similarity_score, similarity_reason,"
        " evidence_urls, verified, source, email_source_url, source_kind, source_list,"
        " priority_checks)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
        " ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            lead.company,
            domain,
            lead.url,
            lead.industry,
            lead.region,
            lead.size,
            lead.email,
            lead.form_url,
            lead.source_url,
            lead.memo,
            eligibility,
            evidence,
            stamp,
            stamp,
            lead.category,
            lead.owner_name,
            lead.business or "",
            lead.instagram_url,
            lead.other_sns or "",
            lead.sns_activity,
            lead.revenue,
            lead.employees,
            lead.stores,
            lead.fit_score,
            lead.fit_reason,
            lead.similarity_score,
            lead.similarity_reason,
            "\n".join(lead.evidence_urls),
            int(lead.verified),
            lead.source,
            lead.email_source_url,
            lead.source_kind,
            lead.source_list,
            lead.priority_checks,
        ),
    )
    # 候補の置き場にあれば「確かめた」にする
    conn.execute("UPDATE lead_candidates SET status = 'checked' WHERE domain = ?", (domain,))
    conn.execute("DELETE FROM lead_rejects WHERE domain = ?", (domain,))
    audit(conn, actor, "lead.add", domain, eligibility, now=now)
    out = get_lead(conn, int(cur.lastrowid or 0))
    out["duplicate"] = False
    return out


def update_lead(
    conn: sqlite3.Connection,
    lead_id: int,
    obj: Any,
    now: datetime | None = None,
    actor: str = "ai",
    categories: dict[str, str] | None = None,
) -> dict[str, Any]:
    """調査結果（スコア・SNS・年商など）を既存のリードに書き足す。会社名と URL は変えない。"""
    if not isinstance(obj, dict):
        raise ValidationError("invalid_json", "更新内容は JSON オブジェクトで渡してください")
    current = get_lead(conn, lead_id)
    errors: list[str] = []
    unknown = set(obj) - _UPDATE_FIELDS - {"id"}
    if unknown:
        errors.append(f"変更できない項目です: {sorted(unknown)}（会社名と URL は変えられません）")
    values = _parse_common({k: v for k, v in obj.items() if k != "id"}, errors, categories)
    if "email" in values or "email_source_url" in values:
        pair: dict[str, Any] = {
            key: values[key] if key in values else current[key]
            for key in ("email", "email_source_url", "instagram_url", "other_sns")
        }
        _check_email_source(pair, str(current["url"]), errors)
        if not errors:
            values["email"] = pair["email"]
            values["email_source_url"] = pair["email_source_url"]
            if pair["email"] and (
                pair["email"] != current["email"]
                or pair["email_source_url"] != current["email_source_url"]
            ):
                from salesai import pagecheck

                result = pagecheck.check(str(pair["email_source_url"]), str(pair["email"]))
                if result.refusal:
                    values["no_solicit_text"] = result.refusal
                elif not result.ok:
                    errors.append(result.reason)
    if errors:
        raise ValidationError(
            "invalid_lead", "リードの更新内容が不正です", hint=" / ".join(errors), details=errors
        )
    updates: dict[str, Any] = {}
    for key, v in values.items():
        if key in ("captcha", "no_solicit_text"):
            continue
        if key == "evidence_urls":
            merged = list(dict.fromkeys([*filter(None, current["evidence_urls"].split("\n")), *v]))
            updates[key] = "\n".join(merged)
        elif key == "verified":
            updates[key] = int(v)
        elif key in ("business", "other_sns") and v is None:
            updates[key] = ""
        else:
            updates[key] = v
    # 営業お断りの表記が後から見つかったら対象外にする（ok には戻さない）
    found = detect_no_solicit(
        str(values.get("no_solicit_text") or ""), str(values.get("memo") or "")
    )
    if values.get("no_solicit_text") or found:
        updates["eligibility"] = "no_solicit"
        updates["eligibility_evidence"] = found or str(values["no_solicit_text"])
    elif current["eligibility"] == "no_contact" and (values.get("email") or values.get("form_url")):
        updates["eligibility"] = "ok"
        updates["eligibility_evidence"] = ""
    if not updates:
        return current
    updates["updated_at"] = iso(now or system_clock())
    cols = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(f"UPDATE leads SET {cols} WHERE id = ?", (*updates.values(), lead_id))  # noqa: S608
    audit(conn, actor, "lead.update", str(lead_id), ",".join(sorted(updates)), now=now)
    return get_lead(conn, lead_id)


def set_client_eval(
    conn: sqlite3.Connection,
    lead_id: int,
    evaluation: str | None,
    note: str = "",
    actor: str = "user",
) -> dict[str, Any]:
    """クライアント評価（営業したい／条件次第／対象外）を記録する（仕様書 4-7）。

    評価は検索条件の改善に使う。「対象外」でも送信可否（適格判定）は変えない。
    送信対象から外すときは、人がリスト画面で「除外」する。
    """
    get_lead(conn, lead_id)
    value = None
    if evaluation not in (None, ""):
        value = evaluation if evaluation in CLIENT_EVALS else _EVAL_ALIASES.get(str(evaluation))
        if value is None:
            raise ValidationError(
                "invalid_evaluation",
                f"評価は {list(CLIENT_EVALS)}（{'／'.join(CLIENT_EVALS.values())}）のどれかです",
            )
    conn.execute(
        "UPDATE leads SET client_eval = ?, client_eval_note = ?, updated_at = ? WHERE id = ?",
        (value, note.strip(), iso(system_clock()), lead_id),
    )
    audit(conn, actor, "lead.client_eval", str(lead_id), value or "")
    return get_lead(conn, lead_id)


def set_deal(
    conn: sqlite3.Connection,
    lead_id: int,
    status: str,
    next_action: str | None = None,
    note: str | None = None,
    actor: str = "user",
) -> dict[str, Any]:
    """返信・商談の状況を記録する（仕様書 9章⑤）。"""
    current = get_lead(conn, lead_id)
    if status not in DEAL_STATUSES:
        raise ValidationError("invalid_deal_status", f"状況は {list(DEAL_STATUSES)} のどれかです")
    conn.execute(
        "UPDATE leads SET deal_status = ?, next_action = ?, deal_note = ?, updated_at = ?"
        " WHERE id = ?",
        (
            status,
            current["next_action"] if next_action is None else next_action.strip(),
            current["deal_note"] if note is None else note.strip(),
            iso(system_clock()),
            lead_id,
        ),
    )
    audit(conn, actor, "lead.deal", str(lead_id), status)
    return get_lead(conn, lead_id)


def get_lead(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if r is None:
        raise NotFoundError("lead_not_found", f"リード id={lead_id} はありません")
    return dict(r)


def added_since(conn: sqlite3.Connection, since: datetime) -> dict[str, int]:
    """since 以降に新しく登録したリードの数を、適格判定ごとに返す（重複でまとめた分は数えない）。"""
    rows = conn.execute(
        "SELECT eligibility, COUNT(*) FROM leads WHERE created_at >= ? GROUP BY eligibility",
        (iso(since),),
    ).fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


#: これより低いスコアのリードは、送る候補にしない（scoring.md の「39 点以下を低優先」）
MIN_SEND_SCORE = 40


def sendable_stock(conn: sqlite3.Connection) -> dict[str, int]:
    """まだ送っていない送信対象のリードの数（メールで送れるもの・フォームだけのもの）。

    送信済み・送信中・却下・送信失敗の下書きがあるリードは数えない。
    下書きを作る候補と同じ条件にそろえるため、クライアント評価が「営業対象外」のものと、
    スコアが MIN_SEND_SCORE より低いもの（低優先）も数えない。まだ採点していないものは数える。
    """
    rows = conn.execute(
        "SELECT COALESCE(l.email, '') != '' AS has_email, COUNT(*) FROM leads l"
        " WHERE l.eligibility = 'ok'"
        " AND COALESCE(l.client_eval, '') != 'no'"
        " AND (l.fit_score IS NULL OR l.fit_score >= ?)"
        " AND NOT EXISTS ("
        "   SELECT 1 FROM drafts d WHERE d.lead_id = l.id"
        "   AND d.status IN ('sent', 'sending', 'rejected', 'failed'))"
        " GROUP BY has_email",
        (MIN_SEND_SCORE,),
    ).fetchall()
    out = {"email": 0, "form": 0}
    for has_email, n in rows:
        out["email" if has_email else "form"] = int(n)
    return out


def pending_drafts(conn: sqlite3.Connection) -> dict[str, int]:
    """まだ送っていない下書き（承認待ち・承認済み・再作成依頼中）の数を、メールとフォームで返す。"""
    rows = conn.execute(
        "SELECT channel, COUNT(*) FROM drafts"
        " WHERE status IN ('draft', 'approved', 'redo_requested') GROUP BY channel"
    ).fetchall()
    out = {"email": 0, "form": 0}
    for channel, n in rows:
        if channel in out:
            out[channel] = int(n)
    return out


def check_region(region: str | None, allowed: tuple[str, ...]) -> str | None:
    """対象の都道府県が決まっているとき、所在地がその中かを確かめる。問題があれば理由を返す。"""
    if not allowed:
        return None
    value = (region or "").strip()
    if not value or value in UNKNOWN_WORDS:
        return (
            "region（所在地の都道府県）を入れてください。会社概要などで確かめたものだけです。"
            f"確かめられなければ登録しません（対象: {'・'.join(allowed)}）"
        )
    if not any(value.startswith(pref) for pref in allowed):
        return f"所在地（{value}）が対象の地域ではありません（対象: {'・'.join(allowed)}）"
    return None


def list_leads(
    conn: sqlite3.Connection,
    *,
    eligibility: str | None = None,
    industry: str | None = None,
    region: str | None = None,
    without_draft: bool = False,
    query: str | None = None,
    category: str | None = None,
    source: str | None = None,
    client_eval: str | None = None,
    min_score: int | None = None,
    unscored: bool = False,
    sort: str = "id",
    limit: int = 100,
    offset: int = 0,
    categories: dict[str, str] | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []
    if since:
        # この時刻より後に登録したもの（AI の作業で増えた分を見るため）
        where.append("l.created_at >= ?")
        params.append(since)
    if category:
        cats = categories or CATEGORIES
        cat = resolve_category(category, cats)
        if cat is None:
            raise ValidationError("invalid_category", f"category は {list(cats)} のどれかです")
        where.append("l.category = ?")
        params.append(cat)
    if source:
        where.append("l.source = ?")
        params.append(source)
    if client_eval == "none":
        where.append("l.client_eval IS NULL")
    elif client_eval:
        if client_eval not in CLIENT_EVALS:
            raise ValidationError("invalid_evaluation", f"評価は {list(CLIENT_EVALS)} のどれかです")
        where.append("l.client_eval = ?")
        params.append(client_eval)
    if min_score is not None:
        where.append("l.fit_score >= ?")
        params.append(min_score)
    if unscored:
        where.append("l.fit_score IS NULL")
    if eligibility:
        if eligibility not in ELIGIBILITY:
            raise ValidationError(
                "invalid_eligibility", f"eligibility は {ELIGIBILITY} のどれかです"
            )
        where.append("l.eligibility = ?")
        params.append(eligibility)
    if industry:
        where.append("l.industry LIKE ?")
        params.append(f"%{industry}%")
    if region:
        where.append("l.region LIKE ?")
        params.append(f"%{region}%")
    if query:
        where.append("(l.company LIKE ? OR l.domain LIKE ?)")
        params += [f"%{query}%", f"%{query}%"]
    if without_draft:
        where.append(
            "NOT EXISTS (SELECT 1 FROM drafts d WHERE d.lead_id = l.id AND d.status != 'rejected')"
        )
    sql = "SELECT l.* FROM leads l"
    if where:
        sql += " WHERE " + " AND ".join(where)
    order = {
        "id": "l.id",
        "new": "l.id DESC",
        "score": "l.fit_score IS NULL, l.fit_score DESC, l.id",
        "similarity": "l.similarity_score IS NULL, l.similarity_score DESC, l.id",
    }.get(sort)
    if order is None:
        raise ValidationError("invalid_sort", "sort は id / new / score / similarity のどれかです")
    sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
    params += [limit, offset]
    return [dict(r) for r in conn.execute(sql, params)]


def recheck_no_solicit(
    conn: sqlite3.Connection, lead_id: int, now: datetime | None = None, actor: str = "ai"
) -> dict[str, Any]:
    """「営業お断り」と判定したリードを、いまの検出ルールで判定し直す。

    メモの「営業お断りの表記はなかった」のような否定の文を、拒否の表示と誤って拾ったものを戻すためのもの。
    根拠の文言とメモから拒否の表示が見つからず、メールアドレスがあれば掲載ページも読み直して
    拒否の表示がないときだけ、送信対象に戻す。少しでも見つかれば、そのまま（対象外）にする。
    判定はスクリプトが行い、AI は変えられない。
    戻したかどうかを ``rechecked``（"restored" / "kept" / "skipped"）と ``reason`` で返す。
    """
    row = get_lead(conn, lead_id)
    if row["eligibility"] != "no_solicit":
        return {**row, "rechecked": "skipped", "reason": "営業お断りの判定ではありません"}
    found = detect_no_solicit(str(row["eligibility_evidence"] or ""), str(row["memo"] or ""))
    if found:
        return {**row, "rechecked": "kept", "reason": f"拒否の表示があります: {found}"}
    if row["email"] and row["email_source_url"]:
        from salesai import pagecheck

        result = pagecheck.check(str(row["email_source_url"]), str(row["email"]))
        if result.refusal:
            return {
                **row,
                "rechecked": "kept",
                "reason": f"掲載ページに拒否の表示があります: {result.refusal}",
            }
        if not result.ok:
            return {
                **row,
                "rechecked": "kept",
                "reason": f"掲載ページを確認できません: {result.reason}",
            }
    if not row["email"] and not row["form_url"]:
        eligibility, evidence = (
            "no_contact",
            "公開メールアドレスと問い合わせフォームが見つかりません",
        )
    else:
        eligibility, evidence = "ok", ""
    conn.execute(
        "UPDATE leads SET eligibility = ?, eligibility_evidence = ?, updated_at = ? WHERE id = ?",
        (eligibility, evidence, iso(now or system_clock()), lead_id),
    )
    audit(conn, actor, "lead.recheck", str(lead_id), eligibility, now=now)
    return {
        **get_lead(conn, lead_id),
        "rechecked": "restored",
        "reason": "拒否の表示は見つかりませんでした",
    }


def exclude_lead(
    conn: sqlite3.Connection, lead_id: int, reason: str, actor: str = "user"
) -> dict[str, Any]:
    """人が手動で送信対象外にする（リスト画面）。"""
    get_lead(conn, lead_id)
    conn.execute(
        "UPDATE leads SET eligibility = 'excluded', eligibility_evidence = ?, updated_at = ?"
        " WHERE id = ?",
        (reason or "手動で除外", iso(system_clock()), lead_id),
    )
    audit(conn, actor, "lead.exclude", str(lead_id), reason)
    return get_lead(conn, lead_id)


# ---- 文面の根拠（調査メモ） ------------------------------------------------------------------

_MEMO_URL_RE = re.compile(r"https?://\S+")
_MEMO_MIN = 10


def priority_list(value: Any) -> list[dict[str, Any]]:
    """保存した記録を、画面に出す形に戻す（読めなければ空）。"""
    try:
        data = json.loads(str(value or "[]"))
    except ValueError:
        return []
    return [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []


def cap_unproven(
    conn: sqlite3.Connection, lead_id: int, obj: dict[str, Any], conditions: tuple[str, ...]
) -> dict[str, Any]:
    """点数を書き足すときも、優先条件に当てはまる証拠がなければ優先の点にしない。"""
    score = obj.get("fit_score")
    if not conditions or not isinstance(score, int) or score <= UNPROVEN_SCORE_MAX:
        return obj
    raw = obj.get("priority_checks")
    if raw is None:
        raw = json.loads(get_lead(conn, lead_id)["priority_checks"] or "[]")
    if isinstance(raw, list) and any(
        isinstance(c, dict) and c.get("met") is True and c.get("condition") in conditions
        for c in raw
    ):
        return obj
    return {**obj, "fit_score": UNPROVEN_SCORE_MAX}


def has_grounds(lead: dict[str, Any]) -> bool:
    """調査メモに、事実の文とそのページの URL があるか。"""
    memo = str(lead.get("memo") or "")
    fact = re.sub(r"[\s（）()「」、。,.]+", "", _MEMO_URL_RE.sub("", memo))
    return bool(_MEMO_URL_RE.search(memo)) and len(fact) >= _MEMO_MIN


def uses_grounds(body: str, lead: dict[str, Any]) -> bool:
    """本文が、調査メモの事実に触れているか（会社名・業種・事業内容にもある言葉は数えない）。"""
    memo = _MEMO_URL_RE.sub(" ", str(lead.get("memo") or ""))
    common = " ".join(
        str(lead.get(k) or "") for k in ("company", "industry", "region", "business", "owner_name")
    )
    return bool((grams(memo) - generic_grams(common)) & grams(body))


_CORP_RE = re.compile(r"株式会社|有限会社|合同会社|合資会社|合名会社|一般社団法人|[（(][株有][)）]")


def _company_key(name: str) -> str:
    return re.sub(r"\s+", "", _CORP_RE.sub("", unicodedata.normalize("NFKC", name))).lower()


def same_company_contacted(conn: sqlite3.Connection, lead: dict[str, Any]) -> int | None:
    """名前と都道府県が同じで、すでに文面がある別のリードの id。

    サイトを2つ持つ会社に、2通作らないため。
    """
    key = _company_key(str(lead["company"]))
    pref = re.match(r".{2,3}?[都道府県]", str(lead["region"] or ""))
    if not key or pref is None:
        return None
    rows = conn.execute(
        "SELECT DISTINCT l.id, l.company FROM leads l JOIN drafts d ON d.lead_id = l.id"
        " WHERE l.id != ? AND d.status != 'rejected' AND l.region LIKE ? ORDER BY l.id",
        (lead["id"], pref.group(0) + "%"),
    )
    return next((int(r["id"]) for r in rows if _company_key(r["company"]) == key), None)
