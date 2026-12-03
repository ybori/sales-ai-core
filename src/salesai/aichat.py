"""AI と会話して営業の設定を決める（初回セットアップの最後、営業の設定の画面から）。

3つの段階（自社のこと → 狙う相手 → 文面と署名）で、AI が質問し、欄の案を出す。
AI の案と、人が画面で直した内容は「決まった内容」（ai_chats.draft）に入り、人が「反映する」を押すと
営業の設定（版として残る）・文面の型・署名に保存する。AI はファイルを書かず、提案だけをする。

人が直した内容は、次に AI に話しかけるときの依頼文に必ず入れる（AI がすぐに分かるように）。
会話は AI ツールの「続きから再開」で続ける（ai_chats.session_ref）。
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from salesai import airun, mailguide, rules, strategy, strategy_form
from salesai import settings as settings_mod
from salesai.clock import Clock, iso, system_clock
from salesai.errors import StateError, ValidationError

#: 欄（キー, 画面の名前, AI への書き方の説明）
FIELDS: dict[str, tuple[str, str]] = {
    "business": ("自社の事業内容", "どんな会社で、何をしているか。2〜3文"),
    "services": ("提供サービス", "1行に1つ。名前・内容・価格・強み"),
    "results": ("使える実績", "1行に1つ。利用者が言ったものだけ（作らない）"),
    "categories": (
        "狙う相手（区分）",
        "1行に1つ、区分の呼び名（例 地域の工務店）。英字の名前は書かない（営業AI が付ける）",
    ),
    "regions": ("地域", "都道府県を「、」で区切る。制限しないなら「全国」"),
    "want": ("優先する条件", "1行に1つ"),
    "exclude": ("除外する条件", "1行に1つ"),
    "instagram": (
        "Instagram",
        "「必須」「優先」「問わない」のどれか1つ（必須にすると、Instagram がない相手は集めない）",
    ),
    "references": (
        "参考アカウント",
        "手本にする Instagram のプロフィール URL を1行に1つ。公開の検索で実在を確かめたものだけ。"
        "決まらなければ空",
    ),
    "sources": ("探す場所", "名簿・ポータルサイト・検索の言葉など、相手が載っている場所を1行に1つ"),
    "signals": ("今声をかけたい合図", "開業・移転・求人など、今まさに必要そうな合図を1行に1つ"),
    "cutoffs": ("足切り", "検索結果の見出しだけで外す相手を1行に1つ"),
    "template": (
        "文面の型",
        "メール本文の型（本文だけ。件名は書かない）。差し込み項目は {{company}} など。"
        "署名・住所・配信停止の案内は書かない",
    ),
    "signature": (
        "部署・役職",
        "署名で名前の前に入る部署・役職（例「営業部 部長」）。1行・40文字まで。"
        "会社名・名前・住所・連絡先は書かない。分からなければ利用者に聞き、決まらなければ空",
    ),
}

STAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("自社のこと", ("business", "services", "results")),
    ("狙う相手", ("categories", "regions", "want", "exclude")),
    ("探し方", ("instagram", "references", "sources", "signals", "cutoffs")),
    ("文面と署名", ("template", "signature")),
)
#: 文面と署名の段階（AI から案を出し、送られるメールの見本を出す）
MAIL_STAGE = len(STAGES) - 1

#: 段階ごとの、最初のあいさつ（AI を呼ばずに出す）
OPENERS: dict[int, tuple[str, list[str]]] = {
    0: (
        "はじめまして。営業の設定を、一緒に決めていきます。\n\n"
        "まず、どんなお仕事をしているか、思いつくままに教えてください。ひとことでも、箇条書きでも大丈夫です。"
        "足りないところは私が補って、確かめてもらいます。\n"
        "サイトや会社案内があれば、URL や文章を貼ってもらうと早いです。",
        ["サイトがない"],
    ),
    1: (
        "次は、営業したい相手です。いちばん買ってくれそうなのは、どんな会社ですか？",
        ["社員10人以下の小さな会社", "社員30〜300人の会社", "店舗が多い会社"],
    ),
    2: (
        "次は、探し方です。相手は Instagram で発信していそうですか？"
        "手本にしたい会社やアカウントがあれば、名前か URL を教えてください。"
        "思い当たらなければ、AI が公開の検索で候補を探します。",
        [
            "Instagram がある相手だけ",
            "Instagram がある相手を優先",
            "Instagram は問わない",
            "手本のアカウントを一緒に探して",
        ],
    ),
}
#: 文面と署名の段階は、AI から案を出す
DRAFT_REQUEST = (
    "ここまでに決めた狙う相手（区分・優先する条件・今声をかけたい合図）に合わせて、"
    "最初の文面の型と署名の案を作ってください。切り口の違う3つの案を考えて、いちばん合う1つを"
    "文面の型の案にし、残り2つの切り口を選択肢に出してください。どの切り口にしたかを1行で書き、"
    "直したいところがないか聞いてください。"
)
#: 文面を良くするために、会話から頼める言葉（文面のまとめの下に出す）
MAIL_CHIPS = ["もっと短く", "もう少し丁寧に", "売り込み感を減らす", "相手に合わせる一文を増やす"]
#: 「文面の型」の画面から、AI と話して直すときに頼む言葉（画面には出さない）
#: 「決まった内容」に入れておく、直している文面の型のファイル名（欄ではない）
TEMPLATE_FILE_KEY = "template_file"
REVISE_REQUEST = (
    "（今の文面の型を、もっと良くしたいと相談されました。良いところと直したいところを短く言ってから、"
    "直した文面の型の案を出してください）"
)

STAGE_GUIDES = {
    0: (
        "利用者の会社のことを聞き、事業内容・提供サービス・使える実績の案を出す。"
        "サイトの URL があれば、会社概要・サービス・料金のページを読んで案を作る。"
        "サイトがなければ、仕事の内容 → 料金と強み → 実績 の順に、1つずつ質問する。"
        "貼り付けられた文章があれば、それをもとにする。"
        "使える実績は、利用者が言ったことだけを書く。見つからなければ空のままにして、利用者に聞く。"
        "実績は、数字（件数・期間・成果）と業種が分かる形で聞く（メールの説得力になるため）。"
        "初めての相手に送れる資料（同業の事例・料金の目安など）があるかも聞き、"
        "あれば提供サービスに書く。"
    ),
    1: (
        "営業したい相手を聞き、区分・地域・優先する条件・除外する条件の案を出す。"
        "誰に売りたいか → 地域 → 規模や特徴 → 送りたくない相手（同業・既存の取引先など）"
        "の順に聞く。"
    ),
    2: (
        "狙う相手の探し方を決める。Instagram の扱い（必須・優先・問わない）"
        " → 手本にする参考アカウント"
        " → 相手が載っている場所（名簿・ポータルサイト・検索の言葉）→ 今声をかけたい合図 → 足切り"
        "の順に、1つずつ聞いて案を出す。"
        "参考アカウントは、利用者が挙げた会社やアカウントを Web 検索で探し、公開されている"
        "プロフィールの URL（https://www.instagram.com/名前/）を確かめてから案に入れる。"
        "利用者が思い当たらなければ、狙う相手に合う事業者を Web 検索で2〜3件探して候補に出し、"
        "どれを手本にするか利用者に選んでもらう。Instagram にログインしない・Instagram のページを"
        "自動で読み込まない（検索結果で分かる範囲だけ）。実在を確かめられない URL は書かない。"
        "探す場所は、狙う相手がまとまって載っている名簿やポータルサイトを Web 検索で確かめて書く。"
    ),
    3: (
        "ここまでの内容（自社のこと・狙う相手・探し方）をもとに、"
        "メール本文の型と、署名に入れる部署・役職の案を出す。"
        "最初の案は、狙う相手の区分・優先する条件・今声をかけたい合図から考える。"
        "そのあとは、利用者の言葉（もっと短く・丁寧に など）や、利用者が直した文面をもとに、"
        "文面の型を直した案を出し直す。出し直すたびに、何を変えたかを1行で書く。"
        "下の「新規開拓メールの決まり」と「文面の型の作り方」に従う。"
        "文面の型には本文だけを書き、件名や「件名の例」は書かない。"
        "使える実績に書いていない数字や成果は書かない。"
    ),
}

_PROPOSAL_RE = re.compile(r"<<<提案\s*(\{.*?\})\s*提案>>>", re.DOTALL)
STATUS_LABELS = {"saved": "反映済み", "ai": "AI の案", "edited": "あなたが直した"}


@dataclass
class Chat:
    id: int
    tool: str
    stage: int
    session_ref: str
    draft: dict[str, str]
    status: dict[str, str]


# ---- 今の営業の設定を読む --------------------------------------------------------------------


def _items_text(value: object) -> str:
    if isinstance(value, list):
        return "\n".join(str(v) for v in value if not str(v).startswith("（ここに"))
    text = str(value or "")
    return "" if text.startswith("（ここに") else text


_INSTAGRAM_WORDS = {rule: word for word, rule in strategy.INSTAGRAM_RULES.items()}


def _instagram_rule(value: str) -> str:
    for word, rule in strategy.INSTAGRAM_RULES.items():
        if word in value:
            return rule
    if "だけ" in value:
        return "require"
    if value.strip():
        raise ValidationError(
            "invalid_instagram",
            "Instagram は「必須」「優先」「問わない」のどれかにしてください",
        )
    return "any"


def current_values(conn: sqlite3.Connection, strategy_dir: Path) -> dict[str, str]:
    """反映済みの値（営業の設定・最初の文面の型・署名）。"""
    form = strategy_form.read(strategy_dir)
    regions = form.get("regions") or []
    templates = strategy.list_templates(strategy_dir)
    return {
        "business": _items_text(form.get("business")),
        "services": _items_text(form.get("services")),
        "results": _items_text(form.get("results")),
        "categories": _items_text(form.get("categories")),
        "regions": "、".join(regions) if isinstance(regions, list) and regions else "全国",
        "want": _items_text(form.get("want")),
        "exclude": _items_text(form.get("exclude")),
        "instagram": _INSTAGRAM_WORDS.get(str(form.get("instagram") or "any"), "問わない"),
        "references": "\n".join(
            v
            for v in _items_text(form.get("references")).splitlines()
            if v != strategy_form.NO_REFERENCES
        ),
        "sources": _items_text(form.get("sources")),
        "signals": _items_text(form.get("signals")),
        "cutoffs": _items_text(form.get("cutoffs")),
        "template": templates[0].body.strip() if templates else "",
        "signature": settings_mod.get(conn, "sender_title"),
    }


# ---- 会話の記録 ----------------------------------------------------------------------------


def _row_to_chat(row: sqlite3.Row) -> Chat:
    return Chat(
        int(row["id"]),
        str(row["tool"]),
        int(row["stage"]),
        str(row["session_ref"]),
        json.loads(row["draft"] or "{}"),
        json.loads(row["status"] or "{}"),
    )


def get_chat(conn: sqlite3.Connection, chat_id: int) -> Chat:
    row = conn.execute("SELECT * FROM ai_chats WHERE id = ?", (chat_id,)).fetchone()
    if row is None:
        raise StateError("chat_not_found", "その会話はありません")
    return _row_to_chat(row)


def latest_chat(conn: sqlite3.Connection) -> Chat | None:
    row = conn.execute("SELECT * FROM ai_chats ORDER BY id DESC LIMIT 1").fetchone()
    return None if row is None else _row_to_chat(row)


def _save(conn: sqlite3.Connection, chat: Chat, clock: Clock) -> None:
    with conn:
        conn.execute(
            "UPDATE ai_chats SET stage = ?, session_ref = ?, draft = ?, status = ?, updated_at = ?"
            " WHERE id = ?",
            (
                chat.stage,
                chat.session_ref,
                json.dumps(chat.draft, ensure_ascii=False),
                json.dumps(chat.status, ensure_ascii=False),
                iso(clock()),
                chat.id,
            ),
        )


def add_message(
    conn: sqlite3.Connection,
    chat_id: int,
    role: str,
    text: str,
    choices: list[str] | None = None,
    run_id: int | None = None,
    clock: Clock = system_clock,
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO ai_chat_messages(chat_id, role, text, choices, run_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                chat_id,
                role,
                text,
                json.dumps(choices or [], ensure_ascii=False),
                run_id,
                iso(clock()),
            ),
        )
    return int(cur.lastrowid or 0)


def messages(conn: sqlite3.Connection, chat_id: int) -> list[dict[str, Any]]:
    out = []
    for r in conn.execute(
        "SELECT m.*, r.status AS run_status, r.error AS run_error FROM ai_chat_messages m"
        " LEFT JOIN ai_runs r ON r.id = m.run_id WHERE m.chat_id = ? ORDER BY m.id",
        (chat_id,),
    ):
        d = dict(r)
        d["choices"] = json.loads(d.get("choices") or "[]")
        out.append(d)
    return out


def start_chat(
    conn: sqlite3.Connection, tool: str, strategy_dir: Path, clock: Clock = system_clock
) -> Chat:
    if tool not in ("claude", "codex"):
        raise StateError(
            "ai_not_connected",
            "AI ツールにまだ接続していません",
            hint="「設定」の「AI ツール」から、Claude Code か Codex を選んでください",
        )
    values = current_values(conn, strategy_dir)
    stamp = iso(clock())
    with conn:
        cur = conn.execute(
            "INSERT INTO ai_chats(tool, stage, draft, status, created_at, updated_at)"
            " VALUES (?, 0, ?, ?, ?, ?)",
            (
                tool,
                json.dumps(values, ensure_ascii=False),
                json.dumps({k: "saved" for k in values}, ensure_ascii=False),
                stamp,
                stamp,
            ),
        )
    chat_id = int(cur.lastrowid or 0)
    text, choices = OPENERS[0]
    add_message(conn, chat_id, "ai", text, choices, clock=clock)
    return get_chat(conn, chat_id)


# ---- AI への依頼文と、答えの読み取り ------------------------------------------------------------


def build_prompt(chat: Chat, user_text: str, edited_since: list[str]) -> str:
    stage_name, keys = STAGES[min(chat.stage, len(STAGES) - 1)]
    fields = "\n".join(f"- {k}（{FIELDS[k][0]}）：{FIELDS[k][1]}" for k in keys)
    state = {
        k: {"name": FIELDS[k][0], "value": chat.draft.get(k, ""), "status": chat.status.get(k)}
        for k in FIELDS
    }
    placeholders = ", ".join("{{" + f + "}}" for f in sorted(strategy.TEMPLATE_FIELDS))
    edited = (
        "\n利用者が、前の会話のあとで画面から次の欄を直しました。直した内容は利用者の意思なので、"
        "そのまま受け入れ、勝手に書き換えずに、それを前提に話を続けてください："
        + "、".join(FIELDS[k][0] for k in edited_since)
        if edited_since
        else ""
    )
    parts = [
        "あなたは営業AI の「営業の設定」を、利用者と会話しながら一緒に決める係です。"
        "AGENTS.md の決まりを守ってください。",
        "決まり：会話だけをします（ファイルを書かない・コマンドで保存しない。保存は利用者が画面の"
        "まとめの「これでいい」で行います）。確かめられないことは書かない。"
        "利用者の言葉は短く、整っていないことが多い。足りないところは、利用者の言葉から考えて補い、"
        "補ったことと理由を示して確かめてもらう（推測で事実を作らない）。"
        "使える実績は、利用者が言ったことだけを書く。住所・電話番号などの送信者情報とパスワードは扱わない。一度に聞くのは1つか2つ。"
        "短く、話しことばで。この依頼はアプリの画面から送られていて、途中で質問に答えられないので、"
        "聞きたいことは返事の中で利用者に聞いてください。",
        airun.URL_RULE,
        f"今の段階：{stage_name}。{STAGE_GUIDES.get(chat.stage, '')}",
        mailguide.guide(for_template=True) if chat.stage == MAIL_STAGE else "",
        "いま決まっている内容"
        "（status は saved=反映済み / ai=AI の案 / edited=利用者が直した）：\n"
        + json.dumps(state, ensure_ascii=False, indent=1)
        + edited,
        f"利用者の言葉：\n{user_text.strip()}",
        "答え方：まず利用者への返事を書く（短く。まとめの中身は返事に繰り返さない。"
        "画面は飾りを表示しないので、マークダウンの記号（** や #、[文字](URL)）は使わず、"
        "URL はそのまま書く）。"
        "欄の案を出すときは、返事の最後に次の形で書く（案がなければ書かない）。"
        "value は文字列で、複数行は改行で区切る。"
        "from は出どころ：you＝利用者の言葉をほぼそのまま / ai＝あなたが補った・言い換えた / "
        "ask＝仮に置いたので確かめてほしい。why は ai と ask のときの短い理由（30字まで）。\n"
        '<<<提案\n{"欄の名前": {"value": "値", "from": "ai", "why": "理由"}, '
        '"choices": ["答えの候補", "…"]}\n提案>>>\n'
        f"今の段階で決める欄：\n{fields}\n"
        "ほかの段階の欄も、利用者の言葉から分かるものは案に入れてよい"
        f"（使える欄：{'、'.join(FIELDS)}）。"
        "choices は、あなたが聞いた質問への答えの候補（4つまで。なければ入れない）。"
        f"文面の型で使える差し込み項目：{placeholders}",
    ]
    return "\n\n".join(p for p in parts if p)


SOURCES = ("you", "ai", "ask")


def parse_reply_meta(
    text: str,
) -> tuple[str, dict[str, str], list[str], dict[str, dict[str, str]]]:
    """AI の答えを（返事, 欄の案, 答えの候補, 欄ごとの出どころと理由）に分ける。"""
    proposal: dict[str, str] = {}
    meta: dict[str, dict[str, str]] = {}
    choices: list[str] = []
    m = _PROPOSAL_RE.search(text)
    if m:
        try:
            raw = json.loads(m.group(1))
        except json.JSONDecodeError:
            raw = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k == "choices" and isinstance(v, list):
                    choices = [str(c)[:40] for c in v if str(c).strip()][:4]
                    continue
                if k not in FIELDS:
                    continue
                source, why = "ai", ""
                if isinstance(v, dict):
                    source = str(v.get("from") or "ai")
                    why = str(v.get("why") or "").strip()[:60]
                    v = v.get("value", "")
                if isinstance(v, (str, list)):
                    value = "\n".join(str(x) for x in v) if isinstance(v, list) else v
                    proposal[k] = value.strip()[:5000]
                    meta[k] = {"from": source if source in SOURCES else "ai", "why": why}
        text = _PROPOSAL_RE.sub("", text)
    return text.strip(), proposal, choices, meta


def parse_reply(text: str) -> tuple[str, dict[str, str], list[str]]:
    """AI の答えを（返事, 欄の案, 答えの候補）に分ける。"""
    reply, proposal, choices, _meta = parse_reply_meta(text)
    return reply, proposal, choices


# ---- 会話を進める --------------------------------------------------------------------------


def _edited_since_last_turn(conn: sqlite3.Connection, chat_id: int) -> list[str]:
    """前に AI に話しかけたあとで、人が直した欄。"""
    last_user = conn.execute(
        "SELECT MAX(id) FROM ai_chat_messages WHERE chat_id = ? AND role IN ('user', 'hidden')",
        (chat_id,),
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT text FROM ai_chat_messages WHERE chat_id = ? AND role = 'note' AND id > ?",
        (chat_id, last_user or 0),
    ).fetchall()
    names = {name: key for key, (name, _) in FIELDS.items()}
    out = []
    for (text,) in rows:
        m = re.match(r"あなたが「(.+?)」を直しました", str(text))
        if m and m.group(1) in names and names[m.group(1)] not in out:
            out.append(names[m.group(1)])
    return out


def say(
    conn: sqlite3.Connection,
    runner: airun.Runner,
    chat: Chat,
    text: str,
    clock: Clock = system_clock,
    show: bool = True,
) -> int:
    """利用者の言葉を AI に送る。AI の答えは refresh() で受け取る。"""
    text = text.strip()
    if not text:
        raise ValidationError("empty_message", "AI に伝えることを書いてください")
    if pending_run(conn, chat.id):
        raise StateError("ai_busy", "AI が考えています。答えが出てから送ってください")
    edited = _edited_since_last_turn(conn, chat.id)
    prompt = build_prompt(chat, text[:4000], edited)
    # 画面から自動で頼んだ言葉（次の段階へ など）は、会話に出さない
    add_message(conn, chat.id, "user" if show else "hidden", text[:4000], clock=clock)
    run_id = runner.start(
        chat.tool,
        "chat",
        screen="営業の設定を AI と決める",
        prompt=prompt,
        resume=chat.session_ref,
        readonly=True,
        read_urls_in=text[:4000] if show else "",
    )
    add_message(conn, chat.id, "ai", "", run_id=run_id, clock=clock)
    return run_id


def pending_run(conn: sqlite3.Connection, chat_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM ai_chat_messages m JOIN ai_runs r ON r.id = m.run_id"
        " WHERE m.chat_id = ? AND m.text = '' AND r.status = 'running'",
        (chat_id,),
    ).fetchone()
    return row is not None


def refresh(conn: sqlite3.Connection, chat: Chat, clock: Clock = system_clock) -> Chat:
    """終わった AI の答えを、会話と「決まった内容」に入れる。"""
    rows = conn.execute(
        "SELECT m.id, r.status, r.result, r.error, r.session_ref FROM ai_chat_messages m"
        " JOIN ai_runs r ON r.id = m.run_id"
        " WHERE m.chat_id = ? AND m.text = '' AND r.status != 'running'",
        (chat.id,),
    ).fetchall()
    for mid, status, result, error, session in rows:
        meta: dict[str, dict[str, str]] = {}
        if status == "done":
            reply, proposal, choices, meta = parse_reply_meta(str(result or ""))
            for k, v in proposal.items():
                if not v.strip() and str(chat.draft.get(k, "")).strip():
                    # 空の案で、入っている内容（人が直したものなど）を消さない
                    meta.pop(k, None)
                    continue
                chat.draft[k] = v
                chat.status[k] = "ai"
            reply = reply or "まとめました。"
        else:
            reply, choices = (
                str(error or "AI の答えを受け取れませんでした。もう一度送ってください"),
                [],
            )
        with conn:
            conn.execute(
                "UPDATE ai_chat_messages SET text = ?, choices = ?, proposal = ? WHERE id = ?",
                (
                    reply,
                    json.dumps(choices, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False) if meta else "",
                    mid,
                ),
            )
        if session and not chat.session_ref:
            chat.session_ref = str(session)
    if rows:
        _save(conn, chat, clock)
    return chat


def edit_field(
    conn: sqlite3.Connection, chat: Chat, key: str, value: str, clock: Clock = system_clock
) -> Chat:
    """人が「決まった内容」を直接直す。次に AI に話しかけるとき、AI に必ず伝わる。"""
    if key not in FIELDS:
        raise ValidationError("unknown_field", "直せない欄です")
    value = value.replace("\r\n", "\n").strip()[:5000]
    if chat.draft.get(key, "") == value:
        return chat
    chat.draft[key] = value
    chat.status[key] = "edited"
    _save(conn, chat, clock)
    add_message(
        conn,
        chat.id,
        "note",
        f"あなたが「{FIELDS[key][0]}」を直しました（AI にも伝えます）",
        clock=clock,
    )
    return chat


def set_stage(
    conn: sqlite3.Connection, chat: Chat, stage: int, clock: Clock = system_clock
) -> Chat:
    if not 0 <= stage < len(STAGES) or stage == chat.stage:
        return chat
    chat.stage = stage
    _save(conn, chat, clock)
    if stage in OPENERS:
        text, choices = OPENERS[stage]
        add_message(conn, chat.id, "ai", text, choices, clock=clock)
    return chat


# ---- 反映する ------------------------------------------------------------------------------


def _regions(value: str) -> list[str]:
    names = [n for n in re.split(r"[、,，・/／\s]+", value.strip()) if n]
    if not names or names == ["全国"]:
        return []
    bad = [n for n in names if n not in strategy_form.PREFECTURES]
    if bad:
        raise ValidationError(
            "invalid_region",
            f"地域に都道府県ではない名前があります：{'、'.join(bad)}",
            hint="「東京都、神奈川県」のように都道府県の名前で書くか、「全国」にしてください",
        )
    return names


def apply_stage(
    conn: sqlite3.Connection,
    chat: Chat,
    profile_dir: Path,
    strategy_dir: Path,
    clock: Clock = system_clock,
) -> int | None:
    """今の段階の欄を保存する（営業の設定は版として残る）。新しい版の番号を返す。"""
    keys = STAGES[min(chat.stage, len(STAGES) - 1)][1]
    return apply_fields(conn, chat, keys, profile_dir, strategy_dir, clock)


def apply_fields(
    conn: sqlite3.Connection,
    chat: Chat,
    keys: tuple[str, ...] | list[str],
    profile_dir: Path,
    strategy_dir: Path,
    clock: Clock = system_clock,
) -> int | None:
    """指定した欄を保存する（営業の設定は版として残る）。新しい版の番号を返す。"""
    version: int | None = None
    strategy_keys = [k for k in keys if k not in ("template", "signature")]
    if strategy_keys:
        current = strategy_form.read(strategy_dir)
        form: dict[str, str | list[str]] = {}
        for f in strategy_form.FIELDS:
            v = current.get(f.key)
            if f.kind in ("items", "categories"):
                form[f.key] = "\n".join(str(x) for x in v) if isinstance(v, list) else ""
            elif f.kind == "regions":
                form[f.key] = [str(x) for x in v] if isinstance(v, list) else []
            elif f.kind == "limits" and isinstance(v, dict):
                form["limits_subject"] = str(v["subject"])
                form["limits_body"] = str(v["body"])
            else:
                form[f.key] = str(v or "")
        for k in strategy_keys:
            value = chat.draft.get(k, "")
            if not str(value).strip() and k != "regions":
                continue  # 空のときは、今の内容のまま（実績がまだない、など）
            if k == "regions":
                form[k] = _regions(value)
            elif k == "categories":
                form[k] = normalize_categories(value)
            elif k == "instagram":
                form[k] = _instagram_rule(value)
            else:
                form[k] = value
        version = strategy_form.save(conn, profile_dir, strategy_dir, form, now=clock())
    if "template" in keys and chat.draft.get("template", "").strip():
        templates = strategy.list_templates(strategy_dir)
        # 「文面の型」の画面で開いていた型を直す（なければ最初の型）
        chosen = chat.draft.get(TEMPLATE_FILE_KEY, "")
        first = next(
            (t for t in templates if t.file == chosen), templates[0] if templates else None
        )
        _, v = strategy.save_template(
            conn,
            profile_dir,
            strategy_dir,
            file=first.file if first else None,
            name=first.name if first else "基本の型",
            target=first.target if first else "",
            body=chat.draft["template"],
            now=clock(),
        )
        version = v or version
    if "signature" in keys:
        settings_mod.set_value(conn, "sender_title", chat.draft.get("signature", "").strip())
    if "template" in keys and chat.draft.get("template", "").strip():
        from salesai import onboarding

        onboarding.mark(conn, onboarding.MAIL_KEY)  # はじめの準備：メールの文面を確かめた
    for k in keys:
        chat.status[k] = "saved"
    _save(conn, chat, clock)
    return version


# ---- まとめ（AI の案を、会話の中で確かめて保存する）------------------------------------------

#: 段階を進めたときに、AI に続きを頼む言葉（画面には出さない）
NEXT_REQUEST = (
    "（「{done}」を保存しました。続けて「{next}」について、"
    "さきほどまでの話から分かることで案を出し、足りないことを聞いてください）"
)
DONE_NOTE = "営業の設定がそろいました。変更の履歴に残っているので、いつでも戻せます。"


def normalize_categories(value: str) -> str:
    """区分を「名前: 表示名」の形にそろえる。

    名前がない行には c1・c2… を付ける（利用者には見せない）。「A / B」は2つに分ける。
    """
    used: set[str] = set()
    rows: list[tuple[str | None, str]] = []
    for line in re.split(r"\s*[/／]\s*|\n", value):
        line = line.strip().lstrip("-・*").strip()
        if not line:
            continue
        name, sep, label = line.partition(":")
        if not sep:
            name, sep, label = line.partition("：")
        if sep and re.fullmatch(r"[a-z][a-z0-9_]{0,30}", name.strip()) and name.strip() != "unset":
            used.add(name.strip())
            rows.append((name.strip(), label.strip()))
        else:
            rows.append((None, line))
    out, n = [], 0
    for name, label in rows:
        if name is None:
            n += 1
            while f"c{n}" in used:
                n += 1
            name = f"c{n}"
            used.add(name)
        out.append(f"{name}: {label}")
    return "\n".join(out)


def display_value(key: str, value: str) -> str:
    """画面に出す形。区分は「school: 表示名」の内部の名前を隠して、表示名だけにする。"""
    if key != "categories":
        return value
    lines = []
    for line in value.splitlines():
        name, sep, label = line.partition(":")
        if not sep:
            name, sep, label = line.partition("：")
        lines.append(
            label.strip() if sep and re.fullmatch(r"\s*[a-z][a-z0-9_]*\s*", name) else line
        )
    return "\n".join(lines)


def _meta(m: dict[str, Any]) -> dict[str, dict[str, str]]:
    raw = m.get("proposal") or ""
    try:
        meta = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}
    return meta if isinstance(meta, dict) else {}


def pending_keys(chat: Chat) -> list[str]:
    """まだ保存していない欄（AI の案と、人が直したもの）。段階の順。"""
    return [k for _name, keys in STAGES for k in keys if chat.status.get(k) in ("ai", "edited")]


def with_cards(chat: Chat, msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """会話に、まとめ（card）を付ける。

    まとめは1つだけで、いちばん新しい AI の返事に付く。中身は、まだ保存していない欄すべて
    （どの返事で出た案でも）。欄ごとの出どころと理由は、その欄をいちばん新しく出した返事のもの。
    """
    info: dict[str, dict[str, str]] = {}
    last_ai = None
    for m in msgs:
        meta = _meta(m)
        for k, v in meta.items():
            if k in FIELDS and isinstance(v, dict):
                info[k] = {"from": str(v.get("from", "ai")), "why": str(v.get("why", ""))}
        m["card"] = None
        if m["role"] == "ai" and m.get("text"):
            last_ai = m
    keys = pending_keys(chat)
    if last_ai is not None and keys:
        rows = [
            {
                "key": k,
                "name": FIELDS[k][0],
                "value": chat.draft.get(k, ""),
                "shown": display_value(k, chat.draft.get(k, "")),
                "status": chat.status.get(k, "ai"),
                "from": info.get(k, {}).get("from", "ai"),
                "why": info.get(k, {}).get("why", ""),
            }
            for k in keys
        ]
        title = "・".join(name for name, ks in STAGES if any(k in ks for k in keys))
        last_ai["card"] = {"rows": rows, "title": title, "mail": "template" in keys}
    return msgs


def sections(chat: Chat) -> list[dict[str, Any]]:
    """段階ごとの状態（画面の上と、右の「決まったこと」に出す）。

    draft：AI の案や直した欄があって、まだ保存していない / saved：済んだ / todo：まだ
    """
    done = chat_done(chat)
    out = []
    for i, (name, keys) in enumerate(STAGES):
        filled = [k for k in keys if str(chat.draft.get(k, "")).strip()]
        items = [
            (FIELDS[k][0], display_value(k, str(chat.draft.get(k, "")).strip())) for k in filled
        ]
        fields = [
            {
                "key": k,
                "name": FIELDS[k][0],
                "value": str(chat.draft.get(k, "")).strip(),
                "shown": display_value(k, str(chat.draft.get(k, "")).strip()),
                "status": chat.status.get(k, "saved"),
            }
            for k in keys
        ]
        if any(chat.status.get(k) in ("ai", "edited") for k in keys):
            state = "draft"
        elif items and (i < chat.stage or done):
            state = "saved"
        else:
            state = "todo"
        out.append(
            {
                "index": i,
                "name": name,
                "state": state,
                "now": i == chat.stage and not done,
                "values": items,
                "fields": fields,
            }
        )
    return out


def chat_done(chat: Chat) -> bool:
    return chat.status.get("_done") == "1"


def save_card(
    conn: sqlite3.Connection,
    runner: airun.Runner,
    chat: Chat,
    profile_dir: Path,
    strategy_dir: Path,
    clock: Clock = system_clock,
) -> int | None:
    """まとめ（まだ保存していない欄すべて）を保存する。今の段階がそろったら、次の段階に進み、
    AI に続きを頼む。"""
    if pending_run(conn, chat.id):
        raise StateError("ai_busy", "AI が考えています。答えが出てから押してください")
    keys = pending_keys(chat)
    if not keys:
        raise ValidationError("no_card", "保存できるまとめがありません")
    names = "・".join(name for name, ks in STAGES if any(k in ks for k in keys))
    version = apply_fields(conn, chat, keys, profile_dir, strategy_dir, clock)
    add_message(
        conn,
        chat.id,
        "saved",
        f"{names}を保存しました" + (f"（営業の設定 v{version}）" if version else ""),
        clock=clock,
    )
    stage_keys = STAGES[min(chat.stage, len(STAGES) - 1)][1]
    if any(chat.status.get(k) in ("ai", "edited") for k in stage_keys):
        return version
    done_name = STAGES[chat.stage][0]
    if chat.stage < len(STAGES) - 1:
        chat.stage += 1
        _save(conn, chat, clock)
        nxt = STAGES[chat.stage][0]
        request = (
            DRAFT_REQUEST
            if chat.stage == MAIL_STAGE
            else NEXT_REQUEST.format(done=done_name, next=nxt)
        )
        say(conn, runner, chat, request, clock, show=False)
    elif not chat_done(chat):
        chat.status["_done"] = "1"
        _save(conn, chat, clock)
        add_message(conn, chat.id, "done", DONE_NOTE, clock=clock)
    return version


def revise_mail(
    conn: sqlite3.Connection,
    runner: airun.Runner,
    chat: Chat,
    strategy_dir: Path,
    clock: Clock = system_clock,
    template_file: str = "",
) -> None:
    """「文面の型」の画面から、AI と相談して文面を直す。今の文面の型を読み直して、AI に案を頼む。

    template_file は画面で開いていた型（空なら最初の型）。保存もその型に入る。
    """
    if pending_run(conn, chat.id):
        return
    current = current_values(conn, strategy_dir)
    templates = strategy.list_templates(strategy_dir)
    chosen = next(
        (t for t in templates if t.file == template_file), templates[0] if templates else None
    )
    if chosen is not None:
        if chat.draft.get(TEMPLATE_FILE_KEY, templates[0].file) != chosen.file:
            chat.status["template"] = "saved"  # 別の型に切り替えたら、前の型の直しかけは使わない
        current["template"] = chosen.body.strip()
        chat.draft[TEMPLATE_FILE_KEY] = chosen.file
    for k in ("template", "signature"):
        if chat.status.get(k, "saved") == "saved":
            chat.draft[k] = current.get(k, "")
    chat.stage = MAIL_STAGE
    _save(conn, chat, clock)
    if chosen is not None and len(templates) > 1:
        add_message(conn, chat.id, "note", f"文面の型「{chosen.name}」を直します", clock=clock)
    say(conn, runner, chat, REVISE_REQUEST, clock, show=False)


def fix_field(
    conn: sqlite3.Connection,
    chat: Chat,
    key: str,
    value: str,
    profile_dir: Path,
    strategy_dir: Path,
    clock: Clock = system_clock,
) -> int | None:
    """「決まったこと」から1つの欄を直して、すぐ保存する（版として残る）。

    次の会話で AI に伝わる。
    """
    if key not in FIELDS:
        raise ValidationError("unknown_field", "直せない欄です")
    value = value.replace("\r\n", "\n").strip()[:5000]
    if chat.draft.get(key, "") == value and chat.status.get(key) == "saved":
        return None
    old = (chat.draft.get(key, ""), chat.status.get(key, "saved"))
    chat.draft[key] = value
    try:
        version = apply_fields(conn, chat, [key], profile_dir, strategy_dir, clock)
    except Exception:
        chat.draft[key], chat.status[key] = old
        _save(conn, chat, clock)
        raise
    add_message(
        conn,
        chat.id,
        "note",
        f"あなたが「{FIELDS[key][0]}」を直しました（保存しました。AI にも伝えます）",
        clock=clock,
    )
    return version


def unsaved(chat: Chat) -> list[str]:
    """今の段階で、まだ反映していない欄。"""
    keys = STAGES[min(chat.stage, len(STAGES) - 1)][1]
    return [k for k in keys if chat.status.get(k, "saved") != "saved"]


def mail_preview(conn: sqlite3.Connection, chat: Chat) -> str:
    """文面の型と署名で、実際に送られる形の見本を作る（相手は架空の会社）。"""
    return preview_from(conn, chat.draft.get("template", ""), chat.draft.get("signature", ""))


def preview_from(conn: sqlite3.Connection, template: str, title: str) -> str:
    """文面の型と部署・役職から、送られる形の見本を作る（相手は架空の会社）。"""
    template = template.strip()
    if not template:
        return ""
    cfg = settings_mod.load_send_settings(conn)
    sender = cfg.sender
    from dataclasses import replace

    sender = replace(sender, title=title.strip())
    sample = {
        "company": "株式会社サンプル商事",
        "industry": "（業種）",
        "region": "（地域）",
        "memo": "（調べたこと）",
        "sender_name": sender.name or "（名前）",
        "sender_company": sender.company or "（会社名）",
        "owner_name": "（代表者名）",
        "business": "（相手の事業内容）",
    }
    body = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: sample.get(m.group(1), m.group(0)), template)
    return body + rules.build_footer(sender, "（送信アドレス）")
