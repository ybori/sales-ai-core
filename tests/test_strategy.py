"""営業ロジックの雛形と版管理（イシュー #13、#25）。T-11、T-12。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from salesai import accounts, drafts, sender, strategy
from salesai.errors import NotFoundError, StateError, ValidationError
from salesai.paths import Paths
from tests.conftest import FakeClock, add_lead, set_sender


def test_bundled_strategy_is_valid(home: Paths) -> None:
    assert strategy.validate_dir(home.strategy) == []
    limits = strategy.load_limits(home.strategy)
    assert (limits.subject_max, limits.body_max) == (40, 500)


def test_validate_reports_problems(home: Paths) -> None:
    (home.strategy / "targeting.md").write_text(
        "## 区分\n- 1bad: 名前が数字\n- unset: 予約語\n## 地域\n\n", encoding="utf-8"
    )
    (home.strategy / "messaging.md").write_text(
        "## 提供サービス\nx\n## 使える実績\nx\n## 訴求の軸\nx\n## 件名の方針\nx\n"
        "## 文字数\n短く\n## 文体\nx\n",
        encoding="utf-8",
    )
    (home.strategy / "templates" / "default.md").write_text("{{company}} {{password}}", "utf-8")
    errors = strategy.validate_dir(home.strategy)
    text = "\n".join(errors)
    assert "除外条件" in text and "「## 地域」が空" in text
    assert "「1bad」は使えません" in text and "「unset」は使えません" in text
    assert "数値" in text and "{{password}}" in text


def test_validate_missing_files(tmp_path: object) -> None:
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    errors = strategy.validate_dir(tmp_path)
    assert any("targeting.md" in e for e in errors) and any("templates" in e for e in errors)
    with pytest.raises(StateError):
        strategy.load_limits(tmp_path)


def test_zero_limits_rejected(home: Paths) -> None:
    p = home.strategy / "messaging.md"
    p.write_text(p.read_text("utf-8").replace("40 文字", "0 文字"), "utf-8")
    assert any("1 以上" in e for e in strategy.validate_dir(home.strategy))


def shorten_subject(home: Paths) -> None:
    p = home.strategy / "messaging.md"
    p.write_text(p.read_text("utf-8").replace("件名: 40", "件名: 25"), "utf-8")


def test_commit_creates_new_version(conn: sqlite3.Connection, home: Paths) -> None:
    assert strategy.current_version(conn) == 1
    shorten_subject(home)
    v = strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="件名を短く")
    assert v == 2 and strategy.current_version(conn) == 2
    assert strategy.load_limits(home.strategy).subject_max == 25
    versions = strategy.list_versions(conn)
    assert [x["version"] for x in versions] == [1, 2]
    # 版ごとの写しが残る（Git は使わない）
    assert (strategy.snapshot_dir(home.profile, 2) / "messaging.md").is_file()
    assert strategy.strategy_changes(conn, home.profile, home.strategy) == []
    assert not (home.profile / ".git").exists()


def test_t11_invalid_strategy_cannot_be_committed(conn: sqlite3.Connection, home: Paths) -> None:
    (home.strategy / "targeting.md").write_text("# 壊れた\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="壊す")
    assert strategy.current_version(conn) == 1


def test_t11_changes_outside_strategy_are_rejected(conn: sqlite3.Connection, home: Paths) -> None:
    shorten_subject(home)
    (home.home / "src_hack.py").write_text("HARD_MAX = 10000\n", encoding="utf-8")
    with pytest.raises(StateError) as e:
        strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="上限を上げる")
    assert e.value.code == "changes_outside_strategy" and "src_hack.py" in e.value.hint
    assert strategy.current_version(conn) == 1


def test_no_changes_and_note_required(conn: sqlite3.Connection, home: Paths) -> None:
    with pytest.raises(StateError):
        strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="何もしない")
    with pytest.raises(ValidationError):
        strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note=" ")


def test_rollback_restores_files(conn: sqlite3.Connection, home: Paths) -> None:
    shorten_subject(home)
    (home.strategy / "templates" / "short.md").write_text("{{company}}様\n", "utf-8")
    strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="v2")
    strategy.rollback(conn, home.profile, home.strategy, code_home=home.home, version=1)
    assert strategy.current_version(conn) == 1
    assert strategy.load_limits(home.strategy).subject_max == 40
    assert not (home.strategy / "templates" / "short.md").exists()
    assert strategy.strategy_changes(conn, home.profile, home.strategy) == []
    with pytest.raises(NotFoundError):
        strategy.rollback(conn, home.profile, home.strategy, code_home=home.home, version=99)


def test_rollback_refuses_outside_changes(conn: sqlite3.Connection, home: Paths) -> None:
    (home.home / "other.txt").write_text("x", "utf-8")
    with pytest.raises(StateError):
        strategy.rollback(conn, home.profile, home.strategy, code_home=home.home, version=1)


def test_t12_sends_after_rollback_carry_restored_version(
    conn: sqlite3.Connection, home: Paths, clock: FakeClock
) -> None:
    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="p",
        kind="smtp",
        host="127.0.0.1",
        port=1,
        security="plain",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    limits = strategy.Limits(40, 500)
    shorten_subject(home)
    strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="v2")
    lead = add_lead(conn, 1)
    d2 = drafts.put_draft(conn, {"lead_id": lead["id"], "subject": "s", "body": "b"}, limits)
    assert d2["strategy_version"] == 2
    strategy.rollback(conn, home.profile, home.strategy, code_home=home.home, version=1)
    lead = add_lead(conn, 2)
    d1 = drafts.put_draft(conn, {"lead_id": lead["id"], "subject": "s", "body": "b"}, limits)
    assert d1["strategy_version"] == 1
    drafts.approve(conn, d1["id"])
    sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    row = conn.execute(
        "SELECT strategy_version FROM sends WHERE draft_id = ?", (d1["id"],)
    ).fetchone()
    assert row["strategy_version"] == 1


def test_baseline_without_git(conn: sqlite3.Connection, tmp_path: object) -> None:
    from pathlib import Path

    from salesai import db

    assert isinstance(tmp_path, Path)
    c = db.open_db(tmp_path / "nogit.db")
    assert strategy.ensure_baseline(c, tmp_path / "missing") == 1
    assert strategy.ensure_baseline(c, tmp_path / "missing") == 1
    with pytest.raises(StateError):
        strategy.rollback(c, tmp_path, tmp_path / "strategy", 1)


def test_scoring_points_must_sum_to_100(home: Paths) -> None:
    p = home.strategy / "scoring.md"
    assert sum(strategy.parse_points(p.read_text("utf-8")).values()) == 100
    p.write_text(p.read_text("utf-8").replace("事業規模: 5", "事業規模: 10"), "utf-8")
    assert any("105 点" in e for e in strategy.validate_dir(home.strategy))
    p.write_text("## 配点\n書いていない\n## 判定の基準\nx\n", "utf-8")
    assert any("配点を書いてください" in e for e in strategy.validate_dir(home.strategy))


def test_reference_accounts(home: Paths) -> None:
    # 見本は「まだ決めていない」。参考アカウントがなくても検査に通る（AI との会話で決める）
    assert strategy.reference_accounts(home.strategy) == []
    assert strategy.validate_dir(home.strategy) == []
    p = home.strategy / "references.md"
    p.write_text(
        p.read_text("utf-8").replace(
            "- （まだ決めていない）", "- https://www.instagram.com/instagram/（手本）"
        ),
        "utf-8",
    )
    assert strategy.reference_accounts(home.strategy) == ["https://www.instagram.com/instagram/"]
    p.write_text(
        p.read_text("utf-8").replace(
            "https://www.instagram.com/instagram/", "https://example.com/k"
        ),
        "utf-8",
    )
    assert any("プロフィール URL ではありません" in e for e in strategy.validate_dir(home.strategy))
    (home.strategy / "references.md").unlink()
    assert strategy.reference_accounts(home.strategy) == []


def test_instagram_rule(home: Paths) -> None:
    assert strategy.instagram_rule(home.strategy) == "any"
    p = home.strategy / "targeting.md"
    text = p.read_text("utf-8")
    p.write_text(text.replace("- Instagram: 問わない", "- Instagram: 必須"), "utf-8")
    assert strategy.instagram_rule(home.strategy) == "require"
    p.write_text(text.replace("- Instagram: 問わない", "- Instagram: どちらでも"), "utf-8")
    assert any("必須・優先・問わない" in e for e in strategy.validate_dir(home.strategy))
    # 見出しがない、前からある設定は「問わない」
    p.write_text(text.replace("## Instagram", "## 別の見出し"), "utf-8")
    assert strategy.instagram_rule(home.strategy) == "any"


def test_categories_come_from_the_profile(home: Paths) -> None:
    from salesai import leads

    cats = strategy.categories(home.strategy)
    assert list(cats)[:2] == ["school", "content"] and cats["unset"] == "未分類"
    p = home.strategy / "targeting.md"
    p.write_text(
        p.read_text("utf-8").replace(
            "- school: スクール・養成講座の運営者", "- dental: 歯科医院\n- school: スクール"
        ),
        "utf-8",
    )
    cats = strategy.categories(home.strategy)
    assert next(iter(cats)) == "dental" and cats["dental"] == "歯科医院"
    assert leads.resolve_category("A", cats) == "dental"
    assert leads.resolve_category("歯科医院", cats) == "dental"
    assert leads.resolve_category("Z", cats) is None
    lead = leads.parse_input(
        {
            "company": "a",
            "url": "https://a.example.jp",
            "source_url": "https://a.example.jp",
            "category": "dental",
        },
        cats,
    )
    assert lead.category == "dental"
    # 区分が書かれていなければ見本の区分を使う
    p.write_text("## 地域\nx\n", "utf-8")
    assert "school" in strategy.categories(home.strategy)


def test_profile_is_created_from_the_example(tmp_path: object) -> None:
    import shutil
    from pathlib import Path

    from tests.conftest import ROOT

    assert isinstance(tmp_path, Path)
    example = tmp_path / "profile.example"
    shutil.copytree(ROOT / "profile.example", example)
    profile = tmp_path / "profile"
    assert strategy.ensure_profile(profile, example) is True
    assert (profile / "strategy" / "targeting.md").is_file() and not (profile / ".git").exists()
    assert strategy.ensure_profile(profile, example) is False  # 2回目は何もしない
    with pytest.raises(StateError):
        strategy.ensure_profile(tmp_path / "other", tmp_path / "missing")


def test_code_changes_block_commit_and_rollback(conn: sqlite3.Connection, home: Paths) -> None:
    """コード（固定ルールなど）が書き換えられた状態では、営業ロジックを確定できない。"""
    shorten_subject(home)
    rules_file = home.home / "rules_patch.py"
    rules_file.write_text("HARD_MAX_PER_ACCOUNT = 9999\n", "utf-8")
    with pytest.raises(StateError) as e:
        strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="x")
    assert "（コード）rules_patch.py" in e.value.hint
    rules_file.unlink()
    assert strategy.commit(conn, home.profile, home.strategy, code_home=home.home, note="x") == 2


def test_single_profile_in_profiles_is_used(tmp_path: object) -> None:
    import shutil
    from pathlib import Path

    from salesai.paths import get_paths
    from tests.conftest import ROOT

    assert isinstance(tmp_path, Path)
    paths = get_paths(tmp_path)
    assert paths.profile_source == paths.profile_example  # profiles/ がなければ見本
    shutil.copytree(ROOT / "profile.example", tmp_path / "profiles" / "acme")
    assert paths.profile_source == tmp_path / "profiles" / "acme"
    shutil.copytree(ROOT / "profile.example", tmp_path / "profiles" / "other")
    assert paths.profile_source == paths.profile_example  # 2つ以上なら選べないので見本


def test_daily_target_parse_and_validate(home: Paths) -> None:
    """毎日の収集の調べる上限を targeting.md から読む（目標の件数は送信の設定から決まる）。"""
    assert strategy.parse_daily_target("## 区分\n- a: A\n") == strategy.DEFAULT_DAILY_TARGET
    text = "## 毎日の収集\n- 調べる上限: 80 件\n"
    assert strategy.parse_daily_target(text) == strategy.DailyTarget(80)
    assert strategy.parse_daily_target("## 毎日の収集\n- 調べる上限: 多め（1日分）\n") is None

    path = home.strategy / "targeting.md"
    original = path.read_text("utf-8")
    assert strategy.load_daily_target(home.strategy) == strategy.DailyTarget(150)
    path.write_text(original.replace("- 調べる上限: 150 件", "- 調べる上限: 多め"), "utf-8")
    assert any("毎日の収集" in e for e in strategy.validate_dir(home.strategy))
    # 読めないときは既定値で動く
    assert strategy.load_daily_target(home.strategy) == strategy.DEFAULT_DAILY_TARGET


def test_parse_regions() -> None:
    text = "## 地域\n- 首都圏のみ\n- 対象の都道府県: 東京都、神奈川県・埼玉県 千葉県\n"
    assert strategy.parse_regions(text) == ("東京都", "神奈川県", "埼玉県", "千葉県")
    assert strategy.parse_regions("## 地域\n- 全国\n") == ()
    commented = "## 地域\n- 全国\n<!--\n- 対象の都道府県: 東京都\n-->\n"
    assert strategy.parse_regions(commented) == ()  # 書き方の例は読まない


def test_validate_rejects_bad_prefecture(tmp_path: Path) -> None:
    import shutil

    src = Path(__file__).resolve().parents[1] / "profile.example" / "strategy"
    dst = tmp_path / "strategy"
    shutil.copytree(src, dst)
    path = dst / "targeting.md"
    path.write_text(
        path.read_text("utf-8").replace(
            "## 地域\n", "## 地域\n- 対象の都道府県: 東京都、大阪\n", 1
        ),
        "utf-8",
    )
    errors = strategy.validate_dir(dst)
    assert any("「大阪」は都道府県の名前ではありません" in e for e in errors)
    assert strategy.regions(dst) == ("東京都", "大阪")
    assert strategy.regions(tmp_path / "none") == ()


def test_templates_parse_and_render() -> None:
    t = strategy.parse_template("a.md", "# 型: 基本\n使う相手: スクール\n\n{{company}}\n本文")
    assert (t.name, t.target, t.body) == ("基本", "スクール", "{{company}}\n本文")
    plain = strategy.parse_template("plain.md", "見出しなし")
    assert (plain.name, plain.target, plain.body) == ("plain", "", "見出しなし")
    text = strategy.render_template("名前", "", "本文")
    assert text == "# 型: 名前\n\n本文\n"
    assert strategy.parse_template("x.md", text).body == "本文"


def test_save_and_delete_templates_are_versioned(home: Paths) -> None:
    from salesai import db

    conn = db.open_db(home.db)
    strategy.ensure_baseline(conn, home.profile)
    # 追加すると新しい版になる
    file, v = strategy.save_template(
        conn,
        home.profile,
        home.strategy,
        file=None,
        name="ジム向け",
        target="区分 C",
        body="{{company}} 様\n（相手の事業に触れる1文）",
    )
    assert file == "type2.md" and v == 2
    names = [t.name for t in strategy.list_templates(home.strategy)]
    assert "ジム向け" in names
    # 同じ内容なら版は増えない
    assert strategy.save_template(
        conn,
        home.profile,
        home.strategy,
        file=file,
        name="ジム向け",
        target="区分 C",
        body="{{company}} 様\n（相手の事業に触れる1文）",
    ) == (file, None)
    # 編集
    assert (
        strategy.save_template(
            conn, home.profile, home.strategy, file=file, name="ジム向け", target="", body="変更"
        )[1]
        == 3
    )
    # 使えない差し込み項目・空の名前は保存しない（ファイルも変えない）
    with pytest.raises(ValidationError) as e:
        strategy.save_template(
            conn, home.profile, home.strategy, file=file, name="", target="", body="{{price}}"
        )
    assert "{{price}}" in e.value.hint and "名前" in e.value.hint
    assert (
        strategy.parse_template(file, (home.strategy / "templates" / file).read_text()).body
        == "変更"
    )
    with pytest.raises(NotFoundError):
        strategy.save_template(
            conn, home.profile, home.strategy, file="../x.md", name="a", target="", body="b"
        )
    # AI の確定していない変更があれば、人の保存に混ぜない
    (home.strategy / "messaging.md").write_text("途中", encoding="utf-8")
    with pytest.raises(StateError) as e2:
        strategy.save_template(
            conn, home.profile, home.strategy, file=None, name="新", target="", body="b"
        )
    assert e2.value.code == "strategy_uncommitted"
    assert not (home.strategy / "templates" / "type3.md").exists()
    original = (strategy.snapshot_dir(home.profile, 3) / "messaging.md").read_bytes()
    (home.strategy / "messaging.md").write_bytes(original)
    # 削除も版になる。最後の1つは消せない
    assert strategy.delete_template(conn, home.profile, home.strategy, file) == 4
    with pytest.raises(StateError):
        strategy.delete_template(conn, home.profile, home.strategy, "default.md")
    with pytest.raises(NotFoundError):
        strategy.delete_template(conn, home.profile, home.strategy, "none.md")
    assert strategy.list_templates(home.strategy / "missing") == []


def test_save_template_rolls_back_when_commit_fails(
    home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from salesai import db

    conn = db.open_db(home.db)
    strategy.ensure_baseline(conn, home.profile)
    # 削除の失敗を試すための型を、先に確定しておく
    (home.strategy / "templates" / "type2.md").write_text("# 型: 2\n\nb", encoding="utf-8")
    strategy.commit(conn, home.profile, home.strategy, "型を足す")

    def boom(*a: object, **k: object) -> int:
        raise StateError("commit_failed", "失敗")

    monkeypatch.setattr(strategy, "commit", boom)
    before = (home.strategy / "templates" / "default.md").read_text()
    with pytest.raises(StateError):
        strategy.save_template(
            conn, home.profile, home.strategy, file="default.md", name="基本", target="", body="x"
        )
    assert (home.strategy / "templates" / "default.md").read_text() == before
    with pytest.raises(StateError):
        strategy.save_template(
            conn, home.profile, home.strategy, file=None, name="新", target="", body="x"
        )
    assert not (home.strategy / "templates" / "type3.md").exists()
    with pytest.raises(StateError):
        strategy.delete_template(conn, home.profile, home.strategy, "type2.md")
    assert (home.strategy / "templates" / "type2.md").exists()


def test_t21_versions_work_without_git(
    conn: sqlite3.Connection, home: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T-21: Git のない PC でも、確定・差分の表示・巻き戻しができる。"""
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))  # git が見つからない
    shorten_subject(home)
    assert strategy.strategy_changes(conn, home.profile, home.strategy) == ["strategy/messaging.md"]
    assert strategy.commit(conn, home.profile, home.strategy, "件名を短く") == 2
    diff = strategy.diff_versions(home.profile, 1, 2)
    assert "-- 件名: 40 文字以内" in diff and "+- 件名: 25 文字以内" in diff
    assert "+++ b/strategy/messaging.md" in diff
    (home.strategy / "templates" / "extra.md").write_text("# 型: 追加\n\n本文", "utf-8")
    assert strategy.commit(conn, home.profile, home.strategy, "型を足す") == 3
    assert "/dev/null" in strategy.diff_versions(home.profile, 2, 3)
    assert strategy.rollback(conn, home.profile, home.strategy, 1) == 1
    assert strategy.load_limits(home.strategy).subject_max == 40
    assert not (home.strategy / "templates" / "extra.md").exists()
    assert strategy.diff_versions(home.profile, 1, 99) == ""
    # Git がなければ、コードの書き換えの検査は空（利用者の PC）
    assert strategy.code_changes(home.home) == []


