"""ファイルの置き場所。

既定ではカレントディレクトリ（リポジトリの直下）を基準にする。
環境変数 SALESAI_HOME で変えられる（テストで使う）。

利用者ごとの内容（営業ロジック、ターゲットの区分、参考アカウント、顧客の資料）は
「プロファイル」に置き、リポジトリには含めない。既定は profile/（git 管理外）で、
環境変数 SALESAI_PROFILE で別の場所にできる。プロファイルがなければ、
profile.example/ の汎用の見本から作る。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    home: Path
    #: DB の場所を変える（デモ用の DB を分けるときに使う）。None なら data/salesai.db
    db_override: Path | None = None
    #: プロファイルの場所。None なら profile/
    profile_override: Path | None = None

    @property
    def profile(self) -> Path:
        return self.profile_override or self.home / "profile"

    @property
    def profile_example(self) -> Path:
        return self.home / "profile.example"

    @property
    def profile_source(self) -> Path:
        """プロファイルを初めて作るときの元。

        profiles/ に利用者のプロファイルが1つだけあれば（その利用者用の非公開リポジトリ）それを、
        なければ汎用の見本（profile.example/）を使う。
        """
        root = self.home / "profiles"
        found = (
            [p for p in sorted(root.iterdir()) if (p / "strategy").is_dir()]
            if root.is_dir()
            else []
        )
        return found[0] if len(found) == 1 else self.profile_example

    @property
    def data(self) -> Path:
        return self.home / "data"

    @property
    def db(self) -> Path:
        return self.db_override or self.data / "salesai.db"

    @property
    def is_demo(self) -> bool:
        return self.db_override is not None and self.db_override.stem.startswith("demo")

    @property
    def strategy(self) -> Path:
        return self.profile / "strategy"

    @property
    def skills(self) -> Path:
        return self.home / "skills"

    @property
    def exports(self) -> Path:
        return self.data / ("demo-exports" if self.is_demo else "exports")

    @property
    def backups(self) -> Path:
        return self.data / "backups"


def get_paths(
    home: str | os.PathLike[str] | None = None, db: str | os.PathLike[str] | None = None
) -> Paths:
    if home is None:
        home = os.environ.get("SALESAI_HOME") or Path.cwd()
    base = Path(home).resolve()
    db = db or os.environ.get("SALESAI_DB") or None
    override = None
    if db:
        p = Path(db)
        override = (p if p.is_absolute() else base / p).resolve()
    profile = os.environ.get("SALESAI_PROFILE") or None
    profile_path = None
    if profile:
        pp = Path(profile)
        profile_path = (pp if pp.is_absolute() else base / pp).resolve()
    return Paths(base, override, profile_path)
