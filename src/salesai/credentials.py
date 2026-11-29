"""パスワードの保存先（OSのキーチェーン）。DB・ファイル・ログには書かない（NFR-03）。"""

from __future__ import annotations

import contextlib

import keyring
import keyring.errors

SERVICE = "salesai"
#: salesai doctor がキーチェーンの読み書きを確かめるときに使う名前
DOCTOR_PROBE = "__salesai_doctor__"


def set_password(address: str, password: str) -> None:
    keyring.set_password(SERVICE, address, password)


def get_password(address: str) -> str | None:
    value = keyring.get_password(SERVICE, address)
    return None if value is None else str(value)


def delete_password(address: str) -> None:
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, address)


def selftest() -> tuple[bool, str]:
    """キーチェーンに読み書きできるか確かめる（salesai doctor）。"""
    probe = DOCTOR_PROBE
    try:
        keyring.set_password(SERVICE, probe, "probe")
        ok = keyring.get_password(SERVICE, probe) == "probe"
        keyring.delete_password(SERVICE, probe)
    except Exception as e:  # キーチェーンの実装ごとに例外が違う
        return False, f"{type(e).__name__}: {e}"
    backend = type(keyring.get_keyring()).__name__
    return ok, backend
