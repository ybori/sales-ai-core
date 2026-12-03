"""リスト収集を効率よくするコマンド（lead seen・reject・precheck・candidates・searches）。"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from salesai.errors import ValidationError
from salesai.paths import Paths

STATE_LABELS = {
    "lead": "登録済み",
    "rejected": "外した",
    "candidate": "候補にある",
    "new": "新しい",
}


def cmd_lead_seen(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """調べる前に、登録済み・外した・候補にあるかを確かめる。"""
    from salesai import collect
    from salesai.cli import _open

    values = [v for raw in args.domains for v in raw.split(",") if v.strip()]
    if not values:
        raise ValidationError("domains_required", "--domains に URL かドメインを入れてください")
    conn = _open(paths)
    result = collect.seen(conn, values)
    new = [d for d, v in result.items() if v["state"] == "new"]
    lines = [f"{d}\t{STATE_LABELS[v['state']]}\t{v['detail']}".rstrip() for d, v in result.items()]
    lines.append(f"新しい: {len(new)} 件（これだけを調べてください）")
    return {"domains": result, "new": new}, "\n".join(lines)


def cmd_lead_reject(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """調べて外した会社を記録する（ドメインと理由だけ。次から調べ直さない）。"""
    from salesai import collect
    from salesai.cli import _open, _read_json

    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    conn = _open(paths)
    out = []
    for obj in items:
        if not isinstance(obj, dict):
            raise ValidationError("invalid_reject", "{url, reason} の形で入れてください")
        out.append(
            collect.reject(
                conn,
                str(obj.get("url") or obj.get("domain") or ""),
                str(obj.get("reason") or ""),
                company=str(obj.get("company") or ""),
                source_list=str(obj.get("source_list") or ""),
            )
        )
    return {"rejected": out}, "\n".join(f"{r['domain']}\t{r['reason']}" for r in out)


def cmd_lead_precheck(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """サイトの定型ページを読み、メール・お断り表記・所在地・フォーム・SNS を機械で拾う。"""
    from salesai import pagecheck

    url = args.url.strip()
    if not url.startswith(("http://", "https://")):
        raise ValidationError("invalid_url", "URL は http(s):// で始めてください")
    r: dict[str, Any] = pagecheck.precheck(url)
    if r["pages"]:
        # 下調べを済ませた相手として記録する（下調べしていない相手は登録できない）
        from salesai import leads
        from salesai.cli import _open

        leads.record_precheck(_open(paths), url)
    lines = [f"読んだページ: {len(r['pages'])} 件"]
    if r["refusals"]:
        lines.append("営業お断りの表記: あり（このサイトは外してください）")
    lines.append("メール: " + (", ".join(e["email"] for e in r["emails"]) or "見つからない"))
    lines.append("所在地の都道府県: " + (", ".join(r["prefectures"]) or "見つからない"))
    forms = r["forms"]
    lines.append(
        "フォーム: "
        + (
            ", ".join(f["url"] + ("（CAPTCHA あり）" if f["captcha"] else "") for f in forms)
            or "見つからない"
        )
    )
    sns = r["sns"]
    lines.append(
        "サイトからの SNS: " + (", ".join(f"{k} {v[0]}" for k, v in sns.items()) or "見つからない")
    )
    for e in r["errors"]:
        lines.append(f"読めなかった: {e}")
    return r, "\n".join(lines)


def cmd_candidates_add(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import collect
    from salesai.cli import _open, _read_json

    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    if not all(isinstance(o, dict) for o in items):
        raise ValidationError(
            "invalid_candidate", "{url, company, source_list} の形で入れてください"
        )
    conn = _open(paths)
    r = collect.add_candidates(conn, items)
    return (
        r,
        f"候補に置いた: {r['added']} 件"
        f" / 飛ばした（登録済み・外した・置いてある）: {r['skipped']} 件",
    )


def cmd_candidates_list(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import collect
    from salesai.cli import _open, _table

    conn = _open(paths)
    rows = collect.list_candidates(conn, limit=args.limit)
    return {"candidates": rows}, _table(rows, ["domain", "company", "url", "source_list"])


def cmd_searches_add(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import collect
    from salesai.cli import _open

    conn = _open(paths)
    collect.log_search(conn, args.query, args.kind, args.found)
    return {"logged": True}, "探し方を記録しました"


def cmd_searches_list(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import collect
    from salesai.cli import _open, _table

    conn = _open(paths)
    rows = collect.searches(conn, limit=args.limit)
    cols = ["query", "source_kind", "times", "found", "leads", "sendable", "want", "last_at"]
    return {"searches": rows}, _table(rows, cols)


def register_lead(
    lead: Any,
    add: Callable[..., argparse.ArgumentParser],
    json_input: Callable[[argparse.ArgumentParser], None],
) -> None:
    """lead の下に、収集を効率よくするコマンドを足す。"""
    p = add("seen", cmd_lead_seen, "調べる前に、登録済み・外した・候補にあるかを確かめる", lead)
    p.add_argument(
        "--domains", nargs="+", required=True, help="URL かドメイン（空白かカンマ区切り）"
    )
    p = add("reject", cmd_lead_reject, "調べて外した会社を記録する（次から調べ直さない）", lead)
    json_input(p)
    p = add(
        "precheck",
        cmd_lead_precheck,
        "サイトの定型ページを読み、メール・お断り表記・所在地・フォーム・SNS を拾う",
        lead,
    )
    p.add_argument("url")
    cand = lead.add_parser("candidates", help="候補の置き場").add_subparsers(
        dest="action", required=True
    )
    p = add("add", cmd_candidates_add, "一覧ページなどから取った候補を置く", cand)
    json_input(p)
    p = add("list", cmd_candidates_list, "まだ確かめていない候補（古い順）", cand)
    p.add_argument("--limit", type=int, default=20)
    srch = lead.add_parser("searches", help="試した探し方の記録").add_subparsers(
        dest="action", required=True
    )
    p = add("add", cmd_searches_add, "試した検索語・一覧ページと、新しい候補の数を残す", srch)
    p.add_argument("--query", required=True, help="検索語か一覧ページの URL")
    p.add_argument("--kind", choices=("search", "list", "instagram"), default="search")
    p.add_argument("--found", type=int, default=0, help="新しく見つかった候補の数")
    p = add("list", cmd_searches_list, "試した探し方と、そこから送信対象が何件できたか", srch)
    p.add_argument("--limit", type=int, default=50)


def cmd_houjin_fetch(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """国税庁の法人番号データ（都道府県ごとの全件）を取得して取り込む。"""
    import sys

    from salesai import houjin

    def say(msg: str) -> None:
        if not args.json:
            print(msg, file=sys.stderr)

    out = houjin.fetch(paths.data / "houjin.db", args.pref, progress=say)
    lines = [f"{r['pref']}: {r['rows']} 件を取り込みました" for r in out]
    lines.append("出典: 国税庁法人番号公表サイト")
    return {"loaded": out}, "\n".join(lines)


def cmd_houjin_find(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """会社名で法人番号データを引く（実在・登記上の所在地・閉鎖の確認）。"""
    from salesai import houjin

    rows = houjin.find(paths.data / "houjin.db", args.name, pref=args.pref, limit=args.limit)
    lines = [
        f"{r['number']}\t{r['name']}\t{r['address']}"
        + ("\t閉鎖 " + r["close_date"] if r["closed"] else "")
        for r in rows
    ]
    return {"houjin": rows}, "\n".join(lines) or "（見つかりません）"


def cmd_houjin_status(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import houjin

    rows = houjin.status(paths.data / "houjin.db")
    lines = [f"{r['pref']}\t{r['rows']} 件\t{r['fetched_at']}" for r in rows]
    return {"loaded": rows}, "\n".join(lines) or "まだ取り込んでいません"


def register_houjin(sub: Any, add: Callable[..., argparse.ArgumentParser]) -> None:
    hj = sub.add_parser("houjin", help="国税庁の法人番号データ").add_subparsers(
        dest="sub", required=True
    )
    p = add("fetch", cmd_houjin_fetch, "都道府県ごとの全件データを取得して取り込む", hj)
    p.add_argument("--pref", nargs="+", required=True, help="都道府県（例: 東京都 神奈川県）")
    p = add("find", cmd_houjin_find, "会社名で引く（実在・登記上の所在地・閉鎖）", hj)
    p.add_argument("--name", required=True)
    p.add_argument("--pref", help="都道府県で絞る")
    p.add_argument("--limit", type=int, default=10)
    add("status", cmd_houjin_status, "取り込み済みの都道府県", hj)