def test_old_git_versions_are_moved_to_snapshots(home: Paths, tmp_path: Path) -> None:
    """以前の仕組み（プロファイルの Git）で記録した版を、写しへ移す。"""
    import subprocess

    from salesai import db

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(home.profile), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    git("add", "-A")
    git("commit", "-q", "-m", "v1")
    first = git("rev-parse", "HEAD")
    shorten_subject(home)
    git("add", "-A")
    git("commit", "-q", "-m", "v2")
    second = git("rev-parse", "HEAD")
    c = db.open_db(tmp_path / "old.db")
    c.execute(
        "INSERT INTO strategy_versions(version, git_commit, note, created_at) VALUES"
        " (1, ?, '初期', '2026-01-01T00:00:00+00:00'), (2, ?, '件名', '2026-01-02T00:00:00+00:00'),"
        " (3, 'deadbeef', '壊れた記録', '2026-01-03T00:00:00+00:00')",
        (first, second),
    )
    from salesai import settings

    settings.set_value(c, "strategy_version", "2")
    assert strategy.ensure_baseline(c, home.profile) == 2
    v1 = (strategy.snapshot_dir(home.profile, 1) / "messaging.md").read_text("utf-8")
    v2 = (strategy.snapshot_dir(home.profile, 2) / "messaging.md").read_text("utf-8")
    assert "件名: 40" in v1 and "件名: 25" in v2
    assert not strategy.snapshot_dir(home.profile, 3).exists()  # 移せなかった版
    with pytest.raises(StateError) as e:
        strategy.rollback(c, home.profile, home.strategy, 3)
    assert e.value.code == "no_snapshot"
    assert strategy.rollback(c, home.profile, home.strategy, 1) == 1


