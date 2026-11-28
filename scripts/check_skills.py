"""スキルの検査（開発ドキュメント 7章 検査#8、NFR-07）。

  - 各 skills/<名前>/SKILL.md に、名前（ディレクトリ名と同じ）と説明がある
  - 記載された salesai コマンドが実在する
  - 記載された scripts/ と profile/ のファイルが実在する
    （profile/ は見本の profile.example/ で確かめる）
  - 片方のツールにしかない機能を指す語を含まない

使い方: python scripts/check_skills.py [skills ディレクトリ]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: 片方のツール固有の語（どちらのツールで読んでも同じ手順になるように）
TOOL_SPECIFIC = (
    "Claude Code",
    "Codex",
    "claude code",
    "codex",
    "CLAUDE.md",
    "AGENTS.md",
    "Bash ツール",
    "Bash tool",
    "WebFetch",
    "WebSearch",
    "TodoWrite",
    "Task ツール",
    "Task tool",
    "サブエージェント",
    "subagent",
    "スラッシュコマンド",
    "slash command",
    "/compact",
    "MCP",
    "apply_patch",
    "shell tool",
    "Read ツール",
    "Edit ツール",
    "Write ツール",
)
_FRONT_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_CMD_RE = re.compile(r"salesai((?:\s+[a-z][a-z-]*)+)")
_FILE_RE = re.compile(r"(?<![\w/])((?:scripts|profile)/[A-Za-z0-9_.\-/]*[A-Za-z0-9_\-/])")


def command_tree() -> dict[str, dict[str, object]]:
    sys.path.insert(0, str(ROOT / "src"))
    from salesai.cli import build_parser

    def walk(parser: argparse.ArgumentParser) -> dict[str, object]:
        tree: dict[str, object] = {}
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    tree[name] = walk(sub)
        return tree

    return walk(build_parser())  # type: ignore[return-value]


def _frontmatter(text: str) -> dict[str, str] | None:
    m = _FRONT_RE.match(text.replace("\r\n", "\n"))
    if not m:
        return None
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def check_skill(path: Path, tree: dict[str, object], root: Path) -> list[str]:
    errors: list[str] = []
    text = path.read_text(encoding="utf-8")
    rel = path.relative_to(root.parent) if root.parent in path.parents else path
    fm = _frontmatter(text)
    if fm is None:
        return [f"{rel}: 先頭に --- で囲んだ name と description が必要です"]
    if fm.get("name") != path.parent.name:
        errors.append(f"{rel}: name はディレクトリ名（{path.parent.name}）と同じにしてください")
    if len(fm.get("description", "")) < 20:
        errors.append(f"{rel}: description に、いつ使うスキルかを書いてください")
    for word in TOOL_SPECIFIC:
        if word in text:
            errors.append(f"{rel}: 片方のツール固有の語「{word}」を使わないでください")
    for m in _CMD_RE.finditer(text):
        words = m.group(1).split()
        node: object = tree
        for i, w in enumerate(words):
            if not isinstance(node, dict) or not node:
                break
            if w not in node:
                if i == 0:
                    errors.append(f"{rel}: コマンド「salesai {' '.join(words)}」はありません")
                else:
                    errors.append(
                        f"{rel}: コマンド「salesai {' '.join(words[: i + 1])}」はありません"
                    )
                break
            node = node[w]
        else:
            if isinstance(node, dict) and node:
                errors.append(f"{rel}: 「salesai {' '.join(words)}」にはサブコマンドが必要です")
    for m in _FILE_RE.finditer(text):
        # profile/ は利用者ごとの場所（リポジトリにない）ので、見本 profile.example/ で確かめる
        rel = re.sub(r"^profile/", "profile.example/", m.group(1))
        if not (root.parent / rel).exists():
            errors.append(f"{rel}: ファイル {m.group(1)} がありません")
    return errors


def main(argv: list[str]) -> int:
    root = Path(argv[0]) if argv else ROOT / "skills"
    tree = command_tree()
    skills = sorted(root.glob("*/SKILL.md"))
    errors: list[str] = []
    if not skills:
        errors.append(f"{root} にスキルがありません")
    for path in skills:
        errors += check_skill(path, tree, root)
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if not (d / "SKILL.md").is_file():
            errors.append(f"{d.name}/SKILL.md がありません")
    for e in errors:
        print(e)
    if errors:
        print(f"\nスキルの検査で {len(errors)} 件の問題があります。", file=sys.stderr)
        return 1
    print(f"スキルの検査: 合格（{len(skills)} 件）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
