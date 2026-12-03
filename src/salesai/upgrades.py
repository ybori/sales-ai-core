"""アプリの更新に伴う、営業の設定の改善案（利用者の profile/strategy/ は更新で上書きしない）。

採点の見本（profile.example/strategy/scoring.md）に「優先する条件への当てはまり」を足す前の
scoring.md を使い続けていると、「## 優先条件」に当てはまる会社に点が入らない。管理画面の起動のときに
それを見つけ、直した scoring.md を改善案として出す。確定は、人がホームで押したときだけ行う。

優先する条件の行がある前の見本（v0.2.5〜v0.2.13）の配点のままなら、今の見本（配点と、相性・SNS の
厳しくした基準）を別の改善案として出す。
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from salesai import proposals, strategy, strategy_form
from salesai.clock import system_clock
from salesai.db import audit
from salesai.errors import SalesAIError
from salesai.paths import Paths

#: この改善案の名前（人が更新した・見送ったら、もう出さない）。変えると、もう一度出てしまう
SCORING_KEY = "scoring-priority-row"
SCORING_NOTE = (
    "採点に「優先する条件への当てはまり」を足します。今の配点にはこの項目がなく、"
    "「優先する条件」に当てはまる会社にも点が入らないためです。"
    "配点が変わるので、次に集める会社の点数も変わります（40点未満の会社には文面を作りません）"
)

#: 2つ目の改善案（優先する条件の行がある前の見本から、今の見本へ）。前の案とは別に出す
POINTS_KEY = "scoring-example-2026-12"
POINTS_NOTE = (
    "採点の配点と基準を、今の見本に合わせます。業種の一致を40点、優先する条件を25点に上げ、"
    "事業規模・SNS・参考アカウントは5点に下げます。「提供サービスとの相性」は業種が合うだけでは"
    "点を付けず、SNS は Instagram を「優先」か「必須」にしたときだけ数えます。"
    "次に集める会社の点数が変わります（40点未満の会社には文面を作りません）"
)

PRIORITY_ROW = "優先する条件への当てはまり"
PRIORITY_POINTS = 20

#: 優先する条件の行があり、今の見本より前に公開した見本の配点（v0.2.5〜v0.2.13）
PRIORITY_TABLES: tuple[dict[str, int], ...] = (
    {
        "業種・事業内容の一致": 25,
        PRIORITY_ROW: 20,
        "事業規模": 10,
        "SNS での活動": 10,
        "提供サービスとの相性": 10,
        "シグナル（今まさに必要としていそうな合図）": 15,
        "参考アカウントとの事業上の類似性": 10,
    },
)

#: 前の見本の配点（書き換えていない利用者を見分ける）
OLD_TABLES: tuple[dict[str, int], ...] = (
    {
        "業種・事業内容の一致": 30,
        "事業規模": 15,
        "SNS での活動": 15,
        "提供サービスとの相性": 15,
        "シグナル（今まさに必要としていそうな合図）": 15,
        "参考アカウントとの事業上の類似性": 10,
    },
    {
        "業種・事業内容の一致": 30,
        "事業規模": 20,
        "SNS での活動": 20,
        "提供サービスとの相性": 15,
        "参考 Instagram アカウントとの事業上の類似性": 15,
    },
)
#: 前の見本の「判定の基準」（これ以外の行は、利用者が書き足したものとして残す）
OLD_CRITERIA = (
    "- 確認できない項目は 0 点とし、理由に「未確認」と書く。推測で点を付けない",
    "- SNS での活動は、相手のサイトからリンクされた SNS で確かめる（Instagram にはログインしない）",
    "- 参考アカウントが決まっていなければ、類似性は 0 点として「参考アカウント未設定」と書く",
    "- 理由は「項目: 点数（根拠）」を項目ごとに1行で書く。根拠には確認した事実を書く",
    "- 70 点以上を優先、40〜69 点を通常、39 点以下を低優先とする",
    "- 評価（営業したい／条件次第／対象外）と食い違った候補は、改善のときに配点や基準を見直す",
)
KEPT_NOTE = "- 次からは、前から書き足してあった基準（上と食い違うときは、こちらに従う）"

_HEADING_LINE_RE = re.compile(r"^##\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*]\s")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_PRIORITY_RE = re.compile(r"優先.*条件|条件.*優先")
#: 「（ここに書く）」「なし」など、条件を書いていない項目
_NO_ITEM_RE = re.compile(r"^(（.*）|なし|未定|未設定|特になし)?$")


def _section(lines: list[str], heading: str) -> tuple[int, int]:
    """見出しの本文の範囲（行の番号。見出しの次の行から、次の見出しの前まで）。"""
    start = next(
        (
            i + 1
            for i, ln in enumerate(lines)
            if (m := _HEADING_LINE_RE.match(ln)) and m.group(1) == heading
        ),
        None,
    )
    if start is None:
        raise ValueError(f"「## {heading}」がありません")
    end = start
    while end < len(lines) and not _HEADING_LINE_RE.match(lines[end]):
        end += 1
    return start, end


def _body(lines: list[str], heading: str) -> list[str]:
    start, end = _section(lines, heading)
    return lines[start:end]


def _blocks(body: list[str]) -> list[list[str]]:
    """箇条書きの1項目（続きの行を含む）ごとに分ける。"""
    out: list[list[str]] = []
    fresh = True
    for line in body:
        if not line.strip():
            fresh = True
            continue
        if fresh or _BULLET_RE.match(line):
            out.append([])
        out[-1].append(line)
        fresh = False
    return out


def _plain(block: Iterable[str]) -> str:
    """折り返しや空白の違いを除いて比べるための形。"""
    return "".join("".join(block).split())


def has_priority_items(targeting_text: str) -> bool:
    """targeting.md の「## 優先条件」に、実際の条件が1つ以上あるか。"""
    text = _COMMENT_RE.sub("", targeting_text)
    return any(
        not _NO_ITEM_RE.match(item)
        for heading, body in strategy._sections(text).items()
        if heading.startswith("優先条件")
        for item in strategy_form.items_of(body)
    )


