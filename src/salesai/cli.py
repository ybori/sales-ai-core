"""salesai コマンド：全操作の入口（開発ドキュメント 3.4）。

規約（docs/cli.md）:
  - すべてのサブコマンドは --json で次の形の JSON を1つだけ標準出力に書く。
      成功: {"ok": true, "command": "...", "data": {...}}
      失敗: {"ok": false, "command": "...", "error": {"code", "message", "hint"?, "details"?}}
  - 終了コード: 0 成功 / 1 一般の失敗 / 2 入力が不正 / 3 対象がない / 4 状態やルールで不可
  - AI はDBを直接触らず、必ずこのコマンドを通す。
"""

from __future__ import annotations

import argparse
import getpass
import json
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from salesai import __version__, db, drafts, leads, mailguide, sender, settings, strategy
from salesai import accounts as accounts_mod
from salesai.clock import system_clock
from salesai.errors import SalesAIError, StateError, ValidationError
from salesai.paths import Paths, get_paths

Handler = Callable[[argparse.Namespace, Paths], tuple[Any, str]]


# ---- 入出力の共通処理 ------------------------------------------------------------------


def _read_json(args: argparse.Namespace) -> Any:
    raw: str
    if getattr(args, "data", None):
        raw = args.data
    elif getattr(args, "input", None):
        if args.input == "-":
            raw = sys.stdin.buffer.read().decode("utf-8-sig")
        else:
            raw = Path(args.input).read_text(encoding="utf-8-sig")
    else:
        raise ValidationError(
            "input_required",
            "入力がありません",
            hint="--data '<JSON>' か --input <ファイル|-> で渡してください",
        )
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValidationError(
            "invalid_json", f"JSON として読めません（{e.lineno}行 {e.colno}列）: {e.msg}"
        ) from e


def _open(paths: Paths) -> sqlite3.Connection:
    if not paths.db.exists():
        raise SalesAIError(
            "not_initialized", "まだ初期化されていません", hint="salesai init を実行してください"
        )
    return db.open_db(paths.db)


def _table(rows: list[dict[str, Any]], cols: list[str]) -> str:
    if not rows:
        return "（該当なし）"
    lines = ["\t".join(cols)]
    for r in rows:
        lines.append("\t".join(str(r.get(c, "") if r.get(c) is not None else "") for c in cols))
    return "\n".join(lines)


# ---- init / doctor -------------------------------------------------------------------


SKILL_TARGETS = {
    "claude_code": Path(".claude") / "skills",
    "codex": Path(".agents") / "skills",
}


def deploy_skills(paths: Paths) -> dict[str, list[str]]:
    """skills/ を Claude Code 用と Codex 用の置き場にコピーする（本体は skills/ だけ）。"""
    import shutil

    placed: dict[str, list[str]] = {}
    sources = (
        sorted(p for p in paths.skills.iterdir() if (p / "SKILL.md").is_file())
        if (paths.skills.is_dir())
        else []
    )
    for tool, rel in SKILL_TARGETS.items():
        target_root = paths.home / rel
        target_root.mkdir(parents=True, exist_ok=True)
        names: list[str] = []
        for src in sources:
            dest = target_root / src.name
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
            names.append(src.name)
        placed[tool] = names
    return placed


