"""問い合わせフォームへの入力と送信（イシュー #33）。playwright を読み込めるのはこのモジュールだけ。

submit() は rules.Clearance（channel=form）を引数に取る。固定ルールを通っていない下書きは送れない。
ページを開いた時点でも CAPTCHA と「営業お断り」の表示を確かめ、見つかれば送らない（R-09）。
送信前と送信後の画面を画像で残す。試験モードでは入力までで、送信ボタンは押さない。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from salesai.rules import Clearance
from salesai.textcheck import detect_no_solicit

CAPTCHA_SELECTORS = (
    ".g-recaptcha, .h-captcha, .cf-turnstile, iframe[src*='recaptcha'], "
    "iframe[src*='hcaptcha'], iframe[src*='turnstile'], [data-sitekey]"
)
TIMEOUT_MS = 20_000


@dataclass(frozen=True)
class FormResult:
    submitted: bool
    error: str = ""
    #: 固定ルール（R-09）で送らなかったときの理由の種類
    #: （captcha / no_solicit / char_limit）
    blocked: str = ""
    before: Path | None = None
    after: Path | None = None


def chromium_path() -> str | None:
    """Chromium の場所（環境変数 SALESAI_CHROMIUM_PATH で指定できる）。"""
    return os.environ.get("SALESAI_CHROMIUM_PATH") or None


def submit(
    clearance: Clearance,
    form_map: dict[str, Any],
    values: dict[str, str],
    *,
    shots_dir: Path,
    dry_run: bool,
) -> FormResult:
    """対応表どおりに入力して送る。"""
    if not isinstance(clearance, Clearance) or clearance.channel != "form":
        raise PermissionError("フォーム送信の固定ルールの判定結果（Clearance）がありません")
    if form_map["form_url"].rstrip("/") != clearance.recipient.rstrip("/"):
        raise PermissionError("判定済みのフォームと、対応表のフォームが一致しません")
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    shots_dir.mkdir(parents=True, exist_ok=True)
    before = shots_dir / f"{clearance.draft_id}_before.png"
    after = shots_dir / f"{clearance.draft_id}_after.png"
    body = values["body"]
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chromium_path())
            try:
                page = browser.new_page(locale="ja-JP")
                page.set_default_timeout(TIMEOUT_MS)
                page.goto(clearance.recipient, wait_until="domcontentloaded")
                if page.locator(CAPTCHA_SELECTORS).count() > 0:
                    return FormResult(False, "R-09: フォームに CAPTCHA があります", "captcha")
                refusal = detect_no_solicit(page.inner_text("body"))
                if refusal:
                    return FormResult(
                        False, f"R-09: 営業お断りの表示があります「{refusal}」", "no_solicit"
                    )
                for f in form_map["fields"]:
                    loc = page.locator(f["selector"]).first
                    if "value" in f:
                        text = values.get(f["value"], "")
                        if f["value"] == "body":
                            maxlength = loc.get_attribute("maxlength")
                            if maxlength and maxlength.isdigit() and len(text) > int(maxlength):
                                return FormResult(
                                    False,
                                    f"R-09: 文面が {len(text)} 文字で、フォームの上限"
                                    f" {maxlength} 文字を超えています",
                                    "char_limit",
                                )
                        loc.fill(text)
                    elif "fixed" in f:
                        loc.fill(f["fixed"])
                    elif "select" in f:
                        try:
                            loc.select_option(label=f["select"])
                        except PlaywrightError:
                            loc.select_option(value=f["select"])
                    elif "check" in f:
                        loc.check()
                if body and not _body_filled(page, form_map):
                    return FormResult(False, "本文を入力できませんでした")
                page.screenshot(path=str(before), full_page=True)
                if dry_run:
                    return FormResult(True, before=before)
                page.locator(form_map["submit"]).first.click()
                page.wait_for_load_state("domcontentloaded")
                if form_map.get("confirm"):
                    page.locator(form_map["confirm"]).first.click()
                    page.wait_for_load_state("domcontentloaded")
                if form_map.get("success_text"):
                    page.get_by_text(form_map["success_text"]).first.wait_for()
                page.screenshot(path=str(after), full_page=True)
                return FormResult(True, before=before, after=after)
            finally:
                browser.close()
    except PlaywrightError as e:
        first = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        return FormResult(False, f"フォームの操作に失敗しました: {first[:200]}", before=None)


def _body_filled(page: Any, form_map: dict[str, Any]) -> bool:
    for f in form_map["fields"]:
        if f.get("value") == "body":
            return bool(page.locator(f["selector"]).first.input_value())
    return False
