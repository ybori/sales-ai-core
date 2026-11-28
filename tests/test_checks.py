"""ポリシー検査とスキル検査（イシュー #5、#6）。違反を含む見本で失敗することを確かめる。"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


policy = load("check_policy")
skills = load("check_skills")


def write(root: Path, rel: str, code: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(code, encoding="utf-8")


def rules_hit(root: Path) -> list[str]:
    return [v.rule for v in policy.check_tree(root)]


def test_real_source_passes() -> None:
    assert policy.main([str(ROOT / "src" / "salesai")]) == 0


@pytest.mark.parametrize(
    ("rel", "code", "rule"),
    [
        ("x.py", "import anthropic\n", "NFR-01"),
        ("x.py", "from openai import OpenAI\n", "NFR-01"),
        ("x.py", "import langchain_anthropic.chat\n", "NFR-01"),
        ("x.py", "URL = 'https://api.anthropic.com/v1/messages'\n", "NFR-01"),
        ("x.py", "m = __import__('anthropic')\n", "NFR-01"),
        ("web/server.py", "HOST = '0.0.0.0'\n", "NFR-02"),
        ("x.py", "import logging\nlogging.info('pw %s', password)\n", "NFR-03"),
        ("x.py", "print(config.password)\n", "NFR-03"),
        ("x.py", "def f(password):\n    raise ValueError(password)\n", "NFR-03"),
        ("x.py", "def f(password):\n    return f'{password}'\n", "NFR-03"),
        ("web/server.py", "import smtplib\n", "NFR-04"),
        ("sender.py", "from imaplib import IMAP4\n", "NFR-04"),
        ("cli.py", "from playwright.sync_api import sync_playwright\n", "NFR-04"),
        ("sender.py", "from salesai.rules import _TOKEN\n", "NFR-04"),
        ("leads.py", "import urllib.request\n", "NFR-04"),
        ("leads.py", "from urllib import request\n", "NFR-04"),
        ("web/server.py", "import http.client\n", "NFR-04"),
        ("sender.py", "import salesai.rules as r\nx = r._TOKEN\n", "NFR-04"),
    ],
)
def test_violations_are_detected(tmp_path: Path, rel: str, code: str, rule: str) -> None:
    write(tmp_path, rel, code)
    assert rule in rules_hit(tmp_path)
    assert policy.main([str(tmp_path)]) == 1


def test_allowed_locations_pass(tmp_path: Path) -> None:
    write(tmp_path, "mailer.py", "import smtplib\n")
    write(tmp_path, "inbox.py", "import imaplib\n")
    write(tmp_path, "formfill.py", "from playwright.sync_api import sync_playwright\n")
    write(tmp_path, "pagecheck.py", "import urllib.request\n")
    write(tmp_path, "leads.py", "from urllib.parse import urlparse\n")
    write(tmp_path, "rules.py", "_TOKEN = object()\n")
    write(tmp_path, "web/server.py", "BIND_HOST = '127.0.0.1'\n")
    assert rules_hit(tmp_path) == []


def test_syntax_error_is_reported(tmp_path: Path) -> None:
    write(tmp_path, "x.py", "def (:\n")
    assert rules_hit(tmp_path) == ["syntax"]


# ---- スキル ----------------------------------------------------------------------------


def test_real_skills_pass() -> None:
    assert skills.main([str(ROOT / "skills")]) == 0


@pytest.fixture
def skill_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(ROOT / "skills", root / "skills")
    shutil.copytree(ROOT / "scripts", root / "scripts")
    shutil.copytree(ROOT / "profile.example", root / "profile.example")
    return root / "skills"


def edit(root: Path, name: str, old: str, new: str) -> None:
    p = root / name / "SKILL.md"
    p.write_text(p.read_text("utf-8").replace(old, new, 1), "utf-8")


def errors(root: Path) -> str:
    tree = skills.command_tree()
    return "\n".join(
        e for p in sorted(root.glob("*/SKILL.md")) for e in skills.check_skill(p, tree, root)
    )


def test_unknown_command(skill_root: Path) -> None:
    edit(skill_root, "send", "salesai send --preview", "salesai send-all --preview")
    assert "send-all" in errors(skill_root)
    edit(skill_root, "draft", "salesai draft list", "salesai draft approve")
    assert "draft approve" in errors(skill_root)


def test_command_group_without_subcommand(skill_root: Path) -> None:
    edit(skill_root, "report", "uv run salesai report --json", "uv run salesai strategy --json")
    assert "サブコマンドが必要" in errors(skill_root)


def test_tool_specific_words(skill_root: Path) -> None:
    edit(skill_root, "report", "# レポート", "# レポート\n\nClaude Code の WebFetch を使う")
    out = errors(skill_root)
    assert "Claude Code" in out and "WebFetch" in out


def test_frontmatter_and_files(skill_root: Path) -> None:
    edit(skill_root, "report", "name: report", "name: reports")
    edit(skill_root, "setup", "scripts/install.sh", "scripts/missing.sh")
    out = errors(skill_root)
    assert "ディレクトリ名" in out and "scripts/missing.sh" in out
    (skill_root / "update" / "SKILL.md").write_text("no frontmatter", "utf-8")
    assert "name と description" in errors(skill_root)
    (skill_root / "empty").mkdir()
    assert skills.main([str(skill_root)]) == 1