def cmd_init(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    paths.data.mkdir(parents=True, exist_ok=True)
    existed = paths.db.exists()
    conn = db.connect(paths.db)
    applied = db.migrate(conn)
    profile_created = strategy.ensure_profile(paths.profile, paths.profile_source)
    version = strategy.ensure_baseline(conn, paths.profile)
    placed = deploy_skills(paths)
    data = {
        "db": str(paths.db),
        "created": not existed,
        "migrations_applied": applied,
        "schema_version": db.current_version(conn),
        "strategy_version": version,
        "skills": placed,
        "profile": str(paths.profile),
        "profile_created": profile_created,
    }
    text = (
        f"DB: {paths.db}（{'新規作成' if not existed else '既存'}、"
        f"スキーマ v{data['schema_version']}）\n"
        f"適用した移行: {applied or 'なし'}\n"
        f"スキルを配置: {', '.join(f'{k}={len(v)}件' for k, v in placed.items())}\n"
        "次は salesai doctor で環境を確認してください。"
    )
    return data, text


def _doctor_checks(paths: Paths, network: bool) -> list[dict[str, Any]]:
    import importlib
    import shutil

    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, hint: str = "", level: str = "error") -> None:
        checks.append(
            {
                "name": name,
                "ok": ok,
                "level": "ok" if ok else level,
                "detail": detail,
                "hint": "" if ok else hint,
            }
        )

    v = sys.version_info
    add(
        "python",
        v >= (3, 11),
        f"{v.major}.{v.minor}.{v.micro}",
        "Python 3.11 以上を導入してください",
    )
    missing = []
    for mod in ("keyring", "fastapi", "jinja2", "uvicorn", "tzdata"):
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(mod)
    add(
        "dependencies",
        not missing,
        "OK" if not missing else f"不足: {missing}",
        "uv sync を実行してください",
    )
    # Git は不要（営業ロジックの版は写しで持つ）。あれば場所を出すだけ
    add("git", True, shutil.which("git") or "なし（なくても動きます）", "")

    if not paths.db.exists():
        add("database", False, "未作成", "salesai init を実行してください")
        return checks
    conn = db.connect(paths.db)
    cur, latest = db.current_version(conn), db.latest_version()
    add(
        "database",
        cur == latest,
        f"スキーマ v{cur}（最新 v{latest}）",
        "salesai init で移行してください",
    )

    from salesai import credentials

    ok, detail = credentials.selftest()
    add(
        "keychain",
        ok,
        detail,
        "OS のキーチェーンが使えないため、送信と返信の確認はできません"
        "（リスト集めと文面作りは続けられます）。AI ツールの中で動かしているときは、"
        "ツールの制限（サンドボックス）で使えないことがあります。"
        "送信と返信の確認は営業AI のアプリが行います",
        # 夜の作業（AI ツールの中）でも止めない。送信と返信の確認はアプリが行う
        level="warn",
    )

    missing_skills = []
    if paths.skills.is_dir():
        names = [p.name for p in paths.skills.iterdir() if (p / "SKILL.md").is_file()]
        for rel in SKILL_TARGETS.values():
            for n in names:
                src = paths.skills / n / "SKILL.md"
                dst = paths.home / rel / n / "SKILL.md"
                if not dst.is_file() or dst.read_bytes() != src.read_bytes():
                    missing_skills.append(f"{rel.as_posix()}/{n}")
    add(
        "skills",
        not missing_skills,
        "OK" if not missing_skills else f"未配置または古い: {missing_skills}",
        "salesai init を実行してください",
    )

    errors = strategy.validate_dir(paths.strategy)
    add(
        "strategy",
        not errors,
        "OK" if not errors else " / ".join(errors),
        "strategy/ を直すか、salesai strategy rollback で戻してください",
    )

    s = settings.load_send_settings(conn)
    from salesai import rules

    problems = rules.sender_problems(s.sender)
    add(
        "sender_info",
        not problems,
        "OK" if not problems else " / ".join(problems),
        "管理画面の「設定」で送信者情報を直してください"
        "（メールの末尾に必ず表示されます。足りないあいだは送信しません）",
        level="warn",
    )
    accs = accounts_mod.list_accounts(conn, enabled_only=True)
    add(
        "accounts",
        bool(accs),
        f"{len(accs)} 件",
        "管理画面で送信アドレスを登録してください",
        level="warn",
    )
    no_inbox = [a.address for a in accs if not a.imap_host]
    add(
        "optout_inbox",
        not no_inbox,
        "OK" if not no_inbox else f"受信（IMAP）の設定がないアドレス: {len(no_inbox)} 件",
        "配信停止の返信を自動で取り込めません。送信アドレスに受信（IMAP）の設定を入れるか、"
        "停止の連絡を受けたら管理画面の停止リストに手で登録してください",
        level="warn",
    )
    add("test_mode", True, "試験モード（実際には送らない）" if s.test_mode else "本番モード")
    add(
        "auto_send",
        True,
        "オン（自動チェックを通った下書きを自動で承認し、定期実行が送信する）"
        if settings.get(conn, "auto_send") == "1"
        else "オフ（人が承認したものだけを送る）",
    )
    from salesai import routine

    rt = routine.status(conn, limit=1)
    if not rt["registered"]:
        add(
            "routine",
            False,
            "未登録",
            "AI に「セットアップして」と伝えると、定期実行を登録します",
            level="warn",
        )
    elif not rt["enabled"]:
        add("routine", True, f"オフ（登録: {rt['schedule']}）")
    else:
        add(
            "routine",
            not rt["overdue"],
            f"オン（登録: {rt['schedule']}）",
            "毎日の定期実行が2日以上完了していません。AI ツールの定期実行の設定と、"
            "PC が起動しているかを確かめてください",
            level="warn",
        )
    browser_ok, browser_detail = _browser_check()
    add(
        "browser",
        browser_ok,
        browser_detail,
        "フォーム営業を使うときは uv run salesai browser install を実行してください",
        level="warn",
    )

    if network:
        from salesai import connectivity

        for a in accs:
            ok, detail = connectivity.check_smtp(a)
            add(
                f"smtp:{a.address}",
                ok,
                detail,
                "ホスト・ポート・アプリパスワードを確認してください",
            )
            if a.imap_host:
                ok, detail = connectivity.check_imap(a)
                add(f"imap:{a.address}", ok, detail, "IMAP のホスト・ポートを確認してください")
    return checks


def _browser_check() -> tuple[bool, str]:
    """フォーム送信に使う Chromium が起動できるか（フォーム営業を使わないなら注意だけ）。"""
    import os
    import shutil

    custom = os.environ.get("SALESAI_CHROMIUM_PATH")
    if custom:
        return Path(custom).exists(), custom
    import importlib.util

    if importlib.util.find_spec("playwright") is None:
        return False, "playwright が入っていません"
    from salesai import workspace
    from salesai.paths import get_paths

    cache = [
        workspace.browsers_dir(get_paths().home),
        Path.home() / ".cache" / "ms-playwright",
        Path.home() / "Library" / "Caches" / "ms-playwright",
        Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright",
        Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "") or "/nonexistent"),
    ]
    found = any(p.is_dir() and any(p.glob("chromium*")) for p in cache)
    return found or shutil.which("chromium") is not None, "Chromium あり" if found else "未導入"


