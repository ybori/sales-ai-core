"""国税庁の法人番号データ（全件ダウンロード）を取り込み、会社名で引く。

- 国税庁 法人番号公表サイトが公開している、都道府県ごとの全件ファイル（CSV・Unicode）を使う
  （ログインなし・無料）。利用者が `salesai houjin fetch` を実行したときだけ取得する
- 取得したデータは作業フォルダの data/houjin.db に置く（営業の DB とは別。控えの対象にしない）
- 使い道: 会社が実在するか、登記上の所在地（都道府県）、閉鎖していないかを、Web 検索より先に確かめる

通信先は法人番号公表サイトだけ（NFR-02）。
urllib.request を読み込めるのは pagecheck.py とこのモジュールだけ。
"""

from __future__ import annotations

import csv
import html
import io
import re
import sqlite3
import tempfile
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from datetime import datetime
from http.cookiejar import CookieJar
from pathlib import Path
from typing import IO, Any

from salesai.clock import iso, system_clock
from salesai.errors import SalesAIError, ValidationError

SITE = "https://www.houjin-bangou.nta.go.jp"
INDEX_URL = SITE + "/download/zenken/index.html"
TOKEN_FIELD = "jp.go.nta.houjin_bangou.framework.web.common.CNSFWTokenProcessor.request.token"  # noqa: S105
TIMEOUT_SECONDS = 60
#: 1ファイルの上限（東京都の分割ファイルでも 40MB ほど）
MAX_BYTES = 300_000_000
USER_AGENT = "Mozilla/5.0 (compatible; salesai-houjin/0.1)"
BATCH = 5000

PREFECTURES = (
    "北海道",
    "青森県",
    "岩手県",
    "宮城県",
    "秋田県",
    "山形県",
    "福島県",
    "茨城県",
    "栃木県",
    "群馬県",
    "埼玉県",
    "千葉県",
    "東京都",
    "神奈川県",
    "新潟県",
    "富山県",
    "石川県",
    "福井県",
    "山梨県",
    "長野県",
    "岐阜県",
    "静岡県",
    "愛知県",
    "三重県",
    "滋賀県",
    "京都府",
    "大阪府",
    "兵庫県",
    "奈良県",
    "和歌山県",
    "鳥取県",
    "島根県",
    "岡山県",
    "広島県",
    "山口県",
    "徳島県",
    "香川県",
    "愛媛県",
    "高知県",
    "福岡県",
    "佐賀県",
    "長崎県",
    "熊本県",
    "大分県",
    "宮崎県",
    "鹿児島県",
    "沖縄県",
)

KIND_LABELS = {
    "101": "国の機関",
    "201": "地方公共団体",
    "301": "株式会社",
    "302": "有限会社",
    "303": "合名会社",
    "304": "合資会社",
    "305": "合同会社",
    "399": "その他の設立登記法人",
    "401": "外国会社等",
    "499": "その他",
}

