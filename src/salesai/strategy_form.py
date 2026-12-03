"""「営業の設定」の画面（FR-18、開発ドキュメント 3.9、T-27）。

営業ロジックのファイル（profile/strategy/*.md）の見出しごとに欄を作り、画面で保存すると
ファイルを書き換えて検査し、版として確定する。AI が直した内容も、そのまま画面に出る。
箇条書きの欄は「- 」の行だけを編集し、説明の文やコメントはそのまま残す。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from salesai import strategy
from salesai.errors import ValidationError

PREFECTURES = (
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県",
    "茨城県", "栃木県", "群馬県", "埼玉県", "千葉県", "東京都", "神奈川県",
    "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県", "岐阜県",
    "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県",
    "奈良県", "和歌山県", "鳥取県", "島根県", "岡山県", "広島県", "山口県",
    "徳島県", "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県",
    "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
)  # fmt: skip


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    file: str
    heading: str
    #: text（文章）/ items（箇条書き）/ regions / limits / cap / instagram
    kind: str
    help: str


FIELDS: tuple[Field, ...] = (
    Field("business", "自社の事業内容", "messaging.md", "自社の事業内容", "text",
          "どんな会社で、何をしているか。文面の自己紹介に使います"),
    Field("services", "提供サービス", "messaging.md", "提供サービス", "items",
          "名前・内容・価格・強みを1行に1つ。文面で案内するサービスです"),
    Field("results", "使える実績", "messaging.md", "使える実績", "items",
          "文面に使ってよい実績を1行に1つ。書いた実績だけを使い、書いていない成果は書きません"),
    Field("categories", "区分", "targeting.md", "区分", "categories",
          "リストを分ける呼び名を1行に1つ（例：地域の工務店、リフォーム会社）。"
          "AI はこの区分ごとに相手を探し、リストでは区分で絞り込めます"),
    Field("regions", "地域（都道府県）", "targeting.md", "地域", "regions",
          "選ぶと、所在地を確かめられた相手だけを集めます。選ばなければ全国"),
    Field("want", "優先する条件", "targeting.md", "優先条件", "items",
          "当てはまるほど優先する条件を1行に1つ"),
    Field("exclude", "除外する条件", "targeting.md", "除外条件", "items",
          "集めない相手の条件を1行に1つ"),
    Field("instagram", "Instagram", "targeting.md", "Instagram", "instagram",
          "相手のサイトからリンクされた Instagram で確かめます（Instagram にはログインせず、"
          "自動で読み込みもしません）"),
    Field("references", "参考アカウント", "references.md", "参考アカウント", "items",
          "似た事業者を探す手本にする Instagram のプロフィール URL を1行に1つ。"
          "決まっていなければ空のままでかまいません"),
    Field("sources", "探す場所", "targeting.md", "探す場所", "items",
          "業界の名簿・ポータルサイト・検索の言葉など、相手が載っている場所を1行に1つ。"
          "AI はここから先に探します"),
    Field("signals", "今声をかけたい合図", "targeting.md", "シグナル", "items",
          "開業・移転・求人・新しいサービスなど、今まさに必要としていそうな合図を1行に1つ"),
    Field("cutoffs", "足切り", "targeting.md", "足切り", "items",
          "検索結果の見出しだけで外す相手（大手チェーン・求人サイト・まとめサイトなど）を1行に1つ"),
    Field("appeal", "訴求の軸と次の一歩", "messaging.md", "訴求の軸", "items",
          "文面で伝えることと、提案する次の一歩（面談・資料送付など）を1行に1つ"),
    Field("subject", "件名の方針", "messaging.md", "件名の方針", "items", "件名の決まりを1行に1つ"),
    Field("style", "言葉づかい", "messaging.md", "文体", "items", "文体の決まりを1行に1つ"),
    Field("limits", "件名・本文の長さ", "messaging.md", "文字数", "limits",
          "件名と本文の文字数の上限（署名と固定フッターは含めない）"),
    Field("cap", "1日に調べる上限", "targeting.md", "毎日の収集", "cap",
          "1日に登録する候補の上限。送れる枠に届くまで、この数まで調べます"),
)  # fmt: skip

_ITEM_RE = re.compile(r"^\s*[-*]\s+(.*)$")
_PLACEHOLDER = re.compile(r"^（ここに")
_CAP_LINE_RE = re.compile(r"^\s*[-*]\s*調べる上限.*$", re.MULTILINE)


def _split(text: str) -> tuple[str, list[tuple[str, str]], str]:
    """(最初の見出しの前, [(見出し, 本文)…]) に分ける。"""
    matches = list(strategy._HEADING_RE.finditer(text))
    if not matches:
        return text, [], ""
    head = text[: matches[0].start()]
    parts = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        parts.append((m.group(1), text[m.end() : end]))
    return head, parts, ""


def get_section(text: str, heading: str) -> str | None:
    return strategy._sections(text).get(heading)


def set_section(text: str, heading: str, body: str) -> str:
    """見出しの本文を差し替える。見出しがなければ最後に足す。"""
    head, parts, _ = _split(text)
    body = "\n" + body.strip("\n") + "\n\n"
    out = [head]
    found = False
    for h, b in parts:
        if h == heading and not found:
            out.append(f"## {h}{body}")
            found = True
        else:
            out.append(f"## {h}{b}")
    if not found:
        if out and not out[-1].endswith("\n\n"):
            out[-1] = out[-1].rstrip("\n") + "\n\n"
        out.append(f"## {heading}{body}")
    return "".join(out).rstrip("\n") + "\n"


def items_of(body: str) -> list[str]:
    return [m.group(1).strip() for line in body.splitlines() if (m := _ITEM_RE.match(line))]


def with_items(body: str, items: list[str]) -> str:
    """箇条書きの行だけを差し替える（説明の文やコメントは残す）。"""
    lines = body.strip("\n").splitlines()
    keep: list[str] = []
    in_comment = False
    for line in lines:
        if "<!--" in line:
            in_comment = True
        if in_comment or not _ITEM_RE.match(line):
            keep.append(line)
        if "-->" in line:
            in_comment = False
    intro = "\n".join(keep).strip("\n")
    bullets = "\n".join(f"- {i}" for i in items)
    return f"{intro}\n\n{bullets}" if intro else bullets


def category_rows(labels: list[str], current: dict[str, str]) -> list[tuple[str, str]]:
    """画面で書いた呼び名に、内部の名前（英字）を付ける。

    今ある区分と同じ呼び名なら、その名前を残す（登録済みのリードの区分が変わらないように）。
    一部だけ書き換えたときは、書き換えた行が、消えた区分の名前を上から順に引き継ぐ
    （呼び名を直しただけとみなす）。全部を書き換えたときは、新しい区分として c1・c2… を付ける。
    「名前: 呼び名」と書いた行は、その名前を使う。
    """
    by_label = {v: k for k, v in current.items()}
    rows: list[tuple[str | None, str]] = []
    for label in dict.fromkeys(labels):
        name, sep, rest = label.partition(":")
        if not sep:
            name, sep, rest = label.partition("：")
        if sep and re.fullmatch(r"[a-z][a-z0-9_]{0,30}", name.strip()) and rest.strip():
            rows.append((name.strip(), rest.strip()))
        else:
            rows.append((by_label.get(label), label))
    used = {k for k, _ in rows if k}
    edited = any(k in current for k, _ in rows if k)
    spare = [k for k in current if k not in used and k != "unset"] if edited else []
    out: list[tuple[str, str]] = []
    n = 0
    for slug, label in rows:
        if slug is None and spare:
            slug = spare.pop(0)
        if slug is None:
            n += 1
            while f"c{n}" in used:
                n += 1
            slug = f"c{n}"
        used.add(slug)
        out.append((slug, label))
    return out


def categories_are_example(strategy_dir: Path, example_dir: Path) -> bool:
    """区分が、見本（profile.example）のままか。"""
    try:
        mine = strategy.parse_categories(
            (strategy_dir / "targeting.md").read_text(encoding="utf-8")
        )
        example = strategy.parse_categories(
            (example_dir / "targeting.md").read_text(encoding="utf-8")
        )
    except OSError:
        return False
    return bool(mine) and mine == example


def is_blank(kind: str, value: object) -> bool:
    if kind in ("items", "categories"):
        assert isinstance(value, list)  # noqa: S101
        return not value or all(_PLACEHOLDER.match(v) for v in value)
    if kind == "text":
        return not str(value).strip() or bool(_PLACEHOLDER.match(str(value).strip()))
    return False


def read(strategy_dir: Path) -> dict[str, object]:
    """画面に出す値。"""
    texts = {f: (strategy_dir / f).read_text(encoding="utf-8") for f in {x.file for x in FIELDS}}
    out: dict[str, object] = {}
    for f in FIELDS:
        body = get_section(texts[f.file], f.heading) or ""
        if f.kind == "text":
            out[f.key] = body.strip()
        elif f.kind == "items":
            out[f.key] = items_of(re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL))
        elif f.kind == "categories":
            # 画面には呼び名だけを出す（内部の英字の名前は見せない）
            out[f.key] = list(strategy.parse_categories(texts[f.file]).values())
        elif f.kind == "regions":
            out[f.key] = list(strategy.parse_regions(texts[f.file]))
        elif f.kind == "limits":
            lim = strategy.parse_limits(texts[f.file])
            out[f.key] = {
                "subject": lim.subject_max if lim else 40,
                "body": lim.body_max if lim else 500,
            }
        elif f.kind == "instagram":
            out[f.key] = strategy.parse_instagram(texts[f.file]) or "any"
        elif f.kind == "cap":
            out[f.key] = (
                strategy.parse_daily_target(texts[f.file]) or strategy.DEFAULT_DAILY_TARGET
            ).max_candidates
    return out


NO_REFERENCES = "（まだ決めていない）"
#: 空のままでもよい欄（AI との会話や改善で、あとから決める）
OPTIONAL = frozenset({"references", "sources", "signals", "cutoffs"})


def blanks(values: dict[str, object]) -> list[str]:
    """まだ書かれていない欄の名前（空でもよい欄は除く）。"""
    return [
        f.label for f in FIELDS if f.key not in OPTIONAL and is_blank(f.kind, values.get(f.key, ""))
    ]


def _int(raw: str, label: str, low: int, high: int) -> int:
    try:
        n = int(str(raw).strip())
    except ValueError as e:
        raise ValidationError("invalid_number", f"{label}は数字で入れてください") from e
    if not low <= n <= high:
        raise ValidationError("invalid_number", f"{label}は {low}〜{high} の範囲で入れてください")
    return n


def apply(strategy_dir: Path, form: dict[str, str | list[str]]) -> dict[str, str]:
    """画面の入力をファイルの中身に反映した結果（{ファイル名: 中身}）を返す（まだ書かない）。"""
    texts = {f: (strategy_dir / f).read_text(encoding="utf-8") for f in {x.file for x in FIELDS}}
    for f in FIELDS:
        raw = form.get(f.key)
        if f.kind == "text":
            text = str(raw or "").strip()
            if text or get_section(texts[f.file], f.heading) is not None:
                texts[f.file] = set_section(texts[f.file], f.heading, text or "（ここに書く）")
        elif f.kind == "items":
            lines = [ln.strip().lstrip("-・*").strip() for ln in str(raw or "").splitlines()]
            items = [ln for ln in lines if ln]
            current = get_section(texts[f.file], f.heading)
            if current is None and not items:
                continue  # 前からある設定に、空の見出しを足さない
            if f.key == "references" and not items:
                items = [NO_REFERENCES]  # 見出しは空にできないので、未定と書いておく
            texts[f.file] = set_section(texts[f.file], f.heading, with_items(current or "", items))
        elif f.kind == "categories":
            labels = [ln.strip().lstrip("-・*").strip() for ln in str(raw or "").splitlines()]
            existing = strategy.parse_categories(texts[f.file])
            rows = category_rows([x for x in labels if x], existing)
            body = get_section(texts[f.file], f.heading) or ""
            texts[f.file] = set_section(
                texts[f.file], f.heading, with_items(body, [f"{k}: {v}" for k, v in rows])
            )
        elif f.kind == "instagram":
            rule = str(raw or "")
            if not rule and get_section(texts[f.file], f.heading) is None:
                continue
            if rule not in strategy.INSTAGRAM_LABELS:
                rule = "any"
            body = with_items(
                get_section(texts[f.file], f.heading) or "",
                [f"Instagram: {strategy.INSTAGRAM_LABELS[rule]}"],
            )
            texts[f.file] = set_section(texts[f.file], f.heading, body)
        elif f.kind == "regions":
            chosen = raw if isinstance(raw, list) else ([raw] if raw else [])
            prefs = [p for p in PREFECTURES if p in chosen]
            body = f"- 対象の都道府県: {'、'.join(prefs)}" if prefs else "- 全国"
            texts[f.file] = set_section(texts[f.file], f.heading, body)
        elif f.kind == "limits":
            subject = _int(str(form.get("limits_subject", "")), "件名の文字数", 5, 200)
            body_max = _int(str(form.get("limits_body", "")), "本文の文字数", 50, 5000)
            body = (
                f"- 件名: {subject} 文字以内\n"
                f"- 本文: {body_max} 文字以内（署名と固定フッターは含めない）"
            )
            texts[f.file] = set_section(texts[f.file], f.heading, body)
        elif f.kind == "cap":
            cap = _int(str(raw or ""), "1日に調べる上限", 1, 1000)
            body = get_section(texts[f.file], f.heading) or ""
            line = (
                f"- 調べる上限: {cap} 件"
                "（1日に登録する候補の上限。送信対象にならなかった候補も数える）"
            )
            if _CAP_LINE_RE.search(body):
                body = _CAP_LINE_RE.sub(line, body, count=1)
            else:
                body = body.rstrip("\n") + "\n" + line
            texts[f.file] = set_section(texts[f.file], f.heading, body)
    return texts


def save(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    form: dict[str, str | list[str]],
    now: datetime | None = None,
    actor: str = "user",
) -> int | None:
    """画面の入力を保存して、営業ロジックの新しい版として確定する。変わらなければ None。

    検査に通らなければ、ファイルを元に戻して ValidationError。
    """
    strategy._ensure_clean(conn, home, strategy_dir)
    new = apply(strategy_dir, form)
    old = {name: (strategy_dir / name).read_text(encoding="utf-8") for name in new}
    for name, text in new.items():
        (strategy_dir / name).write_text(text, encoding="utf-8")
    if not strategy.strategy_changes(conn, home, strategy_dir):
        return None
    try:
        return strategy.commit(
            conn, home, strategy_dir, "営業の設定を保存（管理画面）", now=now, actor=actor
        )
    except Exception:
        for name, text in old.items():
            (strategy_dir / name).write_text(text, encoding="utf-8")
        raise
