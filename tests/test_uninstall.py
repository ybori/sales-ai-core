"""アンインストール（#37、T-24 の Python 側）。キーチェーンのパスワードを消す。"""

from __future__ import annotations

import json

import pytest

from salesai import accounts, cli, credentials
from salesai.paths import Paths

from .conftest import MemoryKeyring


def test_uninstall_needs_yes_and_removes_passwords(
    home: Paths, memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--home", str(home.home), "init"]) == 0
    capsys.readouterr()
    from salesai import db

    conn = db.open_db(home.db)
    for addr in ("a@example.jp", "b@example.jp"):
        accounts.add_account(
            conn, address=addr, password="pw", host="smtp.example.jp", port=587, security="starttls"
        )
    conn.close()
    memory_keyring.set_password(credentials.SERVICE, credentials.DOCTOR_PROBE, "probe")

    assert cli.main(["--home", str(home.home), "--json", "uninstall"]) != 0
    assert credentials.get_password("a@example.jp") == "pw"
    capsys.readouterr()

    assert cli.main(["--home", str(home.home), "--json", "uninstall", "--yes"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["data"]["removed"] == 2 and out["data"]["left"] == 0
    assert memory_keyring.store == {}
    assert "example.jp" not in json.dumps(out)  # 宛先は出さない


def test_uninstall_without_db(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--home", str(home.home), "--json", "uninstall", "--yes"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["removed"] == 0
