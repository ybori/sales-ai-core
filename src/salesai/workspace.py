"""作業フォルダの中だけで動かすための設定（NFR-11）。

uv・Python・一時保存・フォーム用のブラウザは、作業フォルダの `.tools/` に置く。
導入スクリプトと入口（`salesai`・`salesai.cmd`）は環境変数でそこを指す。
AI ツールが `uv run salesai` を直接呼んだときにも、フォーム用のブラウザは作業フォルダのものを使う。
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path

TOOLS_DIR = ".tools"


def tools_dir(home: Path) -> Path:
    return home / TOOLS_DIR


def browsers_dir(home: Path) -> Path:
    return tools_dir(home) / "browsers"


def apply_env(home: Path, environ: MutableMapping[str, str] | None = None) -> None:
    """作業フォルダにブラウザが入っていれば、そこを使うようにする（環境変数が指定済みなら変えない）。

    以前の導入でホームのキャッシュに入れたブラウザしかない利用者は、そのまま使える。
    """
    env = os.environ if environ is None else environ
    if not env.get("PLAYWRIGHT_BROWSERS_PATH") and browsers_dir(home).is_dir():
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir(home))


APP_PID_ENV = "SALESAI_APP_PID"


def pid_alive(pid: int) -> bool:
    """そのプロセスが動いているか。Windows でも相手を止めずに確かめる。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        synchronize, wait_timeout = 0x00100000, 0x00000102
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined,unused-ignore]
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return False
        try:
            return bool(kernel32.WaitForSingleObject(handle, 0) == wait_timeout)
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def watch_app(
    on_gone: Callable[[], None],
    environ: Mapping[str, str] | None = None,
    interval: float = 5.0,
) -> threading.Thread | None:
    """アプリから起動されたとき、アプリが落ちたら on_gone を呼ぶ（管理画面を取り残さない）。"""
    env = os.environ if environ is None else environ
    raw = env.get(APP_PID_ENV, "")
    if not raw.isdigit():
        return None
    pid = int(raw)

    def loop() -> None:
        while pid_alive(pid):
            time.sleep(interval)
        on_gone()

    thread = threading.Thread(target=loop, name="watch-app", daemon=True)
    thread.start()
    return thread
