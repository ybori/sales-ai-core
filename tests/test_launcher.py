"""はじめる（ダブルクリックで起動するファイル）のメニュー。"""

from __future__ import annotations

from pathlib import Path

import pytest

from salesai import db, launcher
from salesai.paths import Paths


class Recorder:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.lines: list[str] = []
        self.served: list[tuple[Path, int]] = []

    def ask(self, prompt: str) -> str:
        return self.answers.pop(0)

    def say(self, line: str) -> None:
        self.lines.append(line)

    def serve(self, paths: Paths, port: int) -> None:
        self.served.append((paths.db, port))

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def run(home: Paths, answers: list[str], choice: str | None = None) -> tuple[int, Recorder]:
    r = Recorder(answers)
    code = launcher.run(home.home, choice=choice, ask=r.ask, say=r.say, serve=r.serve)
    return code, r


def test_first_start_prepares_everything(home: Paths) -> None:
    code, r = run(home, ["0"])
    assert code == 0 and "終わります" in r.text
    assert home.db.exists()
    assert (home.home / ".claude" / "skills" / "setup" / "SKILL.md").is_file()
    assert (home.home / ".agents" / "skills" / "setup" / "SKILL.md").is_file()


def test_demo_is_created_once_and_opened(home: Paths) -> None:
    code, r = run(home, ["1", "１", "0"])  # 全角の数字でも選べる
    assert code == 0
    assert [p.name for p, _ in r.served] == ["demo.db", "demo.db"]
    assert r.text.count("デモ用のデータを作りました") == 1
    conn = db.open_db(home.home / "data" / "demo.db")
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] >= 15
    # 本番の DB にはデモのデータが入らない
    real = db.open_db(home.db)
    assert real.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0


def test_demo_can_be_reset(home: Paths) -> None:
    run(home, ["1", "0"])
    conn = db.open_db(home.home / "data" / "demo.db")
    conn.execute("UPDATE leads SET company = '書き換え'")
    conn.close()
    code, r = run(home, ["5", "0"])
    assert code == 0 and "デモ用のデータを作りました" in r.text
    conn = db.open_db(home.home / "data" / "demo.db")
    assert conn.execute("SELECT COUNT(*) FROM leads WHERE company = '書き換え'").fetchone()[0] == 0


def test_real_admin_screen(home: Paths) -> None:
    code, r = run(home, ["2", "0"])
    assert code == 0 and [p.name for p, _ in r.served] == ["salesai.db"]
    assert r.served[0][1] >= 8765


def test_update_hands_back_to_the_launcher(home: Paths) -> None:
    code, r = run(home, ["3"])
    assert code == launcher.EXIT_UPDATE and "更新" in r.text


def test_trouble_writes_diagnostics(home: Paths) -> None:
    code, r = run(home, ["4", "0"])
    assert code == 0 and "診断ファイルを書き出しました" in r.text
    assert list((home.data / "exports").glob("salesai-diagnostics-*.json"))


def test_unknown_choice_and_single_choice(home: Paths) -> None:
    code, r = run(home, ["9", "0"])
    assert code == 0 and "0〜5 の数字" in r.text
    code, r = run(home, [], choice="0")
    assert code == 0
    code, r = run(home, [], choice="4")
    assert code == 0 and "診断ファイル" in r.text


def test_free_port_skips_busy_ports() -> None:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        busy = s.getsockname()[1]
        assert launcher.free_port(busy, 5) != busy
    with pytest.raises(OSError):
        with socket.socket() as s2:
            s2.bind(("127.0.0.1", 0))
            launcher.free_port(s2.getsockname()[1], 1)


def test_menu_command(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    from salesai import cli

    assert cli.main(["menu", "--choice", "0"]) == 0
    with pytest.raises(SystemExit) as e:
        cli.main(["menu", "--choice", "3"])
    assert e.value.code == launcher.EXIT_UPDATE


def test_launch_files_exist_and_are_executable() -> None:
    import os

    root = Path(__file__).resolve().parents[1]
    mac = root / "はじめる-Mac.command"
    win = root / "はじめる-Windows.bat"
    assert mac.is_file() and win.is_file()
    if os.name != "nt":
        assert os.access(mac, os.X_OK)
    for ps1 in (root / "scripts").glob("*.ps1"):
        # Windows PowerShell 5.1 が日本語を正しく読めるよう、UTF-8 の BOM 付きで保存する
        assert ps1.read_bytes().startswith(b"\xef\xbb\xbf"), ps1


def test_admin_screen_reminds_to_register_routine(home: Paths) -> None:
    """定期実行が未登録なら、メニューの 2 で「セットアップして」を案内する。"""
    from salesai import db, routine

    code, r = run(home, ["2", "0"])
    assert code == 0 and "セットアップして" in r.text
    conn = db.open_db(home.db)
    routine.register(conn, "毎日 9:00 に毎日の営業作業")
    conn.close()
    code, r = run(home, ["2", "0"])
    assert code == 0 and "セットアップして" not in r.text  # 登録済みなら出さない


def test_update_scripts_do_not_wait_for_login() -> None:
    """ログイン情報がなくても更新が止まらず、GitHub Desktop の Pull を案内する。"""
    root = Path(__file__).resolve().parents[1]
    for name in ("update.sh", "update.ps1"):
        text = (root / "scripts" / name).read_text(encoding="utf-8")
        assert "GIT_TERMINAL_PROMPT" in text and "Pull origin" in text, name
        assert "uv run salesai init" in text, name  # 取得できなくても残りの準備は行う
