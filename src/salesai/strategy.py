"""営業ロジック（strategy/）の検査と版管理（開発ドキュメント 3.9、FR-10）。

AI が編集してよいのは strategy/ だけ。commit は形式の検査に通り、かつ strategy/ 以外に
差分がないときだけ新バージョンを確定する（T-11、NFR-04）。
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from salesai import settings
from salesai.clock import iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, StateError, ValidationError

TARGETING_HEADINGS = ("区分", "地域", "除外条件")
_CATEGORY_LINE_RE = re.compile(r"^\s*[-*]\s*`?([^`:：\s]+)`?\s*[:：]\s*(.+?)\s*$", re.MULTILINE)
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
MESSAGING_HEADINGS = ("提供サービス", "使える実績", "訴求の軸", "件名の方針", "文字数", "文体")
SCORING_HEADINGS = ("配点", "判定の基準")
REFERENCES_HEADINGS = ("参考アカウント", "共通する特徴", "探す事業者の例", "重視すること")
_POINT_RE = re.compile(r"^\s*[-*]\s*(.+?)\s*[:：]\s*(\d+)\s*(点)?\s*$", re.MULTILINE)
TEMPLATE_FIELDS = frozenset(
    {
        "company",
        "industry",
        "region",
        "memo",
        "sender_name",
        "sender_company",
        "owner_name",
        "business",
    }
)
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^}]*?)\s*\}\}")
_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Limits:
    subject_max: int
    body_max: int


def _sections(text: str) -> dict[str, str]:
    """「## 見出し」ごとに本文を切り出す。"""
    out: dict[str, str] = {}
    matches = list(_HEADING_RE.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out[m.group(1)] = text[m.end() : end]
    return out


@dataclass(frozen=True)
class DailyTarget:
    """毎日の収集の決まり（targeting.md の「## 毎日の収集」）。

    集める件数の目標は、送信の設定（送れる枠）から決まる（`salesai lead today`）。
    ここで決めるのは、1日に調べる候補の上限（AI の利用量を使い切らないため）だけ。
    """

    #: 1日に登録する候補の上限（送信対象にならなかった候補も数える）
    max_candidates: int


#: 「## 毎日の収集」がないときの決まり
DEFAULT_DAILY_TARGET = DailyTarget(max_candidates=150)
_CAP_RE = re.compile(r"^\s*[-*]\s*調べる上限\s*[:：]\s*(\d+)", re.MULTILINE)


def parse_daily_target(targeting_text: str) -> DailyTarget | None:
    """targeting.md の「## 毎日の収集」から調べる上限を読む。

    見出しがなければ既定値、読めなければ None。
    """
    sections = _sections(targeting_text)
    if "毎日の収集" not in sections:
        return DEFAULT_DAILY_TARGET
    cap = _CAP_RE.search(sections["毎日の収集"])
    if not cap:
        return None
    return DailyTarget(int(cap.group(1)))


def load_daily_target(strategy_dir: Path) -> DailyTarget:
    path = strategy_dir / "targeting.md"
    found = parse_daily_target(path.read_text(encoding="utf-8")) if path.is_file() else None
    return found or DEFAULT_DAILY_TARGET


def parse_limits(messaging_text: str) -> Limits | None:
    sec = _sections(messaging_text).get("文字数", "")
    subj = re.search(r"件名[^\d\n]*(\d+)", sec)
    body = re.search(r"本文[^\d\n]*(\d+)", sec)
    if not subj or not body:
        return None
    return Limits(int(subj.group(1)), int(body.group(1)))


_REGION_LINE_RE = re.compile(r"^\s*[-*]\s*対象の都道府県\s*[:：]\s*(.+)$", re.MULTILINE)
_PREF_RE = re.compile(r"^.{1,3}[都道府県]$")


def parse_regions(targeting_text: str) -> tuple[str, ...]:
    """targeting.md の「## 地域」の「- 対象の都道府県: 東京都、神奈川県」を読む。

    書かれていなければ空（地域の制限なし）。
    """
    text = re.sub(r"<!--.*?-->", "", targeting_text, flags=re.DOTALL)  # 書き方の例は読まない
    m = _REGION_LINE_RE.search(_sections(text).get("地域", ""))
    if not m:
        return ()
    names = re.split(r"[、,，・/／\s]+", m.group(1).strip())
    return tuple(dict.fromkeys(n for n in names if n))


def regions(strategy_dir: Path) -> tuple[str, ...]:
    """プロファイルで決めた対象の都道府県。決めていなければ空（制限なし）。"""
    path = strategy_dir / "targeting.md"
    return parse_regions(path.read_text(encoding="utf-8")) if path.is_file() else ()


def parse_categories(targeting_text: str) -> dict[str, str]:
    """targeting.md の「## 区分」から {名前: 表示名} を取り出す（書いた順）。"""
    sec = _sections(targeting_text).get("区分", "")
    return {m.group(1): m.group(2) for m in _CATEGORY_LINE_RE.finditer(sec)}


def categories(strategy_dir: Path) -> dict[str, str]:
    """プロファイルで決めた区分。読めなければ見本の区分を使う。"unset"（未分類）は必ず含む。"""
    from salesai.leads import CATEGORIES

    path = strategy_dir / "targeting.md"
    found = parse_categories(path.read_text(encoding="utf-8")) if path.is_file() else {}
    valid = {k: v for k, v in found.items() if _SLUG_RE.match(k) and k != "unset"}
    return {**(valid or {k: v for k, v in CATEGORIES.items() if k != "unset"}), "unset": "未分類"}


def parse_points(scoring_text: str) -> dict[str, int]:
    """scoring.md の「## 配点」から {項目: 点数} を取り出す。"""
    sec = _sections(scoring_text).get("配点", "")
    return {m.group(1): int(m.group(2)) for m in _POINT_RE.finditer(sec)}


def reference_accounts(strategy_dir: Path) -> list[str]:
    path = strategy_dir / "references.md"
    if not path.is_file():
        return []
    from salesai.leads import normalize_instagram

    sec = _sections(path.read_text(encoding="utf-8")).get("参考アカウント", "")
    found = [normalize_instagram(u) for u in re.findall(r"https?://\S+", sec)]
    return [u for u in found if u]


def validate_dir(strategy_dir: Path) -> list[str]:
    """形式の誤りを列挙する。空なら合格。"""
    errors: list[str] = []
    targeting = strategy_dir / "targeting.md"
    messaging = strategy_dir / "messaging.md"
    scoring = strategy_dir / "scoring.md"
    references = strategy_dir / "references.md"
    for path, headings in (
        (targeting, TARGETING_HEADINGS),
        (messaging, MESSAGING_HEADINGS),
        (scoring, SCORING_HEADINGS),
        (references, REFERENCES_HEADINGS),
    ):
        if not path.is_file():
            errors.append(f"{path.name} がありません")
            continue
        found = _sections(path.read_text(encoding="utf-8"))
        for h in headings:
            if h not in found:
                errors.append(f"{path.name} に「## {h}」の見出しがありません")
            elif not found[h].strip():
                errors.append(f"{path.name} の「## {h}」が空です")
    if messaging.is_file():
        limits = parse_limits(messaging.read_text(encoding="utf-8"))
        if limits is None:
            errors.append(
                "messaging.md の「## 文字数」に、件名と本文の上限を数値で書いてください"
                "（例: 「- 件名: 40 文字以内」「- 本文: 500 文字以内」）"
            )
        elif limits.subject_max <= 0 or limits.body_max <= 0:
            errors.append("messaging.md の文字数は 1 以上にしてください")
    if targeting.is_file():
        if parse_daily_target(targeting.read_text(encoding="utf-8")) is None:
            errors.append(
                "targeting.md の「## 毎日の収集」に、調べる上限を数値で書いてください"
                "（例: 「- 調べる上限: 150 件」）"
            )
        cats = parse_categories(targeting.read_text(encoding="utf-8"))
        if not cats:
            errors.append(
                "targeting.md の「## 区分」に「- 名前: 表示名」の形で区分を1つ以上書いてください"
            )
        for pref in parse_regions(targeting.read_text(encoding="utf-8")):
            if not _PREF_RE.match(pref):
                errors.append(
                    f"targeting.md の「対象の都道府県」の「{pref}」は都道府県の名前ではありません"
                    "（例: 「- 対象の都道府県: 東京都、神奈川県」）"
                )
        for name in cats:
            if not _SLUG_RE.match(name) or name == "unset":
                errors.append(
                    f"targeting.md の区分の名前「{name}」は使えません"
                    "（英小文字・数字・_ だけで、unset 以外）"
                )
    if scoring.is_file():
        points = parse_points(scoring.read_text(encoding="utf-8"))
        if not points:
            errors.append("scoring.md の「## 配点」に「- 項目: 点数」の形で配点を書いてください")
        elif sum(points.values()) != 100:
            errors.append(
                f"scoring.md の配点の合計が {sum(points.values())} 点です。100 点にしてください"
            )
    if references.is_file():
        from salesai.leads import normalize_instagram

        sec = _sections(references.read_text(encoding="utf-8")).get("参考アカウント", "")
        urls = re.findall(r"https?://\S+", sec)
        if not urls:
            errors.append(
                "references.md の「## 参考アカウント」に Instagram の URL を1つ以上書いてください"
            )
        for u in urls:
            if normalize_instagram(u) is None:
                errors.append(
                    f"references.md の {u} は Instagram のプロフィール URL ではありません"
                )
    templates = strategy_dir / "templates"
    if not templates.is_dir() or not list(templates.glob("*.md")):
        errors.append("templates/ に文面の型（*.md）が1つ以上必要です")
    else:
        for t in sorted(templates.glob("*.md")):
            for name in _PLACEHOLDER_RE.findall(t.read_text(encoding="utf-8")):
                if name not in TEMPLATE_FIELDS:
                    errors.append(
                        f"templates/{t.name} の差し込み項目 {{{{{name}}}}} は使えません"
                        f"（使える項目: {', '.join(sorted(TEMPLATE_FIELDS))}）"
                    )
    return errors


def load_limits(strategy_dir: Path) -> Limits:
    path = strategy_dir / "messaging.md"
    limits = parse_limits(path.read_text(encoding="utf-8")) if path.is_file() else None
    if limits is None:
        raise StateError(
            "strategy_invalid",
            "営業ロジックの文字数が読めません",
            hint="salesai strategy validate で直す場所を確認してください",
        )
    return limits


# ---- git ------------------------------------------------------------------------------


def _git(home: Path, *args: str) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(home), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    except FileNotFoundError as e:
        raise StateError(
            "git_missing", "git が見つかりません", hint="git を導入してください"
        ) from e
    if res.returncode != 0:
        raise StateError("git_failed", f"git {' '.join(args)} が失敗しました: {res.stderr.strip()}")
    return res.stdout


def changed_paths(home: Path) -> list[str]:
    """作業ツリーで変更・追加・削除されたパス（リポジトリ直下からの相対、/ 区切り）。"""
    out = _git(home, "status", "--porcelain", "-z", "--untracked-files=all")
    entries = out.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in status or "C" in status:
            paths.append(entries[i])  # 名前変更の元
            i += 1
    return paths


def ensure_profile(profile: Path, example: Path) -> bool:
    """プロファイルがなければ、汎用の見本（profile.example/）から作り、git で版管理を始める。

    作ったときは True を返す。営業ロジックの版管理は、コードのリポジトリとは別の、
    このプロファイルの git で行う（利用者ごとの内容をコードのリポジトリに入れないため）。
    """
    import shutil

    created = False
    if not (profile / "strategy").is_dir():
        if not (example / "strategy").is_dir():
            raise StateError(
                "no_profile",
                "プロファイル（営業ロジック）がありません",
                hint=f"{example} が見つかりません。リポジトリを取得し直してください",
            )
        shutil.copytree(example, profile, dirs_exist_ok=True)
        created = True
    if not (profile / ".git").exists():
        _git(profile, "init", "-q")
        _git(profile, "config", "user.name", "salesai")
        _git(profile, "config", "user.email", "salesai@localhost")
        _git(profile, "config", "commit.gpgsign", "false")
        _git(profile, "add", "--all")
        _git(profile, "commit", "-q", "-m", "プロファイルを作成", "--allow-empty")
        created = True
    return created


def code_changes(code_home: Path | None) -> list[str]:
    """コードのリポジトリで変更されたファイル（営業ロジックの確定では、変更があれば断る）。"""
    if code_home is None or not (code_home / ".git").exists():
        return []
    return changed_paths(code_home)


def _strategy_rel(home: Path, strategy_dir: Path) -> str:
    return strategy_dir.resolve().relative_to(home.resolve()).as_posix().rstrip("/") + "/"


def current_version(conn: sqlite3.Connection) -> int:
    return int(settings.get(conn, "strategy_version") or 0)


def list_versions(conn: sqlite3.Connection) -> list[dict[str, object]]:
    return [dict(r) for r in conn.execute("SELECT * FROM strategy_versions ORDER BY version")]


def ensure_baseline(conn: sqlite3.Connection, home: Path, now: datetime | None = None) -> int:
    """バージョンが1つもなければ、今の strategy/ をバージョン1として記録する。"""
    if conn.execute("SELECT 1 FROM strategy_versions LIMIT 1").fetchone():
        return current_version(conn)
    try:
        head = _git(home, "rev-parse", "HEAD").strip()
    except StateError:
        head = ""
    conn.execute(
        "INSERT INTO strategy_versions(version, git_commit, note, created_at) VALUES (1, ?, ?, ?)",
        (head, "初期の営業ロジック", iso(now or system_clock())),
    )
    settings.set_value(conn, "strategy_version", "1", actor="system")
    return 1


def commit(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    note: str,
    now: datetime | None = None,
    actor: str = "ai",
    code_home: Path | None = None,
) -> int:
    """strategy/ の変更を新バージョンとして確定する。"""
    if not note.strip():
        raise ValidationError("note_required", "変更内容の説明（--note）を書いてください")
    errors = validate_dir(strategy_dir)
    if errors:
        raise ValidationError(
            "strategy_invalid",
            "営業ロジックの形式が不正です",
            hint=" / ".join(errors),
            details=errors,
        )
    prefix = _strategy_rel(home, strategy_dir)
    changed = changed_paths(home)
    outside = [p for p in changed if not p.startswith(prefix)]
    outside += [f"（コード）{p}" for p in code_changes(code_home)]
    if outside:
        raise StateError(
            "changes_outside_strategy",
            "strategy/ 以外に変更があるため確定できません",
            hint="営業ロジックの改善では strategy/ 以外を変更しないでください。"
            f"変更されたファイル: {', '.join(outside)}",
            details=outside,
        )
    if not changed:
        raise StateError("no_changes", "strategy/ に変更がありません")
    ensure_baseline(conn, home, now)
    version = (
        int(conn.execute("SELECT COALESCE(MAX(version), 0) FROM strategy_versions").fetchone()[0])
        + 1
    )
    _git(home, "add", "--all", "--", prefix)
    _git(home, "commit", "-m", f"strategy: v{version} {note.strip()}", "--", prefix)
    head = _git(home, "rev-parse", "HEAD").strip()
    conn.execute(
        "INSERT INTO strategy_versions(version, git_commit, note, created_at) VALUES (?, ?, ?, ?)",
        (version, head, note.strip(), iso(now or system_clock())),
    )
    settings.set_value(conn, "strategy_version", str(version), actor=actor)
    audit(conn, actor, "strategy.commit", f"v{version}", note.strip(), now=now)
    return version


# ---- 文面の型（管理画面から登録・編集する） ----------------------------------------------

#: 型の名前・使う相手・本文の上限
TEMPLATE_NAME_MAX = 30
TEMPLATE_TARGET_MAX = 100
TEMPLATE_BODY_MAX = 5000
_TEMPLATE_HEAD_RE = re.compile(r"^#\s*型\s*[:：]\s*(.+?)\s*$")
_TEMPLATE_TARGET_RE = re.compile(r"^使う相手\s*[:：]\s*(.*?)\s*$")
_TEMPLATE_FILE_RE = re.compile(r"^[a-z0-9_-]{1,40}\.md$")


@dataclass(frozen=True)
class Template:
    """文面の型（templates/*.md）。AI はこれに沿って、1社ずつ書き分ける。"""

    file: str
    name: str
    #: どんな相手に使うか（空ならすべての相手）
    target: str
    body: str


def parse_template(file: str, text: str) -> Template:
    """「# 型: 名前」「使う相手: …」の行を読み、残りを本文とする。"""
    lines = text.replace("\r\n", "\n").split("\n")
    name, target = file.removesuffix(".md"), ""
    i = 0
    if lines and (m := _TEMPLATE_HEAD_RE.match(lines[0])):
        name, i = m.group(1), 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and (m := _TEMPLATE_TARGET_RE.match(lines[i])):
        target, i = m.group(1), i + 1
    return Template(file=file, name=name, target=target, body="\n".join(lines[i:]).strip())


def render_template(name: str, target: str, body: str) -> str:
    head = f"# 型: {name}\n"
    if target:
        head += f"使う相手: {target}\n"
    return f"{head}\n{body.strip()}\n"


def list_templates(strategy_dir: Path) -> list[Template]:
    folder = strategy_dir / "templates"
    if not folder.is_dir():
        return []
    return [
        parse_template(p.name, p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.md"))
    ]


def _template_problems(name: str, target: str, body: str) -> list[str]:
    problems = []
    if not name.strip() or "\n" in name or len(name) > TEMPLATE_NAME_MAX:
        problems.append(f"型の名前を、1行・{TEMPLATE_NAME_MAX}文字以内で入れてください")
    if "\n" in target or len(target) > TEMPLATE_TARGET_MAX:
        problems.append(f"使う相手は、1行・{TEMPLATE_TARGET_MAX}文字以内にしてください")
    if not body.strip():
        problems.append("本文の型を入れてください")
    elif len(body) > TEMPLATE_BODY_MAX:
        problems.append(f"本文の型は {TEMPLATE_BODY_MAX} 文字以内にしてください")
    bad = sorted({n for n in _PLACEHOLDER_RE.findall(body) if n not in TEMPLATE_FIELDS})
    if bad:
        problems.append(
            f"差し込み項目 {', '.join('{{' + b + '}}' for b in bad)} は使えません"
            f"（使える項目: {', '.join(sorted(TEMPLATE_FIELDS))}）"
        )
    return problems


def _ensure_clean(home: Path) -> None:
    """確定していない営業ロジックの変更があれば断る（人の保存に、AI の途中の変更を混ぜない）。"""
    if changed_paths(home):
        raise StateError(
            "strategy_uncommitted",
            "まだ確定していない営業ロジックの変更があります",
            hint="AI に「営業ロジックの変更を確定して」か「変更を取り消して」と頼んでから、"
            "もう一度保存してください",
        )


def save_template(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    *,
    file: str | None,
    name: str,
    target: str,
    body: str,
    now: datetime | None = None,
    actor: str = "user",
) -> tuple[str, int | None]:
    """文面の型を追加・更新し、営業ロジックの新しい版として確定する。

    (ファイル名, 版の番号) を返す。中身が変わらなければ版は増えず、番号は None。
    """
    name, target = name.strip(), target.strip()
    problems = _template_problems(name, target, body)
    if problems:
        raise ValidationError(
            "invalid_template", "文面の型を保存できません", hint=" / ".join(problems)
        )
    folder = strategy_dir / "templates"
    if file:
        if not _TEMPLATE_FILE_RE.match(file) or not (folder / file).is_file():
            raise NotFoundError("template_not_found", f"文面の型 {file} はありません")
    else:
        n = 2
        while (folder / f"type{n}.md").exists():
            n += 1
        file = f"type{n}.md"
    _ensure_clean(home)
    path = folder / file
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(render_template(name, target, body), encoding="utf-8")
    if not changed_paths(home):
        return file, None
    verb = "編集" if old is not None else "追加"
    try:
        version = commit(
            conn,
            home,
            strategy_dir,
            f"文面の型「{name}」を{verb}（管理画面）",
            now=now,
            actor=actor,
        )
    except Exception:
        if old is None:
            path.unlink()
        else:
            path.write_text(old, encoding="utf-8")
        raise
    return file, version


def delete_template(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    file: str,
    now: datetime | None = None,
    actor: str = "user",
) -> int:
    """文面の型を削除し、営業ロジックの新しい版として確定する。最後の1つは消せない。"""
    folder = strategy_dir / "templates"
    path = folder / file
    if not _TEMPLATE_FILE_RE.match(file) or not path.is_file():
        raise NotFoundError("template_not_found", f"文面の型 {file} はありません")
    if len(list(folder.glob("*.md"))) <= 1:
        raise StateError("last_template", "文面の型は1つ以上必要なので、最後の1つは消せません")
    _ensure_clean(home)
    old = path.read_text(encoding="utf-8")
    name = parse_template(file, old).name
    path.unlink()
    try:
        return commit(
            conn, home, strategy_dir, f"文面の型「{name}」を削除（管理画面）", now=now, actor=actor
        )
    except Exception:
        path.write_text(old, encoding="utf-8")
        raise


def rollback(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    version: int,
    now: datetime | None = None,
    actor: str = "ai",
    code_home: Path | None = None,
) -> int:
    """指定バージョンの strategy/ に戻す。以後の下書きと送信には戻した先の番号が付く（T-12）。"""
    row = conn.execute("SELECT * FROM strategy_versions WHERE version = ?", (version,)).fetchone()
    if row is None:
        raise NotFoundError("version_not_found", f"バージョン {version} はありません")
    if not row["git_commit"]:
        raise StateError("no_commit", f"バージョン {version} には git の記録がありません")
    prefix = _strategy_rel(home, strategy_dir)
    outside = [p for p in changed_paths(home) if not p.startswith(prefix)]
    outside += [f"（コード）{p}" for p in code_changes(code_home)]
    if outside:
        raise StateError(
            "changes_outside_strategy",
            "strategy/ 以外に変更があるため戻せません",
            hint=f"変更されたファイル: {', '.join(outside)}",
        )
    # 戻した先にないファイルが残らないよう、いったん消してから取り出す
    _git(home, "rm", "-r", "-q", "--ignore-unmatch", "--", prefix)
    _git(home, "checkout", row["git_commit"], "--", prefix)
    if changed_paths(home):
        _git(home, "add", "--all", "--", prefix)
        _git(home, "commit", "-m", f"strategy: rollback to v{version}", "--", prefix)
    settings.set_value(conn, "strategy_version", str(version), actor=actor)
    audit(conn, actor, "strategy.rollback", f"v{version}", now=now)
    return version
