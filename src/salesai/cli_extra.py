"""後から足したコマンドの登録（返信・レポート・画面・ログ書き出し）。"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from salesai.errors import ValidationError
from salesai.paths import Paths


def _date(value: str | None, tz: str) -> datetime | None:
    """YYYY-MM-DD を、設定のタイムゾーンでのその日の 0 時として読む。"""
    if not value:
        return None
    try:
        d = date.fromisoformat(value)
    except ValueError as e:
        raise ValidationError(
            "invalid_date", f"日付は YYYY-MM-DD で指定してください: {value}"
        ) from e
    return datetime(d.year, d.month, d.day, tzinfo=ZoneInfo(tz))


def cmd_replies_sync(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import replies
    from salesai.cli import _open

    conn = _open(paths)
    result = replies.sync(conn)
    data = result.to_dict()
    c = result.counts
    lines = [
        f"取り込み {result.fetched} 通: 返信 {c.get('reply', 0)}"
        f" / 配信停止 {c.get('unsubscribe', 0)}"
        f" / 不達 {c.get('bounce', 0)} / 自動応答 {c.get('auto', 0)}"
    ]
    if result.unsubscribed:
        lines.append(f"配信停止の {len(result.unsubscribed)} 件を停止リストに登録しました")
    for e in result.errors:
        lines.append(f"エラー: {e}")
    return data, "\n".join(lines)


def cmd_report(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import report, settings, strategy
    from salesai.cli import _open

    conn = _open(paths)
    if args.by == "source":
        # 探し方（一覧ページ・検索語）ごとの成果。リスト収集の改善に使う
        from salesai import collect

        rows = collect.by_source(conn)
        lines = [
            f"{r['source_list']}\t{r['source_kind']}\t登録 {r['leads']}"
            f"\t送信対象 {r['sendable'] or 0}\t営業したい {r['want'] or 0}/{r['evaluated'] or 0}"
            for r in rows
        ]
        return {"by": "source", "sources": rows}, "\n".join(lines) or "（該当なし）"
    tz = settings.get(conn, "timezone")
    by = tuple(args.by.split(",")) if args.by else report.DIMENSIONS
    bad = [b for b in by if b not in report.DIMENSIONS]
    if bad:
        raise ValidationError(
            "invalid_dimension", f"--by に使えるのは {report.DIMENSIONS} です: {bad}"
        )
    data = report.build(
        conn,
        by=by,
        since=_date(args.since, tz),
        until=_date(args.until, tz),
        account=args.account,
        include_dry_run=args.include_dry_run,
        labels=strategy.categories(paths.strategy),
    )
    return data, report.summary_text(data)


def cmd_ui(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai.web import server

    server.serve(paths, port=args.port, open_browser=not args.no_browser)
    return {"stopped": True}, "管理画面を終了しました"


def cmd_export_logs(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import export
    from salesai.cli import _doctor_checks, _open

    conn = _open(paths)
    path = export.write(conn, paths.exports, _doctor_checks(paths, network=False))
    return {"path": str(path)}, (
        f"診断ファイルを書き出しました: {path}\n宛先・本文・パスワードは含まれていません。"
    )


def cmd_backup(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import db

    path = db.backup(paths.db, paths.backups)
    return {"path": str(path)}, f"DB の控えを取りました: {path}"


def cmd_deal_set(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import leads
    from salesai.cli import _open, _read_json

    obj = _read_json(args)
    if not isinstance(obj, dict) or obj.get("lead_id") in (None, ""):
        raise ValidationError("lead_id_required", "lead_id と status を入れてください")
    conn = _open(paths)
    lead = leads.set_deal(
        conn,
        int(obj["lead_id"]),
        str(obj.get("status") or ""),
        obj.get("next_action"),
        obj.get("note"),
        actor="ai",
    )
    return lead, f"{lead['company']}: {leads.DEAL_STATUSES[lead['deal_status']]}"


def cmd_sheet_export(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import sheets
    from salesai.cli import _open

    conn = _open(paths)
    tabs = sheets.build(conn, paths.strategy)
    if args.tab:
        if args.tab not in tabs:
            raise ValidationError("unknown_tab", f"タブは {list(tabs)} のどれかです")
        tabs = {args.tab: tabs[args.tab]}
    files = sheets.write_csv(tabs, paths.exports / "sheets")
    data: dict[str, Any] = {"tabs": tabs, "csv": [str(p) for p in files]}
    lines = [f"{name}: {len(t['rows'])} 行" for name, t in tabs.items()]
    lines.append(f"CSV: {paths.exports / 'sheets'}")
    if args.xlsx:
        xlsx = paths.exports / "sheets" / "営業AI_シート.xlsx"
        xlsx.write_bytes(sheets.to_xlsx(tabs))
        data["xlsx"] = str(xlsx)
        lines.append(f"Excel（全タブ）: {xlsx}")
    return data, "\n".join(lines)


def cmd_form_map_put(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import formmap
    from salesai.cli import _open, _read_json

    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    conn = _open(paths)
    saved = [formmap.put(conn, obj) for obj in items]
    return {"form_maps": saved}, "\n".join(
        f"リード {m['lead_id']}: 対応表を保存しました（入力欄 {len(m['fields'])} 個"
        + ("、CAPTCHA あり：送信対象外" if m["captcha"] else "")
        + "）"
        for m in saved
    )


def cmd_demo_seed(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import db, demo
    from salesai.errors import StateError

    if not paths.is_demo:
        raise StateError(
            "not_demo_db",
            "デモのデータは、本番とは別の DB にだけ入れられます",
            hint="uv run salesai --db data/demo.db demo seed のように、--db に demo で始まる"
            "ファイルを指定してください",
        )
    conn = db.open_db(paths.db)
    counts = demo.seed(conn, paths, force=args.force)
    return {"db": str(paths.db), **counts}, (
        f"デモ用のデータを {paths.db} に入れました（リード {counts['leads']} 件、"
        f"下書き {counts['drafts']} 件、送信記録 {counts['sends']} 件、"
        f"返信 {counts['replies']} 件）。\n"
        "すべて架空の事業者で、試験モードがオンです（実際には送られません）。\n"
        "管理画面: uv run salesai --db data/demo.db ui"
    )


def cmd_menu(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    import sys

    from salesai import launcher

    code = launcher.run(paths.home, choice=args.choice)
    if code:
        sys.exit(code)
    return {"exit": code}, ""


def cmd_routine_start(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import autosend, routine, settings
    from salesai.cli import _open

    conn = _open(paths)
    out = {
        **routine.start(conn, args.kind),
        "auto_send": autosend.enabled(conn),
        "auto_update": settings.get(conn, "auto_update") == "1",
    }
    return out, out["message"] + ("（自動送信モード：オン）" if out["auto_send"] else "")


def cmd_routine_finish(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import routine
    from salesai.cli import _open

    out = routine.finish(_open(paths), args.run_id, args.status, args.summary or "")
    return (
        out,
        f"定期実行の記録 id={args.run_id} を「{routine.STATUS_LABELS[args.status]}」にしました",
    )


def cmd_routine_register(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import routine
    from salesai.cli import _open

    out = routine.register(_open(paths), args.schedule)
    return out, f"定期実行の登録を記録しました: {out['schedule']}"


def cmd_routine_status(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    from salesai import routine
    from salesai.cli import _open

    st = routine.status(_open(paths))
    lines = [
        f"定期実行: {'オン' if st['enabled'] else 'オフ'}",
        f"登録: {st['schedule'] or '未登録'}",
    ]
    if st["overdue"]:
        lines.append("注意: 毎日の定期実行が2日以上完了していません")
    for r in st["runs"]:
        lines.append(f"- {r['started_at']} {r['kind_label']} {r['status_label']} {r['summary']}")
    return st, "\n".join(lines)


def register(
    sub: Any,
    add: Callable[..., argparse.ArgumentParser],
    json_input: Callable[[argparse.ArgumentParser], None],
) -> None:
    rt = sub.add_parser("routine", help="定期実行").add_subparsers(dest="sub", required=True)
    p = add("start", cmd_routine_start, "定期実行の始まり（オン・オフを確かめて記録を作る）", rt)
    p.add_argument(
        "--kind", choices=("daily", "night", "morning", "weekly", "monthly"), default="daily"
    )
    p = add("finish", cmd_routine_finish, "定期実行の終わり（状態と要約を記録する）", rt)
    p.add_argument("--run-id", type=int, required=True)
    p.add_argument("--status", choices=("done", "stopped"), default="done")
    p.add_argument("--summary", help="件数や止まった理由（宛先・本文は書かない）")
    p = add("register", cmd_routine_register, "AI ツールの定期実行機能に登録した内容を記録する", rt)
    p.add_argument("--schedule", required=True, help="例: 毎日 9:00 に毎日の営業作業")
    add("status", cmd_routine_status, "定期実行のオン・オフ、登録した内容、最近の記録", rt)

    prof = sub.add_parser("profile", help="営業の設定の書き出し・読み込み").add_subparsers(
        dest="sub", required=True
    )
    p = add("export", cmd_profile_export, "営業の設定を1つのファイルに書き出す", prof)
    p.add_argument("--out", help="書き出す先のフォルダ（既定: data/exports）")
    p = add("import", cmd_profile_import, "書き出したファイルを読み込んで新しい版にする", prof)
    p.add_argument("file", help="読み込むファイル（.json）")

    p = add(
        "uninstall",
        cmd_uninstall,
        "キーチェーンのパスワードを消す（アプリのアンインストールで使う）",
    )
    p.add_argument("--yes", action="store_true", help="確認済みとして実行する")

    rep = sub.add_parser("replies", help="返信").add_subparsers(dest="sub", required=True)
    add("sync", cmd_replies_sync, "返信を取り込み、分類して停止リストを更新", rep)

    p = add("report", cmd_report, "集計を返す")
    p.add_argument(
        "--by",
        help="切り口をカンマ区切りで（industry,version,account,day,week,month）。"
        " source だけを指定すると、探し方ごとの成果",
    )
    p.add_argument("--since", help="開始日 YYYY-MM-DD（この日を含む）")
    p.add_argument("--until", help="終了日 YYYY-MM-DD（この日を含まない）")
    p.add_argument("--account", help="送信アドレスで絞る")
    p.add_argument("--include-dry-run", action="store_true", help="試験モードの記録も含める")

    p = add("ui", cmd_ui, "管理画面を起動してブラウザで開く")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")

    add("export-logs", cmd_export_logs, "伏せ字済みの診断ファイルを書き出す")
    add("backup", cmd_backup, "DB の控えを data/backups/ に取る（更新の前に使う）")

    deal = sub.add_parser("deal", help="返信・商談").add_subparsers(dest="sub", required=True)
    p = add("set", cmd_deal_set, "商談の状況を記録する", deal)
    json_input(p)

    form = sub.add_parser("form", help="問い合わせフォーム").add_subparsers(
        dest="sub", required=True
    )
    p = add("map-put", cmd_form_map_put, "フォームの項目対応表を検証して保存する", form)
    json_input(p)

    p = add("menu", cmd_menu, "番号で選ぶメニュー（はじめる から呼ばれる）")
    p.add_argument("--choice", help="番号を最初から指定する（1回だけ行って終わる）")

    demo = sub.add_parser("demo", help="デモ用のデータ").add_subparsers(dest="sub", required=True)
    p = add("seed", cmd_demo_seed, "架空の事業者でデモ用のデータを作る（data/demo.db）", demo)
    p.add_argument("--force", action="store_true", help="データがあっても追加する")

    sheet = sub.add_parser("sheet", help="Google スプレッドシート").add_subparsers(
        dest="sub", required=True
    )
    p = add("export", cmd_sheet_export, "シートの7つのタブに貼る表を書き出す", sheet)
    p.add_argument("--tab", help="1つのタブだけ書き出す")
    p.add_argument(
        "--xlsx",
        action="store_true",
        help="全タブを1つの .xlsx にも書き出す（シートへの置換インポート用）",
    )


def cmd_profile_export(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """営業の設定（営業ロジック）を1つのファイルに書き出す。パスワードや送信の記録は含めない。"""
    from salesai import profile_io, strategy
    from salesai.cli import _open

    conn = _open(paths)
    strategy.ensure_baseline(conn, paths.profile)
    version = strategy.current_version(conn)
    out = Path(args.out) if args.out else paths.exports
    path = profile_io.write_export(paths.strategy, out, version)
    return {
        "path": str(path),
        "version": version,
    }, f"営業の設定（v{version}）を書き出しました: {path}"


def cmd_profile_import(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """書き出したファイルを読み込み、営業ロジックの新しい版として確定する。"""
    from salesai import profile_io
    from salesai.cli import _open

    conn = _open(paths)
    data = Path(args.file).read_bytes()
    version = profile_io.import_files(conn, paths.profile, paths.strategy, data)
    if version is None:
        return {"version": None}, "今の営業の設定と同じ内容でした（版は増やしていません）"
    return {"version": version}, f"営業の設定を読み込み、v{version} として確定しました"


def cmd_uninstall(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """キーチェーンに保存した送信アドレスのパスワードを消す（アプリのアンインストールで使う）。

    作業フォルダそのものは、アプリが管理画面を止めてから消す（動いている間は消せないため）。
    """
    from salesai import accounts, credentials, db
    from salesai.errors import StateError

    if not args.yes:
        raise StateError(
            "confirm_required",
            "アンインストールには確認が要ります",
            hint="アプリのメニューの「アンインストール」から行ってください",
        )
    addresses: list[str] = []
    if paths.db.exists():
        conn = db.open_db(paths.db)
        try:
            addresses = [a.address for a in accounts.list_accounts(conn)]
        finally:
            conn.close()
    for address in [*addresses, credentials.DOCTOR_PROBE]:
        credentials.delete_password(address)
    left = sum(1 for a in addresses if credentials.get_password(a) is not None)
    out = {"removed": len(addresses) - left, "left": left, "workspace": str(paths.home)}
    if left:
        return (
            out,
            f"キーチェーンのパスワードを {left} 件消せませんでした。"
            "OS のキーチェーンで「salesai」を探して消してください",
        )
    return out, f"キーチェーンのパスワードを {len(addresses)} 件消しました"