def has_priority_row(scoring_text: str) -> bool:
    """scoring.md の「## 配点」に、優先する条件の行があるか（書き方の違いは同じとみなす）。"""
    sec = strategy._sections(_COMMENT_RE.sub("", scoring_text)).get("配点", "")
    return any(_PRIORITY_RE.search(item) for item in strategy_form.items_of(sec))


def _scale(points: list[int], total: int) -> list[int]:
    """合計が total になるよう、比を保って整数にする（端数の大きい行から1点ずつ足す）。"""
    whole = sum(points)
    out = [p * total // whole for p in points]
    order = sorted(range(len(points)), key=lambda i: (-(points[i] * total % whole), i))
    for i in order[: total - sum(out)]:
        out[i] += 1
    return out


def _with_example(lines: list[str], example: list[str]) -> list[str]:
    """配点と判定の基準を今の見本のものにする（書き足した行と、ほかの見出しは残す）。"""
    start, end = _section(lines, "配点")
    body = lines[start:end]
    rows = [ln for ln in _body(example, "配点") if strategy._POINT_RE.match(ln)]
    first = next(i for i, ln in enumerate(body) if strategy._POINT_RE.match(ln))
    rest = [ln for ln in body[first:] if not strategy._POINT_RE.match(ln)]
    lines = [*lines[:start], *body[:first], *rows, *rest, *lines[end:]]

    start, end = _section(lines, "判定の基準")
    new = _blocks(_body(example, "判定の基準"))
    known = {_plain(b) for b in (*OLD_CRITERIA, *new)}
    kept = [ln for b in _blocks(lines[start:end]) if _plain(b) not in known for ln in b]
    criteria = [ln for b in new for ln in b]
    if kept:
        criteria += [KEPT_NOTE, *kept]
    tail = [""] if end < len(lines) else []
    return [*lines[:start], *criteria, *tail, *lines[end:]]


def _with_row(lines: list[str], example: list[str]) -> list[str]:
    """利用者の配点の行を残したまま、優先する条件の行と、その判定の基準を足す。"""
    start, end = _section(lines, "配点")
    found = [(i, m) for i in range(start, end) if (m := strategy._POINT_RE.match(lines[i]))]
    scaled = _scale([int(m.group(2)) for _, m in found], 100 - PRIORITY_POINTS)
    out = list(lines)
    for (i, m), point in zip(found, scaled, strict=True):
        out[i] = f"{lines[i][: m.start(2)]}{point}{lines[i][m.end(2) :]}"
    out.insert(found[-1][0] + 1, f"- {PRIORITY_ROW}: {PRIORITY_POINTS}")

    rule = next(b for b in _blocks(_body(example, "判定の基準")) if PRIORITY_ROW in b[0])
    start, end = _section(out, "判定の基準")
    while end > start and not out[end - 1].strip():
        end -= 1
    return [*out[:end], *rule, *out[end:]]


def upgraded_scoring(scoring_text: str, example_text: str) -> str:
    """「優先する条件への当てはまり」を足した scoring.md の中身。"""
    lines, example = scoring_text.splitlines(), example_text.splitlines()
    old = strategy.parse_points(scoring_text) in OLD_TABLES
    out = _with_example(lines, example) if old else _with_row(lines, example)
    return "\n".join(out).rstrip("\n") + "\n"


def _can_offer(
    conn: sqlite3.Connection, home: Path, strategy_dir: Path, key: str, now: datetime | None
) -> bool:
    """改善案を出してよいか（決めていない案・確定していない変更がなく、前に決めていない）。"""
    if not strategy_dir.is_dir():
        return False
    strategy.ensure_baseline(conn, home, now)
    if proposals.pending(conn) or proposals.decided(conn, key):
        return False
    # 確定していない変更がある間は、出さない
    return not strategy.strategy_changes(conn, home, strategy_dir)


def offer_scoring(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    example_dir: Path,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """採点に優先する条件の行がなければ、改善案を出す。出さなければ None。"""
    if not _can_offer(conn, home, strategy_dir, SCORING_KEY, now):
        return None
    targeting = (strategy_dir / "targeting.md").read_text(encoding="utf-8")
    scoring = (strategy_dir / "scoring.md").read_text(encoding="utf-8")
    if not has_priority_items(targeting) or has_priority_row(scoring):
        return None
    example = (example_dir / "scoring.md").read_text(encoding="utf-8")
    new = upgraded_scoring(scoring, example)
    if not has_priority_row(new):
        return None
    return proposals.propose_files(
        conn, home, {"scoring.md": new}, SCORING_NOTE, upgrade_key=SCORING_KEY, now=now
    )


def offer_points(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    example_dir: Path,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """配点が、優先する条件の行がある前の見本のままなら、今の見本の配点と基準を改善案に出す。

    書き足した判定の基準とほかの見出しは残す。配点を書き換えてあれば出さない。
    """
    if not _can_offer(conn, home, strategy_dir, POINTS_KEY, now):
        return None
    scoring = (strategy_dir / "scoring.md").read_text(encoding="utf-8")
    points = strategy.parse_points(scoring)
    if points not in PRIORITY_TABLES:
        return None
    example = (example_dir / "scoring.md").read_text(encoding="utf-8")
    if points == strategy.parse_points(example):
        return None
    lines = _with_example(scoring.splitlines(), example.splitlines())
    new = "\n".join(lines).rstrip("\n") + "\n"
    return proposals.propose_files(
        conn, home, {"scoring.md": new}, POINTS_NOTE, upgrade_key=POINTS_KEY, now=now
    )


def offer_on_startup(conn: sqlite3.Connection, paths: Paths) -> None:
    """管理画面の起動のときに1回だけ呼ぶ。失敗しても、起動は止めない。"""
    if paths.is_demo:
        return  # デモの DB は、本番と同じ profile/ を使う。デモから改善案は出さない
    example = paths.profile_example / "strategy"
    # 前から順に確かめ、1つ出したら、あとは次の起動で
    for key, offer in ((SCORING_KEY, offer_scoring), (POINTS_KEY, offer_points)):
        try:
            if offer(conn, paths.profile, paths.strategy, example, system_clock()) is not None:
                return
        except Exception as e:
            # 記録するのは理由の種類だけ（営業の設定の中身は書かない）
            reason = e.code if isinstance(e, SalesAIError) else type(e).__name__
            with contextlib.suppress(sqlite3.Error):
                audit(conn, "system", "strategy.upgrade_failed", key, reason)
