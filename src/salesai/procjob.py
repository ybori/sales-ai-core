"""裏で動かすコマンド（AI ツールの導入・ログイン・接続の確認）の進み具合を、画面に出すための入れ物。

出力は画面に出すためだけにメモリに持ち、ファイルやログには書かない。
"""

from __future__ import annotations

import contextlib
import locale
import os
import signal
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def popen_options() -> dict[str, Any]:
    """子のプロセスごと止められるように起動する。Windows では黒い窓を出さない。"""
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
        return {"creationflags": flags}
    return {"start_new_session": True}


def kill_tree(proc: subprocess.Popen[Any]) -> None:
    """プロセスとその子をまとめて止める。"""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def decode_line(raw: bytes) -> str:
    """コマンドの出力の1行を文字にする。UTF-8 で読めなければ、この PC の文字コードで読む。

    Windows の PowerShell などは、日本語の文字コード（cp932）で出すことがあるため。
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


@dataclass
class ProcJob:
    label: str = ""
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=400))
    returncode: int | None = None
    _proc: subprocess.Popen[bytes] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(
        self,
        label: str,
        argv: list[str],
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        close_stdin: bool = False,
    ) -> bool:
        """始める。すでに動いていれば False。

        close_stdin なら、入力をすぐ閉じる（入力の終わりを待つコマンドが止まらないように。
        Codex の exec は、端末につながっていないと、入力の終わりまで読んでから動く）。
        """
        with self._lock:
            if self.running:
                return False
            self.label = label
            self.lines.clear()
            self.returncode = None
            try:
                # 文字ではなくバイトで受け取り、1行ずつ読める文字コードで直す（_decode）
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=env,
                    cwd=cwd,
                    **popen_options(),
                )
            except OSError as e:
                self.lines.append(f"始められませんでした: {e}")
                self.returncode = -1
                return True
            self._proc = proc
            if close_stdin and proc.stdin is not None:
                proc.stdin.close()
        threading.Thread(target=self._read, args=(proc,), daemon=True).start()
        return True

    def _read(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            self.lines.append(decode_line(line).rstrip("\r\n"))
        self.returncode = proc.wait()

    def send(self, text: str) -> bool:
        """動いているコマンドに1行渡す（ログインのコードの貼り付けなど）。"""
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            proc.stdin.write((text.strip() + "\n").encode("utf-8"))
            proc.stdin.flush()
        except OSError:
            return False
        return True

    def stop(self) -> None:
        if self._proc is not None:
            kill_tree(self._proc)

    def wait(self, timeout: float | None = None) -> int | None:
        if self._proc is not None:
            try:
                self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return None
        # 読み取りのスレッドが終わるのを少し待つ
        for _ in range(50):
            if self.returncode is not None:
                break
            threading.Event().wait(0.02)
        return self.returncode

    def snapshot(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "running": self.running,
            "returncode": self.returncode,
            "lines": list(self.lines),
        }
