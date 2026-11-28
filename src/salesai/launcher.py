"""はじめる（ダブルクリックで起動するファイル）から呼ばれるメニュー。

クライアントが、コマンドを覚えずに使い始められるようにする。
  1 デモを見る         … デモ用のデータ（data/demo.db、架空の事業者・試験モード）で管理画面を開く
  2 営業AI を使う      … 本番の管理画面を開く（初回はセットアップ画面に案内される）
  3 最新版に更新する    … メニューを閉じ、起動ファイル側で更新してから開き直す（終了コード 10）
  4 困ったとき         … 診断と、伏せ字済みの診断ファイルの書き出し
  5 デモを作り直す      … デモ用のデータを消して作り直す
  0 終わる
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path

from salesai import db, strategy
from salesai.paths import Paths, get_paths

#: 起動ファイルに「更新してから開き直して」と伝える終了コード
EXIT_UPDATE = 10
DEMO_DB = "data/demo.db"

InputFn = Callable[[str], str]
PrintFn = Callable[[str], None]
ServeFn = Callable[[Paths, int], None]

MENU = """
========================================
  営業AI
========================================
  1  デモを見る（架空のデータ・送信しません）
  2  営業AI を使う
  3  最新版に更新する
  4  困ったとき（診断・診断ファイルの書き出し）
  5  デモのデータを作り直す
  0  終わる
----------------------------------------"""


def free_port(start: int = 8765, tries: int = 20) -> int:
    """管理画面に使える空いているポートを探す。"""
    for port in range(start, start + tries):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise OSError("空いているポートが見つかりません")


def prepare(paths: Paths) -> None:
    """DB の作成・移行、営業ロジックの初期バージョン、スキルの配置（何度行っても安全）。"""
    from salesai.cli import deploy_skills

    conn = db.open_db(paths.db)
    strategy.ensure_profile(paths.profile, paths.profile_source)
    strategy.ensure_baseline(conn, paths.profile)
    conn.close()
    deploy_skills(paths)


ROUTINE_HINT = (
    "毎日の作業（リスト収集・文面案・返信の確認など）の定期実行が、まだ登録されていません。\n"
    "このフォルダを Claude Code か Codex で開き、「セットアップして」と伝えると登録されます。"
)


def routine_registered(paths: Paths) -> bool:
    """定期実行（AI ツールの定期タスク）が登録済みか。"""
    from salesai import settings

    conn = db.open_db(paths.db)
    try:
        return bool(settings.get(conn, "routine_schedule"))
    finally:
        conn.close()


def _serve(paths: Paths, port: int) -> None:
    from salesai.web import server

    server.serve(paths, port=port, open_browser=True)


def demo_paths(home: Path) -> Paths:
    return get_paths(home, DEMO_DB)


def ensure_demo(paths: Paths, say: PrintFn, reset: bool = False) -> None:
    from salesai import demo

    if reset:
        for suffix in ("", "-wal", "-shm"):
            Path(str(paths.db) + suffix).unlink(missing_ok=True)
    conn = db.open_db(paths.db)
    try:
        if not conn.execute("SELECT 1 FROM leads LIMIT 1").fetchone():
            say("デモ用のデータを作っています…")
            counts = demo.seed(conn, paths)
            say(f"デモ用のデータを作りました（リード {counts['leads']} 件）。")
    finally:
        conn.close()


def doctor(paths: Paths, say: PrintFn) -> None:
    from salesai import export
    from salesai.cli import _doctor_checks

    checks = _doctor_checks(paths, network=False)
    for c in checks:
        mark = {"ok": "合格", "warn": "注意", "error": "不合格"}[c["level"]]
        say(f"[{mark}] {c['name']}: {c['detail']}")
        if c["hint"]:
            say(f"        → {c['hint']}")
    conn = db.open_db(paths.db)
    try:
        path = export.write(conn, paths.exports, checks)
    finally:
        conn.close()
    say("")
    say(f"診断ファイルを書き出しました: {path}")
    say(
        "不具合を報告するときは、このファイルを添えてください（宛先・本文・パスワードは含まれません）。"
    )


def run(
    home: Path | None = None,
    *,
    choice: str | None = None,
    ask: InputFn = input,
    say: PrintFn = print,
    serve: ServeFn = _serve,
) -> int:
    """メニューを出して、選ばれたことを行う。終了コードを返す。"""
    real = get_paths(home)
    prepare(real)
    while True:
        say(MENU)
        picked = (
            choice if choice is not None else ask("番号を入れて Enter を押してください: ")
        ).strip()
        picked = picked.translate(str.maketrans("０１２３４５", "012345"))
        if picked == "0":
            say("終わります。")
            return 0
        if picked == "1" or picked == "5":
            demo = demo_paths(real.home)
            ensure_demo(demo, say, reset=picked == "5")
            port = free_port()
            say("デモの管理画面を開きます。終わるときは、この画面で Ctrl+C を押してください。")
            serve(demo, port)
        elif picked == "2":
            port = free_port()
            if not routine_registered(real):
                say(ROUTINE_HINT)
            say("営業AI の管理画面を開きます。終わるときは、この画面で Ctrl+C を押してください。")
            serve(real, port)
        elif picked == "3":
            say("更新の準備をします。この画面はいったん閉じて、更新が終わると自動で開き直します。")
            return EXIT_UPDATE
        elif picked == "4":
            doctor(real, say)
        else:
            say(f"「{picked}」は選べません。0〜5 の数字を入れてください。")
        if choice is not None:  # 起動ファイルから番号を渡されたときは1回だけ行う
            return 0