#: 名前を比べるときに外す、法人の種類の言葉
_LEGAL_WORDS = (
    "株式会社",
    "有限会社",
    "合同会社",
    "合名会社",
    "合資会社",
    "一般社団法人",
    "一般財団法人",
    "公益社団法人",
    "公益財団法人",
    "特定非営利活動法人",
    "NPO法人",
    "医療法人社団",
    "医療法人財団",
    "医療法人",
    "社会福祉法人",
    "学校法人",
    "宗教法人",
    "(株)",
    "(有)",
    "(同)",
    "(一社)",
    "(一財)",
)
_SPACE_RE = re.compile(r"[\s・･　]+")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS houjin (
    number TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    norm TEXT NOT NULL,
    furigana TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    pref TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    street TEXT NOT NULL DEFAULT '',
    post TEXT NOT NULL DEFAULT '',
    close_date TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS houjin_norm ON houjin(norm);
CREATE INDEX IF NOT EXISTS houjin_pref ON houjin(pref);
CREATE TABLE IF NOT EXISTS houjin_files (
    pref TEXT PRIMARY KEY,
    rows INTEGER NOT NULL,
    file_name TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL
);
"""

#: (url, POST する本文か None) → 読み出せる応答
Opener = Callable[[str, bytes | None], IO[bytes]]


def normalize(name: str) -> str:
    """会社名を比べやすい形にする（全角・半角をそろえ、法人の種類と空白を外す）。"""
    s = unicodedata.normalize("NFKC", name or "")
    for word in _LEGAL_WORDS:
        s = s.replace(unicodedata.normalize("NFKC", word), "")
    return _SPACE_RE.sub("", s).lower()


def pref_name(value: str) -> str:
    """「東京」「東京都」のどちらでも、都道府県の正式な名前にする。"""
    v = (value or "").strip()
    for p in PREFECTURES:
        short = p if p == "北海道" else p[:-1]
        if v in (p, short):
            return p
    raise ValidationError(
        "invalid_prefecture", f"都道府県の名前を入れてください（例: 東京都）: {v[:20]}"
    )


def parse_index(page: str) -> tuple[str, dict[str, list[str]]]:
    """ダウンロードのページから、送信に使う合言葉と、都道府県ごとのファイル番号を読む。"""
    m = re.search(re.escape(TOKEN_FIELD) + r'"\s+value="([^"]+)"', page)
    if not m:
        raise SalesAIError(
            "houjin_page_changed",
            "法人番号公表サイトのページの形が変わったため、取得できませんでした",
            hint="営業AI をアップデートしてから、もう一度試してください",
        )
    start = page.find('id="csv-unicode"')
    end = page.find('id="xml-unicode"', start)
    section = page[start:end] if start >= 0 and end > start else ""
    files: dict[str, list[str]] = {}
    for block in re.finditer(r'<dt class="mb05">(.+?)</dt>(.*?)</dl>', section, re.S):
        name = html.unescape(block.group(1)).strip()
        files[name] = re.findall(r"doDownload\((\d+)\)", block.group(2))
    if not files:
        raise SalesAIError(
            "houjin_page_changed",
            "法人番号公表サイトのページから、ファイルの一覧を読めませんでした",
            hint="営業AI をアップデートしてから、もう一度試してください",
        )
    return m.group(1), files


def _default_opener() -> Opener:
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def open_(url: str, data: bytes | None) -> IO[bytes]:
        if not url.startswith(SITE + "/"):
            raise ValueError("法人番号公表サイト以外には接続しません")
        req = urllib.request.Request(  # noqa: S310
            url, data=data, headers={"User-Agent": USER_AGENT}
        )
        resp: IO[bytes] = opener.open(req, timeout=TIMEOUT_SECONDS)
        return resp

    return open_


def _rows(zip_path: Path) -> Iterator[tuple[str, ...]]:
    with zipfile.ZipFile(zip_path) as z:
        for member in z.namelist():
            if not member.lower().endswith(".csv"):
                continue
            with z.open(member) as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
                for row in csv.reader(text):
                    # 30 列。最新の行（latest=1）で、表示してよいもの（hihyoji=0）だけ
                    if len(row) < 30 or row[23] != "1" or row[29] not in ("", "0"):
                        continue
                    yield (
                        row[1],
                        row[6],
                        normalize(row[6]),
                        row[28],
                        row[8],
                        row[9],
                        row[10],
                        row[11],
                        row[15],
                        row[18],
                    )


def open_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def fetch(
    db_path: Path,
    prefs: list[str],
    opener: Opener | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """都道府県ごとの全件ファイルを取得して取り込む（その都道府県の前のデータは入れ替える）。"""
    names = [pref_name(p) for p in prefs]
    if not names:
        raise ValidationError("prefecture_required", "--pref に都道府県を入れてください")
    get = opener or _default_opener()
    say = progress or (lambda _msg: None)
    try:
        with closing(get(INDEX_URL, None)) as resp:
            page = resp.read(5_000_000).decode("utf-8", errors="replace")
    except OSError as e:
        raise SalesAIError(
            "houjin_unreachable",
            "法人番号公表サイトにつながりませんでした",
            hint="インターネットにつながっているか確かめて、時間をおいてもう一度試してください",
        ) from e
    token, files = parse_index(page)
    conn = open_db(db_path)
    out = []
    work = db_path.parent / "houjin-download"
    work.mkdir(parents=True, exist_ok=True)
    for pref in names:
        numbers = files.get(pref)
        if not numbers:
            raise SalesAIError(
                "houjin_file_missing",
                f"{pref} のファイルが、法人番号公表サイトに見つかりませんでした",
                hint="時間をおいてもう一度試してください（月末の更新中のことがあります）",
            )
        conn.execute("DELETE FROM houjin WHERE pref = ?", (pref,))
        count = 0
        for i, number in enumerate(numbers, start=1):
            say(f"{pref} {i}/{len(numbers)} を取得しています")
            body = urllib.parse.urlencode(
                {TOKEN_FIELD: token, "event": "download", "selDlFileNo": number}
            ).encode()
            with tempfile.NamedTemporaryFile(dir=work, suffix=".zip", delete=False) as tmp:
                tmp_path = Path(tmp.name)
                try:
                    with closing(get(INDEX_URL, body)) as resp:
                        size = 0
                        while chunk := resp.read(1 << 20):
                            size += len(chunk)
                            if size > MAX_BYTES:
                                raise SalesAIError(
                                    "houjin_too_large", "ファイルが大きすぎるため止めました"
                                )
                            tmp.write(chunk)
                except OSError as e:
                    tmp_path.unlink(missing_ok=True)
                    raise SalesAIError(
                        "houjin_unreachable",
                        f"{pref} のファイルを取得できませんでした",
                        hint="時間をおいてもう一度試してください",
                    ) from e
            try:
                if not zipfile.is_zipfile(tmp_path):
                    raise SalesAIError(
                        "houjin_bad_file",
                        f"{pref} のファイルを読めませんでした（サイトの形が変わった可能性）",
                        hint="営業AI をアップデートしてから、もう一度試してください",
                    )
                say(f"{pref} {i}/{len(numbers)} を取り込んでいます")
                batch: list[tuple[str, ...]] = []
                for row in _rows(tmp_path):
                    batch.append(row)
                    if len(batch) >= BATCH:
                        _insert(conn, batch)
                        count += len(batch)
                        batch = []
                _insert(conn, batch)
                count += len(batch)
            finally:
                tmp_path.unlink(missing_ok=True)
        conn.execute(
            "INSERT INTO houjin_files(pref, rows, file_name, fetched_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(pref) DO UPDATE SET rows = excluded.rows,"
            " fetched_at = excluded.fetched_at",
            (pref, count, ",".join(numbers), iso(now or system_clock())),
        )
        conn.commit()
        out.append({"pref": pref, "rows": count})
    conn.close()
    with suppress(OSError):
        work.rmdir()
    return out


def _insert(conn: sqlite3.Connection, rows: list[tuple[str, ...]]) -> None:
    if rows:
        conn.executemany(
            "INSERT OR REPLACE INTO houjin(number, name, norm, furigana, kind, pref, city,"
            " street, post, close_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


def status(db_path: Path) -> list[dict[str, Any]]:
    """取り込み済みの都道府県と件数。"""
    if not db_path.exists():
        return []
    conn = open_db(db_path)
    try:
        return [dict(r) for r in conn.execute("SELECT pref, rows, fetched_at FROM houjin_files")]
    finally:
        conn.close()


def _view(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d.pop("norm", None)
    d["kind_label"] = KIND_LABELS.get(d["kind"], "")
    d["address"] = f"{d['pref']}{d['city']}{d['street']}"
    d["closed"] = bool(d["close_date"])
    return d


def find(
    db_path: Path, name: str, pref: str | None = None, limit: int = 10
) -> list[dict[str, Any]]:
    """会社名で引く（名前が同じものを先に、次に名前を含むもの）。閉鎖した法人も返す。"""
    key = normalize(name)
    if len(key) < 2:
        raise ValidationError("name_too_short", "会社名を2文字以上で入れてください")
    loaded = status(db_path)
    if not loaded:
        raise SalesAIError(
            "houjin_not_loaded",
            "法人番号のデータがまだありません",
            hint="salesai houjin fetch --pref 東京都 のように、"
            "先に都道府県のデータを取得してください",
        )
    p = ""
    if pref:
        p = pref_name(pref)
        if p not in {r["pref"] for r in loaded}:
            raise SalesAIError(
                "houjin_not_loaded",
                f"{p} のデータがまだありません",
                hint=f"salesai houjin fetch --pref {p} で取得してください",
            )
    conn = open_db(db_path)
    try:
        exact = conn.execute(
            "SELECT * FROM houjin WHERE norm = ? AND (? = '' OR pref = ?)"
            " ORDER BY close_date != '', number LIMIT ?",
            (key, p, p, limit),
        ).fetchall()
        rest: list[sqlite3.Row] = []
        if len(exact) < limit:
            like = "%" + key.replace("%", "").replace("_", "") + "%"
            rest = conn.execute(
                "SELECT * FROM houjin WHERE norm LIKE ? AND norm != ? AND (? = '' OR pref = ?)"
                " ORDER BY close_date != '', length(norm), number LIMIT ?",
                (like, key, p, p, limit - len(exact)),
            ).fetchall()
        return [{**_view(r), "match": "exact"} for r in exact] + [
            {**_view(r), "match": "partial"} for r in rest
        ]
    finally:
        conn.close()