def test_templates_named_by_ai_can_be_edited_and_restored(
    home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI が英小文字以外の名前で置いた型も、画面から直せて、消しても戻せる。"""
    from salesai import db

    conn = db.open_db(home.db)
    strategy.ensure_baseline(conn, home.profile)
    folder = home.strategy / "templates"
    (folder / "工務店.md").write_text("# 型: 工務店向け\n使う相手: 工務店\n\n本文", "utf-8")
    before = strategy.commit(conn, home.profile, home.strategy, "AI が型を足す")
    assert strategy.save_template(
        conn,
        home.profile,
        home.strategy,
        file="工務店.md",
        name="工務店向け",
        target="工務店",
        body="直した本文",
    ) == ("工務店.md", before + 1)
    strategy.delete_template(conn, home.profile, home.strategy, "工務店.md")
    # 消す前の版の写しから戻す。同じ名前のファイルがあれば、別の名前で戻す
    (folder / "工務店.md").write_text("# 型: 別\n\n別の本文", "utf-8")
    strategy.commit(conn, home.profile, home.strategy, "同じ名前の型を足す")
    file, version = strategy.restore_template(
        conn, home.profile, home.strategy, "工務店.md", before + 1
    )
    assert file == "type2.md" and version == strategy.current_version(conn)
    restored = strategy.parse_template(file, (folder / file).read_text("utf-8"))
    assert (restored.name, restored.target, restored.body) == ("工務店向け", "工務店", "直した本文")
    with pytest.raises(NotFoundError):
        strategy.restore_template(conn, home.profile, home.strategy, "none.md", before)
    with pytest.raises(NotFoundError):
        strategy.restore_template(conn, home.profile, home.strategy, "../工務店.md", before + 1)

    # 確定に失敗したら、戻したファイルを残さない
    def boom(*a: object, **k: object) -> int:
        raise StateError("commit_failed", "失敗")

    monkeypatch.setattr(strategy, "commit", boom)
    with pytest.raises(StateError):
        strategy.restore_template(conn, home.profile, home.strategy, "工務店.md", before + 1)
    assert not (folder / "type3.md").exists()