def cmd_browser_install(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """フォーム用のブラウザ（Chromium）を、作業フォルダの .tools/browsers に入れる。

    フォームは画面を出さずに（headless で）送るので、Chromium の headless shell だけを
    入れる（約200MB）。
    """
    import os
    import subprocess
    import sys

    from salesai import workspace

    target = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or workspace.browsers_dir(paths.home))
    target.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(target)}
    # 固定の引数で、この Python の playwright を呼ぶ
    res = subprocess.run(
        [sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"],
        env=env,
        check=False,
    )
    if res.returncode != 0:
        raise StateError(
            "browser_install_failed",
            "フォーム用のブラウザを入れられませんでした",
            hint="ネットワークを確かめて、もう一度実行してください（フォーム営業を使わないなら、なくても動きます）",
        )
    return {"path": str(target)}, f"フォーム用のブラウザを入れました: {target}"


def cmd_doctor(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    checks = _doctor_checks(paths, network=args.network)
    failed = [c for c in checks if c["level"] == "error"]
    data = {"ok": not failed, "checks": checks}
    lines = []
    for c in checks:
        mark = {"ok": "合格", "warn": "注意", "error": "不合格"}[c["level"]]
        line = f"[{mark}] {c['name']}: {c['detail']}"
        if c["hint"]:
            line += f"\n        → {c['hint']}"
        lines.append(line)
    if failed:
        raise SalesAIError(
            "doctor_failed",
            f"{len(failed)} 件の不合格があります",
            hint="\n".join(lines),
            details=data,
        )
    return data, "\n".join(lines)


# ---- lead ------------------------------------------------------------------------------


def cmd_lead_add(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    # 先に全件を検証し、1件でも不正なら何も保存しない
    errors = []
    parsed: list[leads.LeadInput] = []
    to_reject: list[tuple[leads.LeadInput, str]] = []
    allowed = strategy.regions(paths.strategy)
    insta_rule = strategy.instagram_rule(paths.strategy)
    conditions = strategy.priorities(paths.strategy)
    excluded_if = strategy.exclusions(paths.strategy)
    for i, obj in enumerate(items):
        try:
            exclusion_checks = None
            if isinstance(obj, dict):
                obj = dict(obj)
                exclusion_checks = obj.pop("exclusion_checks", None)
            lead = leads.parse_input(obj, strategy.categories(paths.strategy))
            if insta_rule == "require" and not lead.instagram_url:
                to_reject.append((lead, "Instagram なし"))
                raise ValidationError(
                    "instagram_required",
                    "営業の設定で Instagram が必須になっていますが、instagram_url がありません",
                    hint="相手のサイトからリンクされた Instagram を確かめて"
                    " instagram_url に入れてください。見つからなければ、この相手は登録しません",
                )
            problem = leads.check_region(lead.region, allowed)
            if problem:
                if (lead.region or "").strip() and "対象の地域ではありません" in problem:
                    to_reject.append((lead, "地域外"))
                raise ValidationError("out_of_region", "対象の地域を確かめられません", hint=problem)
            reason = leads.exclusion_reason(exclusion_checks, excluded_if)
            if reason:
                to_reject.append((lead, reason))
                raise ValidationError(
                    "excluded",
                    f"この相手は、営業の設定の除外の条件に当たります（{reason}）",
                    hint="この相手は登録しません（外した記録は残しました）。ほかの相手だけで登録し直してください",
                )
            conn = _open(paths)
            leads.require_precheck(conn, lead)
            leads.refuse_copied(
                leads.copied_texts(conn, lead.url, lead.fit_reason, lead.business, parsed)
            )
            parsed.append(leads.apply_priorities(lead, conditions))
        except ValidationError as e:
            errors.append({"index": i, "error": e.to_dict()})
    if to_reject:
        # 地域外・Instagram なしの会社は「外した」と記録し、次から調べ直さないようにする
        from salesai import collect

        conn = _open(paths)
        for lead, reason in to_reject:
            collect.reject(
                conn, lead.url, reason, company=lead.company, source_list=lead.source_list
            )
    if errors:
        raise ValidationError(
            "invalid_lead",
            f"{len(errors)} 件の入力が不正なため、保存していません",
            hint="details の各 hint に従って直してから、もう一度実行してください",
            details=errors,
        )
    # メールの掲載ページも、保存の前に全件確かめる（1件でも確かめられなければ何も保存しない）
    checked = []
    for i, lead in enumerate(parsed):
        try:
            checked.append(leads.verify_email(lead))
        except ValidationError as e:
            errors.append({"index": i, "error": e.to_dict()})
    if errors:
        raise ValidationError(
            "email_not_verified",
            f"{len(errors)} 件のメールアドレスを確認できなかったため、保存していません",
            hint="details の各 hint に従って、掲載ページを直すか"
            " email を外してから再実行してください",
            details=errors,
        )
    # メモの事実と優先条件の証拠を、書かれたページで確かめる（メモが1つも合わなければ保存しない）
    confirmed: list[tuple[leads.LeadInput, list[str]]] = []
    for i, lead in enumerate(checked):
        try:
            lead, notes = leads.check_lead_claims(lead)
            confirmed.append((leads.apply_priorities(lead, conditions), notes))
        except ValidationError as e:
            errors.append({"index": i, "error": e.to_dict()})
    if errors:
        raise ValidationError(
            "claims_not_verified",
            f"{len(errors)} 件の調査メモを、書いたページで確かめられなかったため、保存していません",
            hint="details の各 hint に従ってメモを直してから、もう一度実行してください",
            details=errors,
        )
    conn = _open(paths)
    saved = []
    for lead, notes in confirmed:
        row = leads.add_lead(conn, lead, verify=False)
        row["counted"] = leads.counts_toward_target(row)
        if not row["counted"] and row.get("eligibility") == "ok":
            notes = [
                *notes,
                f"{leads.MIN_SEND_SCORE}点未満のため、送れる数に数えません（文面も作りません）",
            ]
        row["notes"] = notes
        saved.append(row)
    cols = ["id", "company", "domain", "eligibility", "fit_score", "counted", "duplicate"]
    return {"leads": saved}, _table(saved, cols)


def cmd_lead_list(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    rows = leads.list_leads(
        conn,
        categories=strategy.categories(paths.strategy),
        eligibility=args.eligibility,
        industry=args.industry,
        region=args.region,
        without_draft=args.without_draft,
        query=args.query,
        category=args.category,
        source=args.source,
        client_eval=args.client_eval,
        min_score=args.min_score,
        unscored=args.unscored,
        sort=args.sort,
        limit=args.limit,
        offset=args.offset,
    )
    cols = ["id", "company", "category", "fit_score", "eligibility", "client_eval"]
    return {"leads": rows}, _table(rows, cols)


def cmd_lead_today(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """送信の設定（送れる枠）に届くまで集めるための、今日の目標と進み具合。

    目標 = 1日に送れる枠 − まだ送っていない送信対象（在庫）。メールとフォームで別に数える。
    1日に調べる候補には上限がある（営業ロジックの「毎日の収集」）。
    """
    from zoneinfo import ZoneInfo

    from salesai.clock import system_clock

    conn = _open(paths)
    now = system_clock()
    local = now.astimezone(ZoneInfo(settings.get(conn, "timezone")))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    capacity, planned = sender.planning_capacity(conn, now)
    stock = leads.sendable_stock(conn)
    need = {k: max(capacity[k] - stock[k], 0) for k in ("email", "form")}
    pending = leads.pending_drafts(conn)
    # 今日作る下書きの数 = 送れる枠 − まだ送っていない下書き
    to_draft = {k: max(capacity[k] - pending[k], 0) for k in ("email", "form")}
    counts = leads.added_since(conn, start)
    added = sum(counts.values())
    cap = strategy.load_daily_target(paths.strategy).max_candidates
    room = max(cap - added, 0)
    need_total = need["email"] + need["form"]
    if need_total == 0:
        reason = "送れる枠の分だけ送信対象がそろっています"
    elif room == 0:
        reason = "今日調べる上限に達しました"
    else:
        reason = "送れる枠に届いていません"
    data = {
        "date": local.date().isoformat(),
        "capacity": capacity,
        "stock": stock,
        "need": need,
        "need_total": need_total,
        "pending_drafts": pending,
        "to_draft": to_draft,
        "min_score": leads.MIN_SEND_SCORE,
        "regions": list(strategy.regions(paths.strategy)),
        # 送信アドレスを登録する前は、1つ登録したときの枠で目標を数える
        "planned_capacity": planned,
        "added_today": added,
        "sendable_today": counts.get("ok", 0),
        "by_eligibility_today": counts,
        "max_candidates": cap,
        "remaining_candidates": room,
        "done": need_total == 0 or room == 0,
        "reason": reason,
    }
    text = (
        ("（送信アドレスを登録する前なので、1つ登録したときの枠で数えています）" if planned else "")
        + f"{data['date']}: 1日に送れる枠はメール {capacity['email']} 通"
        f"・フォーム {capacity['form']} 件。"
        f"まだ送っていない送信対象はメール {stock['email']} 件・フォーム {stock['form']} 件。"
        f"今日の登録 {added} 件（上限 {cap} 件）。{reason}"
        + (
            ""
            if data["done"]
            else f"（あとメール {need['email']} 件・フォーム {need['form']} 件。"
            f"調べられるのは最大 {room} 件）"
        )
    )
    return data, text


def cmd_lead_update(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    conn = _open(paths)
    allowed = strategy.regions(paths.strategy)
    out = []
    for obj in items:
        lead_id = obj.get("id") if isinstance(obj, dict) else None
        if lead_id is None:
            raise ValidationError("id_required", "更新するリードの id を入れてください")
        if "region" in obj and (problem := leads.check_region(obj.get("region"), allowed)):
            raise ValidationError("out_of_region", "対象の地域を確かめられません", hint=problem)
        notes: list[str] = []
        if "memo" in obj or isinstance(obj.get("priority_checks"), list):
            current = leads.get_lead(conn, int(lead_id))
            fixed, notes = leads.verify_claims(
                str(current["company"]),
                obj.get("memo"),
                obj.get("priority_checks")
                if isinstance(obj.get("priority_checks"), list)
                else None,
            )
            if fixed is not None:
                obj = {**obj, "priority_checks": fixed}
        if "fit_reason" in obj or "business" in obj:
            current = leads.get_lead(conn, int(lead_id))
            leads.refuse_copied(
                leads.copied_texts(
                    conn,
                    str(current["url"]),
                    obj.get("fit_reason") if "fit_reason" in obj else None,
                    obj.get("business") if "business" in obj else None,
                )
            )
        obj = leads.cap_unproven(conn, int(lead_id), obj, strategy.priorities(paths.strategy))
        row = leads.update_lead(
            conn, int(lead_id), obj, categories=strategy.categories(paths.strategy)
        )
        out.append({**row, "notes": notes})
    return {"leads": out}, _table(out, ["id", "company", "category", "fit_score", "eligibility"])


def cmd_lead_recheck(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """「営業お断り」と判定したリードを、いまの検出ルールで判定し直す。"""
    conn = _open(paths)
    ids = args.ids or [
        int(r["id"]) for r in leads.list_leads(conn, eligibility="no_solicit", limit=1000)
    ]
    out = [leads.recheck_no_solicit(conn, int(i)) for i in ids]
    return {"leads": out}, _table(out, ["id", "company", "eligibility", "rechecked", "reason"])


def cmd_lead_feedback(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """シートに書かれたクライアント評価を取り込む。"""
    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    conn = _open(paths)
    out = []
    for obj in items:
        if not isinstance(obj, dict) or obj.get("id") in (None, ""):
            raise ValidationError(
                "id_required", "評価には、シートの ID 列の番号を id として入れてください"
            )
        out.append(
            leads.set_client_eval(
                conn,
                int(obj["id"]),
                obj.get("evaluation"),
                str(obj.get("note") or ""),
                actor="client",
            )
        )
    return {"leads": out}, _table(out, ["id", "company", "client_eval", "client_eval_note"])


# ---- draft -----------------------------------------------------------------------------


def _require_grounds(conn: sqlite3.Connection, obj: Any) -> None:
    """その会社だけの事実（調査メモ）がない相手には、文面を作らせない。"""
    if not isinstance(obj, dict):
        return
    lead_id = obj.get("lead_id")
    if obj.get("draft_id") is not None:
        lead_id = drafts.get_draft(conn, int(obj["draft_id"]))["lead_id"]
    if lead_id is None:
        return
    lead = leads.get_lead(conn, int(lead_id))
    if obj.get("draft_id") is None and (other := leads.same_company_contacted(conn, lead)):
        raise ValidationError(
            "same_company",
            f"同じ名前・同じ都道府県の会社（リード id={other}）に、すでに文面があります",
            hint="別のドメインのサイトを持つ同じ会社とみられます。2通送らないよう、作りません",
        )
    if not leads.has_grounds(lead):
        raise ValidationError(
            "no_grounds",
            f"リード id={lead_id} の調査メモに、文面の根拠になる事実がありません",
            hint="その会社のサイトを読み、その会社だけの事実（施工事例の名前・最近の取り組みなど）と"
            "ページの URL を salesai lead update の memo に書いてから、文面を作ってください。"
            "サイトに事実が見つからない相手には作りません",
        )


def cmd_draft_put(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    payload = _read_json(args)
    items = payload if isinstance(payload, list) else [payload]
    conn = _open(paths)
    limits = strategy.load_limits(paths.strategy)
    from salesai import autosend, readiness

    readiness.require_for_drafts(conn, paths.strategy)
    saved = []
    for obj in items:
        _require_grounds(conn, obj)
        d = drafts.put_draft(conn, obj, limits)
        # 自動送信モードなら、自動チェックを通った下書きはスクリプトが承認する
        result = autosend.try_approve(conn, int(d["id"]), paths.strategy)
        got = drafts.get_draft(conn, int(d["id"]))
        # 送る前の自動の点検（直したほうがよい点。保存は止めない）
        advice = drafts.advice(conn, got, strategy.load_messaging(paths.strategy))
        saved.append({**got, **result, "advice": advice})
    return {"drafts": saved}, _table(
        saved, ["id", "lead_id", "status", "subject", "strategy_version", "auto_check"]
    )


def cmd_draft_guide(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    who = settings.load_send_settings(conn).sender
    text = mailguide.guide(for_template=False) + "\n" + mailguide.self_intro(who.company, who.name)
    # 人が最近直したところと、書き直しの依頼。同じ直しを先回りするために読む
    edits = drafts.recent_edits(conn)
    redos = drafts.recent_redo_comments(conn)
    from salesai import readiness

    missing = readiness.draft_blockers(conn, paths.strategy)
    if missing:
        text = (
            "文面を作る前に必要な設定が済んでいないので、文面は作らない。"
            "利用者に、管理画面で次を入れてもらうよう伝える: "
            + " / ".join(m.text for m in missing)
            + "\n\n"
            + text
        )
    out = {
        "ready": not missing,
        "missing": [m.text for m in missing],
        "guide": text,
        "sender": {"company": who.company, "name": who.name},
        "recent_edits": edits,
        "recent_redo_comments": redos,
    }
    if edits or redos:
        text += (
            f"\n\n最近の人の直し: {len(edits)} 件、書き直しの依頼: {len(redos)} 件（--json で読む）"
        )
    return out, text


def cmd_draft_list(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    rows = drafts.list_drafts(
        conn, status=args.status, channel=args.channel, limit=args.limit, offset=args.offset
    )
    if not args.full:
        for r in rows:
            r.pop("body_ai", None)
    return {"drafts": rows}, _table(
        rows, ["id", "lead_id", "company", "status", "subject", "redo_comment"]
    )


# ---- send ------------------------------------------------------------------------------


def cmd_send(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    report = sender.run(
        conn,
        dry_run=args.dry_run,
        preview=args.preview,
        limit=args.limit,
        channel=None if args.channel == "all" else args.channel,
        screenshots_dir=paths.data / "screenshots",
    )
    data = report.to_dict()
    s = data["summary"]
    mode = "事前判定" if report.preview else ("試験モード" if report.dry_run else "本番送信")
    lines = [f"[{mode}] 対象 {s['candidates']} 件: {s['results']}"]
    if s["skip_reasons"]:
        lines.append(
            "送らなかった理由: " + ", ".join(f"{k}={v}件" for k, v in s["skip_reasons"].items())
        )
    pending = sender.pending_sends(conn)
    if pending:
        lines.append(
            f"要確認（pending のまま）: {len(pending)} 件。管理画面のレポートで確認してください"
        )
    data["pending"] = pending
    return data, "\n".join(lines)


# ---- strategy --------------------------------------------------------------------------


def cmd_strategy_validate(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    if args.dir:
        target = Path(args.dir)
    else:
        strategy.ensure_profile(paths.profile, paths.profile_source)
        target = paths.strategy
    errors = strategy.validate_dir(target)
    if errors:
        raise ValidationError(
            "strategy_invalid",
            "営業ロジックの形式が不正です",
            hint=" / ".join(errors),
            details=errors,
        )
    limits = strategy.load_limits(target)
    data = {
        "valid": True,
        "limits": {"subject_max": limits.subject_max, "body_max": limits.body_max},
    }
    return data, f"合格（件名 {limits.subject_max} 文字以内、本文 {limits.body_max} 文字以内）"


def cmd_strategy_commit(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    v = strategy.commit(conn, paths.profile, paths.strategy, args.note, code_home=paths.home)
    return {"version": v}, f"営業ロジックをバージョン {v} として確定しました"


def cmd_strategy_propose(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """strategy/ の変更を改善案として取っておく（確定しない。確定は人が管理画面で行う）。"""
    from salesai import proposals

    p = proposals.propose(_open(paths), paths.profile, paths.strategy, args.note)
    return {"proposal_id": p["id"], "files": sorted(p["files"])}, (
        "改善案として取っておきました（まだ確定していません）。"
        "管理画面のホームで、あなたが差分を見て「この内容で更新する」を押すと、新しい版になります"
    )


def cmd_strategy_rollback(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    v = strategy.rollback(conn, paths.profile, paths.strategy, args.version, code_home=paths.home)
    return {"version": v}, f"営業ロジックをバージョン {v} に戻しました"


def cmd_strategy_list(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    rows = strategy.list_versions(conn)
    cur = strategy.current_version(conn)
    return {"current": cur, "versions": rows}, (
        f"現在: v{cur}\n" + _table(rows, ["version", "note", "created_at"])
    )


# ---- account ---------------------------------------------------------------------------


def cmd_account_add(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("パスワード（アプリパスワード）: ")
    acc = accounts_mod.add_account(
        conn,
        address=args.address,
        password=password,
        kind=args.kind,
        host=args.host or "",
        port=args.port or 0,
        security=args.security or "",
        imap_host=args.imap_host or "",
        imap_port=args.imap_port or 0,
        daily_cap=args.daily_cap,
    )
    return (
        acc.public_dict(),
        f"送信アドレス {acc.address} を登録しました（パスワードはキーチェーンに保存）",
    )


def cmd_account_list(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    from salesai import deliverability

    now = system_clock()
    rows = []
    for a in accounts_mod.list_accounts(conn):
        h = deliverability.health(conn, a)
        rows.append(
            {
                **a.public_dict(),
                "paused": a.paused_at(now),
                "bounce": f"{h['bounced']}/{h['sent']}（{h['verdict']}）",
            }
        )
    return {"accounts": rows}, _table(
        rows, ["id", "address", "kind", "host", "daily_cap", "enabled", "paused", "bounce"]
    )


def cmd_account_auth_check(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """テスト送信で届いたメールの、SPF・DKIM・DMARC の判定と、届いた場所を読む（読むだけ）。"""
    from salesai import deliverability

    out = deliverability.check_auth(_open(paths), args.id)
    if not out["found"]:
        return out, "テストメールが見つかりません。1分ほど待ってから、もう一度確かめてください"
    lines = [f"届いた場所: {'受信トレイ' if out['folder'] == 'inbox' else '迷惑メールのフォルダ'}"]
    lines += [f"{k.upper()}: {v}" for k, v in out["results"].items()]
    lines += [f"対処（{k.upper()}）: {v}" for k, v in out["advice"].items()]
    return out, "\n".join(lines)


def cmd_account_test_send(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """送信アドレス自身にテストメールを1通送る（見た目と届き方の確認）。"""
    out = sender.send_self_test(_open(paths), args.id)
    return out, (
        f"{out['to']} にテストメールを送りました。受信トレイ（迷惑メールのフォルダも）で、"
        "届き方と末尾の表示を確かめてください"
    )


def cmd_account_detect(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    """メールアドレスからメールサービスを判別し、設定と案内を返す（管理画面の自動入力と同じ）。"""
    from salesai import mailsetup

    preset = mailsetup.detect(args.address)
    if preset is None:
        guide = mailsetup.unknown_guide()
        steps = [f"{i}. {st['text']}" for i, st in enumerate(guide["steps"], 1)]
        return guide, "\n".join(
            ["メールサービスを判別できませんでした。次の順で設定します:", *steps]
        )
    data = {"found": True, **preset.to_dict()}
    lines = [f"{preset.label}{'（推測）' if preset.guessed else ''}"]
    if preset.supported:
        lines.append(f"送信（SMTP）: {preset.host}:{preset.port}（{preset.security}）")
        lines.append(f"受信（IMAP）: {preset.imap_host}:{preset.imap_port}")
        lines.append(f"パスワード: {preset.login_hint}")
        if preset.login_help_url:
            lines.append(f"作成ページ: {preset.login_help_url}")
    if preset.warning:
        lines.append(f"注意: {preset.warning}")
    if preset.personal:
        lines.append(f"注意: {mailsetup.PERSONAL_NOTE}")
    for i, st in enumerate(preset.steps, 1):
        lines.append(f"{i}. {st.text}" + (f"（{st.url}）" if st.url else ""))
    for t in preset.troubles:
        lines.append(
            f"うまくいかないとき: {t.symptom} → {t.fix}" + (f"（{t.url}）" if t.url else "")
        )
    return data, "\n".join(lines)


def cmd_account_enable(args: argparse.Namespace, paths: Paths) -> tuple[Any, str]:
    conn = _open(paths)
    acc = accounts_mod.set_enabled(conn, args.id, args.command_name == "enable")
    return acc.public_dict(), f"{acc.address}: {'有効' if acc.enabled else '無効'}"


# ---- 組み立て --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    # --json と --home はサブコマンドの前後どちらにも書ける。サブコマンド側では既定値を置かず
    # （SUPPRESS）、前に書いた値を上書きしないようにする。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="機械が読める JSON で出力する",
    )
    common.add_argument(
        "--home",
        default=argparse.SUPPRESS,
        help="作業ディレクトリ（既定: カレント、環境変数 SALESAI_HOME）",
    )
    common.add_argument("--db", default=argparse.SUPPRESS, help="DB の場所（デモは data/demo.db）")

    def json_input(p: argparse.ArgumentParser) -> None:
        g = p.add_mutually_exclusive_group()
        g.add_argument("--data", help="JSON 文字列")
        g.add_argument("--input", help="JSON ファイルのパス。- で標準入力")

    def paging(p: argparse.ArgumentParser) -> None:
        p.add_argument("--limit", type=int, default=100)
        p.add_argument("--offset", type=int, default=0)

    parser = argparse.ArgumentParser(
        prog="salesai",
        description="営業AI のコマンド。AI と人の操作はすべてここを通る。",
    )
    # 上位のパーサーには別の定義を置く（親パーサーの定義は子と共有されるため）
    parser.add_argument("--json", action="store_true", help="機械が読める JSON で出力する")
    parser.add_argument("--home", help="作業ディレクトリ（既定: カレント、環境変数 SALESAI_HOME）")
    parser.add_argument(
        "--db", help="DB の場所（既定: data/salesai.db、環境変数 SALESAI_DB）。デモは data/demo.db"
    )
    parser.add_argument("--version", action="version", version=f"salesai {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler: Handler, help_: str, parent: Any = sub) -> argparse.ArgumentParser:
        p: argparse.ArgumentParser = parent.add_parser(name, help=help_, parents=[common])
        p.set_defaults(handler=handler, command_name=name)
        return p

    add("init", cmd_init, "DB作成、設定の初期化、スキルの配置")
    browser = sub.add_parser("browser", help="フォーム用のブラウザ").add_subparsers(
        dest="sub", required=True
    )
    add("install", cmd_browser_install, "フォーム用のブラウザを作業フォルダに入れる", browser)
    p = add("doctor", cmd_doctor, "環境の自己診断")
    p.add_argument("--network", action="store_true", help="SMTP と IMAP への接続も確かめる")

    lead = sub.add_parser("lead", help="リード").add_subparsers(dest="sub", required=True)
    p = add("add", cmd_lead_add, "リードを検証して保存（重複排除、適格判定つき）", lead)
    json_input(p)
    add("today", cmd_lead_today, "送れる枠に届くまでの、今日の収集の目標と進み具合", lead)
    p = add("list", cmd_lead_list, "条件でリードを取り出す", lead)
    p.add_argument("--eligibility", choices=leads.ELIGIBILITY)
    p.add_argument("--industry")
    p.add_argument("--region")
    p.add_argument("--query")
    p.add_argument("--without-draft", action="store_true", help="下書きのないリードだけ")
    p.add_argument(
        "--category", help="ターゲット区分（school / content / multi_store / other、A/B/C も可）"
    )
    p.add_argument("--source", choices=("web", "instagram"))
    p.add_argument(
        "--client-eval",
        choices=("want", "conditional", "no", "none"),
        help="クライアント評価で絞る（none は未評価）",
    )
    p.add_argument("--min-score", type=int, help="営業適合スコアがこの値以上")
    p.add_argument("--unscored", action="store_true", help="まだ採点していないリードだけ")
    p.add_argument("--sort", choices=("id", "score", "similarity"), default="id")
    paging(p)
    p = add("update", cmd_lead_update, "調査結果（スコア・SNS・年商など）を書き足す", lead)
    json_input(p)
    p = add("recheck", cmd_lead_recheck, "「営業お断り」の判定を、いまの検出ルールでやり直す", lead)
    p.add_argument("ids", nargs="*", type=int, help="リードの id（省略すると営業お断りの全件）")
    p = add("feedback", cmd_lead_feedback, "シートのクライアント評価を取り込む", lead)
    json_input(p)
    from salesai import cli_collect

    cli_collect.register_lead(lead, add, json_input)
    cli_collect.register_houjin(sub, add)

    draft = sub.add_parser("draft", help="下書き").add_subparsers(dest="sub", required=True)
    p = add("put", cmd_draft_put, "下書きを保存（再作成依頼には draft_id を付ける）", draft)
    json_input(p)
    add("guide", cmd_draft_guide, "新規開拓メールの決まりと、出す前の点検", draft)
    p = add("list", cmd_draft_list, "状態で下書きを取り出す", draft)
    p.add_argument("--status", choices=drafts.STATUSES)
    p.add_argument("--channel", choices=("email", "form"))
    p.add_argument("--full", action="store_true", help="AI案の本文も含める")
    paging(p)

    p = add("send", cmd_send, "承認済みを固定ルールに通して送信")
    p.add_argument("--dry-run", action="store_true", help="試験モード：実際には送らない")
    p.add_argument("--preview", action="store_true", help="事前判定だけを表示し、何も変更しない")
    p.add_argument("--limit", type=int, help="今回送る最大件数")
    p.add_argument(
        "--channel",
        choices=("all", "email", "form"),
        default="all",
        help="メールだけ（email）、フォームだけ（form）を送る",
    )

    st = sub.add_parser("strategy", help="営業ロジック").add_subparsers(dest="sub", required=True)
    p = add("validate", cmd_strategy_validate, "営業ロジックの形式を検査", st)
    p.add_argument("--dir", help="検査するフォルダ（既定: プロファイルの strategy/）")
    p = add("commit", cmd_strategy_commit, "新バージョンとして確定", st)
    p.add_argument("--note", required=True, help="変更内容の説明")
    p = add(
        "propose",
        cmd_strategy_propose,
        "変更を改善案として取っておく（確定は人が管理画面で行う。定期実行の振り返りで使う）",
        st,
    )
    p.add_argument("--note", required=True, help="改善案の説明（何を、なぜ変えるか）")
    p = add("rollback", cmd_strategy_rollback, "指定バージョンに戻す", st)
    p.add_argument("version", type=int)
    add("list", cmd_strategy_list, "バージョンの一覧", st)

    acc = sub.add_parser("account", help="送信アドレス").add_subparsers(dest="sub", required=True)
    p = add("add", cmd_account_add, "送信アドレスを登録（パスワードはキーチェーンへ）", acc)
    p.add_argument("--address", required=True)
    p.add_argument("--kind", choices=("gmail", "smtp"), default="gmail")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--security", choices=("ssl", "starttls", "plain"))
    p.add_argument("--imap-host")
    p.add_argument("--imap-port", type=int)
    p.add_argument("--daily-cap", type=int, default=50)
    p.add_argument(
        "--password-stdin", action="store_true", help="パスワードを標準入力の1行目から読む"
    )
    add("list", cmd_account_list, "送信アドレスの一覧", acc)
    p = add(
        "detect",
        cmd_account_detect,
        "メールアドレスからメールサービスを判別し、設定とパスワードの案内を出す",
        acc,
    )
    p.add_argument("--address", required=True)
    p = add(
        "test-send",
        cmd_account_test_send,
        "送信アドレス自身にテストメールを1通送る（営業先には送らない。1日3通まで）",
        acc,
    )
    p.add_argument("--id", type=int, required=True, help="送信アドレスの id（account list）")
    p = add(
        "auth-check",
        cmd_account_auth_check,
        "テスト送信で届いたメールの、送信ドメインの認証（SPF・DKIM・DMARC）を読む",
        acc,
    )
    p.add_argument("--id", type=int, required=True, help="送信アドレスの id（account list）")
    for name in ("enable", "disable"):
        p = add(
            name,
            cmd_account_enable,
            f"送信アドレスを{'有効' if name == 'enable' else '無効'}にする",
            acc,
        )
        p.add_argument("id", type=int)

    _register_extra(sub, add, json_input)
    return parser


def _register_extra(sub: Any, add: Callable[..., argparse.ArgumentParser], json_input: Any) -> None:
    """後から足したコマンド（返信・レポート・画面・ログ書き出し）を登録する。"""
    from salesai import cli_extra

    cli_extra.register(sub, add, json_input)


def _command_label(args: argparse.Namespace) -> str:
    parts = [getattr(args, "command", None), getattr(args, "sub", None)]
    if getattr(args, "action", None):  # 3段のコマンド（lead candidates add など）
        parts.append(getattr(args, "command_name", None))
    elif getattr(args, "sub", None):  # 2段のコマンド（lead add など）
        parts[1] = getattr(args, "command_name", parts[1])
    return " ".join(p for p in parts if p)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    paths = get_paths(args.home, args.db)
    from salesai import workspace

    workspace.apply_env(paths.home)
    label = _command_label(args)
    try:
        data, text = args.handler(args, paths)
    except SalesAIError as e:
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "command": label, "error": e.to_dict()},
                    ensure_ascii=False,
                    default=str,
                )
            )
        else:
            print(f"エラー: {e.message}", file=sys.stderr)
            if e.hint:
                print(f"対処: {e.hint}", file=sys.stderr)
        return e.exit_code
    if args.json:
        print(
            json.dumps(
                {"ok": True, "command": label, "data": data}, ensure_ascii=False, default=str
            )
        )
    else:
        print(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
