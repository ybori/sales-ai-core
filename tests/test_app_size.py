"""アプリ本体の大きさの検査（scripts/check_app_size.py、NFR-13）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_app_size.py"
spec = importlib.util.spec_from_file_location("check_app_size", SCRIPT)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_small_bundle_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = tmp_path / "営業AI.app" / "Contents"
    app.mkdir(parents=True)
    (app / "bin").write_bytes(b"x" * 1024)
    assert mod.main([str(tmp_path / "営業AI.app")]) == 0
    assert "OK" in capsys.readouterr().out


def test_too_big_or_missing_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    big = tmp_path / "setup.exe"
    with big.open("wb") as f:
        f.truncate(mod.LIMIT + 1)
    assert mod.main([str(big)]) == 1
    assert "大きすぎます" in capsys.readouterr().out
    assert mod.main([]) == 1
