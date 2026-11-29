"""禁止パターンの検査（開発ドキュメント 7章 検査#6、#7 の一部）。

  - AI の API 用ライブラリの読み込みと、AI の API ホストへの直接の通信（NFR-01）
  - 0.0.0.0 での待ち受け（NFR-02）
  - パスワードをログ・print・例外メッセージに渡す呼び出し（NFR-03）
  - smtplib は mailer.py、imaplib は inbox.py、playwright は formfill.py だけが読み込める（NFR-04）
  - 固定ルールの判定結果（Clearance）を作る鍵 _TOKEN は rules.py の外から使えない（NFR-04）

使い方: python scripts/check_policy.py [検査するディレクトリ…]（既定: src/salesai）
違反があれば一覧を出して終了コード1で終わる。
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

FORBIDDEN_MODULES = (
    "anthropic",
    "openai",
    "google.generativeai",
    "google.genai",
    "cohere",
    "mistralai",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langchain_anthropic",
    "litellm",
    "ollama",
    "claude_agent_sdk",
    "claude_code_sdk",
    "groq",
    "together",
    "replicate",
)
FORBIDDEN_HOSTS = (
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
    "api.cohere.ai",
    "api.mistral.ai",
    "api.groq.com",
)
#: モジュール名 → 読み込んでよいファイル（パッケージ内の相対パス。複数あるときはタプル）
RESTRICTED_IMPORTS: dict[str, str | tuple[str, ...]] = {
    "smtplib": "mailer.py",
    "imaplib": "inbox.py",
    "playwright": "formfill.py",
    # 営業先サイトの掲載ページを読むのは pagecheck.py、
    # 国税庁の法人番号データを取るのは houjin.py だけ
    # Codex の公式パッケージを取るのは codexinstall.py だけ
    "urllib.request": ("pagecheck.py", "houjin.py", "codexinstall.py"),
    "http.client": "pagecheck.py",
    "requests": "pagecheck.py",
    "httpx": "pagecheck.py",
    "aiohttp": "pagecheck.py",
    # 送信アドレスの設定の自動入力で MX を引くのは mailsetup.py だけ
    "dns": "mailsetup.py",
}
LOG_FUNCS = {"print", "debug", "info", "warning", "warn", "error", "exception", "critical", "log"}


@dataclass(frozen=True)
class Violation:
    path: Path
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.message}"


def _mentions_password(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and "password" in sub.id.lower():
            return True
        if isinstance(sub, ast.Attribute) and "password" in sub.attr.lower():
            return True
    return False


def _call_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def check_file(path: Path, rel: str) -> list[Violation]:
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as e:
        return [Violation(path, e.lineno or 0, "syntax", str(e))]
    out: list[Violation] = []
    name = rel.replace("\\", "/")
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules = [node.module]
        for mod in modules:
            if any(mod == f or mod.startswith(f + ".") for f in FORBIDDEN_MODULES):
                out.append(
                    Violation(
                        path, node.lineno, "NFR-01", f"AI の API 用ライブラリ {mod} は使えません"
                    )
                )
            for key, allowed in RESTRICTED_IMPORTS.items():
                hit = mod == key or mod.startswith(key + ".")
                parent, _, child = key.rpartition(".")
                if isinstance(node, ast.ImportFrom) and parent and mod == parent:
                    hit = hit or any(a.name == child for a in node.names)
                files = (allowed,) if isinstance(allowed, str) else allowed
                ok = any(name == f or name.endswith("/" + f) for f in files)
                if hit and not ok:
                    out.append(
                        Violation(
                            path,
                            node.lineno,
                            "NFR-04",
                            f"{key} を読み込めるのは {'・'.join(files)} だけです",
                        )
                    )
        if (
            isinstance(node, ast.ImportFrom)
            and any(a.name == "_TOKEN" for a in node.names)
            and name != "rules.py"
            and not name.endswith("/rules.py")
        ):
            out.append(
                Violation(path, node.lineno, "NFR-04", "Clearance を作れるのは rules.py だけです")
            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "__import__"
        ):
            out.append(
                Violation(
                    path, node.lineno, "NFR-01", "__import__ による動的な読み込みは使えません"
                )
            )
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "0.0.0.0" in node.value:  # noqa: S104 - 検査対象の文字列
                out.append(
                    Violation(path, node.lineno, "NFR-02", "0.0.0.0 で待ち受けてはいけません")
                )
            for host in FORBIDDEN_HOSTS:
                if host in node.value:
                    out.append(
                        Violation(
                            path, node.lineno, "NFR-01", f"AI の API ({host}) を呼んではいけません"
                        )
                    )
        if isinstance(node, ast.Call) and _call_name(node.func) in LOG_FUNCS:
            args = list(node.args) + [k.value for k in node.keywords]
            if any(_mentions_password(a) for a in args):
                out.append(
                    Violation(
                        path, node.lineno, "NFR-03", "パスワードをログや画面に出してはいけません"
                    )
                )
        if isinstance(node, ast.Raise) and node.exc is not None and _mentions_password(node.exc):
            out.append(
                Violation(
                    path, node.lineno, "NFR-03", "例外メッセージにパスワードを含めてはいけません"
                )
            )
        if isinstance(node, ast.JoinedStr) and _mentions_password(node):
            out.append(
                Violation(path, node.lineno, "NFR-03", "パスワードを文字列に埋め込んではいけません")
            )
        if (
            isinstance(node, ast.Name | ast.Attribute)
            and name != "rules.py"
            and not name.endswith("/rules.py")
        ):
            ident = node.id if isinstance(node, ast.Name) else node.attr
            if ident == "_TOKEN":
                out.append(
                    Violation(
                        path, node.lineno, "NFR-04", "Clearance を作れるのは rules.py だけです"
                    )
                )
    return out


def check_tree(root: Path) -> list[Violation]:
    out: list[Violation] = []
    for path in sorted(root.rglob("*.py")):
        out += check_file(path, path.relative_to(root).as_posix())
    return out


def main(argv: list[str]) -> int:
    roots = [Path(a) for a in argv] or [Path(__file__).resolve().parents[1] / "src" / "salesai"]
    violations = [v for r in roots for v in check_tree(r)]
    for v in violations:
        print(v)
    if violations:
        print(f"\nポリシー違反が {len(violations)} 件あります。", file=sys.stderr)
        return 1
    print("ポリシー検査: 合格")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
