# ruff: noqa: E501  （決まりの文は、AI に渡すそのままの形で読めるよう1行ずつ書く）
"""新規開拓メールの決まり（AI が文面を作るときに守る）と、送る前の自動の点検。

決まりは、公開されている調査を読んでまとめた（主な出典）:

- 日本の受け手が嫌うこと（無関係な提案・長くて要点が分からない・根拠のなさ・定型文・
  件名の「無料」「至急」「重要」）と、返事につながるもの（すぐ役立つ資料・相手に合わせた内容・
  同業の事例・料金の分かりやすさ）
  https://www.businessinsider.jp/article/2607-rakus-sales-email-data/
- 書く順番（あいさつと名乗り → 連絡した理由 → 提案 → 次の一歩）・「初めてご連絡いたします」・
  避ける言い回し https://atsoho.com/blog/sales-email-new-business-examples
- 初回で面談を求めすぎない・押しつけと感じると離れる https://forbesjapan.com/articles/detail/94681
- 依頼は関心を問う1つ・誇張しない
  https://www.gong.io/blog/this-surprising-cold-email-cta-will-help-you-book-a-lot-more-meetings
  https://www.gong.io/blog/how-to-write-a-sales-email
- 追いかけは少なく・送る数を絞る https://hunter.io/the-state-of-cold-email-2025

文面の中身（相手のこと）は AI が書く。ここは、どの相手にも当てはまる書き方の決まりだけを持つ。
"""

from __future__ import annotations

import re
import unicodedata

#: AI が文面（型・1社ずつの文面）を作るときに守る決まり
RULES = """\
新規開拓メールの決まり（日本の初めての取引先に、失礼がなく押しつけがましくない文面にする）:
1. 順番は「宛名 → あいさつと名乗り → 連絡した理由 → できること → 次の一歩 → 結び」。あいさつは「初めてご連絡いたします。」、名乗りは「〇〇の△△と申します。」に、何をしている者かを1文で添える。
2. 連絡した理由として、その会社を調べて分かった事実を1つ、良いと感じた点として書く（サイトで見た施工事例・取り組み・メニューなど）。その会社でしか成り立たない一文にする。相手の欠点や足りない所を指摘しない。調べていない事実は書かない。
3. 困りごとは、相手のことと決めつけず、業界でよく聞く声として書く（「〜というお声をよく伺います」）。「貴社は〜できていない」のような書き方をしない。
4. できることは1〜2文。同じ業種での実績を、事実で控えめに書く（「お手伝いしてまいりました」）。使える実績にないことは書かない。件数・社数などの数字は、使える実績の数字と単位のまま書く（「件」を「社」に変えない）。「必ず」「何倍」「ROI」「圧倒的」のような誇張や保証はしない。
5. 次の一歩は1つだけ。日時や面談は求めず、すぐ役立つ資料（同業の事例・料金の目安など）を送ってよいかを聞く。相手のサイトの改善点や診断のような、頼まれていない評価の申し出はしない。料金を書くなら、資料に目安があると伝える程度にする。
6. 結びの前に、断りやすい一文を入れる（「ご不要でしたら、ご返信には及びません。」）。結びは「何卒よろしくお願いいたします。」。
7. 本文は 250〜400 字。スマホの1画面に収まるよう、段落を短くする。
8. 件名は 25 字前後。相手にとっての具体的な中身を書き、「ご挨拶」「ご案内」だけにしない。「無料」「至急」「重要」、■★【】！などの飾りを使わない。
9. 「いつもお世話になっております」「ぜひ一度お会いしたく」「ご返信をお待ちしております」を使わない。敬語を重ねすぎない（「させていただきます」を続けない）。
"""

#: 型（どの相手にも使う骨組み）を作るときの決まり（RULES に足す）
TEMPLATE_RULES = """\
文面の型の作り方:
- 型には本文だけを書く。差し込み項目（{{company}} など）と、1社ずつ AI が書く部分の指示（（ ）で囲む）で作る。
- 連絡した理由の一文は「（その会社のサイトで見た事実を1つ、良いと感じた点として。その会社でしか成り立たない一文）」のような（ ）の指示にする。{{memo}} をそのまま差し込まない（調査メモは文章ではないため）。
- 最初は、切り口の違う3つの案を考える（A 業界でよく聞く困りごとから / B 同業でのお手伝いの事例から / C すぐ役立つ資料の申し出から）。いちばん合う1つを文面の型の案にし、残り2つの切り口を選択肢に出す（選ばれたら、その切り口で作り直す）。
- 同業での実績・初回に送れる資料（事例・料金の目安など）が分からないときは、案を出す前に1つずつ聞く。
- 案を出す前に、下の点検の項目を自分で確かめ、満たしていなければ直してから出す。
"""

#: 案を出す前に AI が自分で確かめる項目
SELF_CHECK = """\
出す前の点検（すべて「はい」になるまで直す）:
- 「初めてご連絡いたします」と名乗りから始まり、何をしている者かが1文で分かるか
- 連絡した理由は、その会社でしか成り立たない事実で、良いと感じた点として書いているか
- 相手の欠点の指摘や、頼まれていない評価（改善点・診断）の申し出がないか
- 次の一歩は1つで、面談や日時を求めず、資料を送ってよいかを聞く形か
- 断りやすい一文があるか
- 本文は 400 字以内で、段落は短いか
- 誇張・保証・倍率の表現はないか。実績は使える実績にある事実か
- 件名は 25 字前後で、飾りや「無料」「至急」「重要」はないか
- ほかの会社の名前が残っていないか
"""


def guide(for_template: bool = False) -> str:
    """AI に渡す決まり（型を作るときは、型の作り方も足す）。"""
    parts = [RULES, TEMPLATE_RULES if for_template else "", SELF_CHECK]
    return "\n".join(p for p in parts if p)


def self_intro(company: str, name: str) -> str:
    """名乗りの決まり（送信者情報から。空のときに仮の名前を作らせない）。"""
    company, name = company.strip(), name.strip()
    if company and name:
        return f"名乗り: 「{company}の{name}と申します。」と書く。"
    if name:
        return f"名乗り: 「{name}と申します。」と書く（会社名は設定されていないので書かない）。"
    return (
        "名乗り: 送信者の名前がまだ設定されていない。名前は書かず、"
        "「初めてご連絡いたします。」のあとに、何をしている者かだけを1文で書く"
        "（「〜のお手伝いをしております。」）。仮の名前や「〜担当」のような名乗りを作らない"
        "（送るときは、末尾に送信者情報が必ず付く）。"
    )


def _squash(text: str) -> str:
    """全角・半角と空白の違いをならす。"""
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", text))


def has_intro(body: str, company: str, name: str) -> bool:
    """本文に名乗り（「〇〇の△△」。会社名がなければ「△△」）があるか。空白と全角・半角の違いは見ない。"""
    intro = f"{company}の{name}" if company.strip() else name
    return _squash(intro) in _squash(body)


SUBJECT_SOFT_MAX = 30
BODY_SOFT_MAX = 400
_NG_SUBJECT_WORDS = ("無料", "至急", "重要")
_DECOR_RE = re.compile(r"[■□★☆◆◇【】！!]")
_NG_BODY = (
    ("お世話になっております", "初めての相手に「お世話になっております」は使いません"),
    ("返信をお待ちして", "「ご返信をお待ちしております」は催促に読めます"),
    ("必ず", "「必ず」は保証に読めます"),
    ("絶対", "「絶対」は保証に読めます"),
    ("ROI", "ROI のような効果の誇示は避けます"),
    ("圧倒的", "「圧倒的」は誇張に読めます"),
    ("お会いしたく", "初めての相手に面談を求めると、押しつけに読めます"),
    ("改善点", "頼まれていない改善点の申し出は、偉そうに読めます"),
    ("突然のご連絡", "「初めてご連絡いたします」のほうが柔らかく読めます"),
)
_TIMES_RE = re.compile(r"\d+(?:\.\d+)?\s*倍")


def check(
    subject: str, body: str, *, messaging: str | None = None, about_lead: str = ""
) -> list[str]:
    """送る前の自動の点検。直したほうがよい点を返す（送るのは止めない）。

    messaging（messaging.md の中身）を渡すと、自社の実績の数字も確かめる。
    """
    out: list[str] = []
    subject = subject.strip()
    if len(subject) > SUBJECT_SOFT_MAX:
        out.append(f"件名が長めです（{len(subject)} 字。25 字前後に）")
    for w in _NG_SUBJECT_WORDS:
        if w in subject:
            out.append(f"件名の「{w}」は読まれにくくなります")
    if _DECOR_RE.search(subject):
        out.append("件名の記号の飾りは外します")
    text = body.strip()
    n = len(re.sub(r"\s", "", text))
    if n > BODY_SOFT_MAX:
        out.append(f"本文が長めです（{n} 字。400 字以内に）")
    for word, why in _NG_BODY:
        if word in text:
            out.append(why)
    if _TIMES_RE.search(text) or _TIMES_RE.search(subject):
        out.append("「何倍」のような効果の誇示は避けます")
    if messaging is not None:
        out += check_numbers(f"{subject}\n\n{body}", messaging, about_lead)
    return out


# ---- 自社の実績の数字 -----------------------------------------------------------------------

#: 数字と照らし合わせる messaging.md の見出し
FACT_HEADINGS = ("使える実績", "提供サービス")
#: 実績の数（「1社ずつ」は数ではない）
_FIGURE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?[千万億]?)\s*(件|社|名|人|店|校|年|%|倍)(?!ずつ)")
#: この言葉がある文だけを、自社の実績の文として見る
_TRACK_RECORD_RE = re.compile(r"これまで|実績|お手伝い|制作|支援|導入")
#: 自分たちのことだと分かる言葉
_OURS_RE = re.compile(
    r"弊社|当社|当方|小社|私ども|わたくしども|私たち|当サービス|お手伝い"
    r"|(?:制作|支援|導入)(?:させ|いたし|いただ)|(?:し|がけ)てまいり|してきました"
)
#: 相手のことを書いていなければ、自分たちのことと読める言葉
_OURS_SOFT_RE = re.compile(r"(?:制作|支援|導入)し")
_THEY = r"(?:貴(?:[社店院校園所塾]|事務所|法人|団体|サロン|スクール|教室)|御[社店院校])(?:様)?"
#: 相手のことを言う言葉（「貴社と同じ」「貴社のような」は、自社の実績を言う前置き）
_THEIRS_RE = re.compile(
    rf"{_THEY}(?!と同|と近|のような|に似|同様)|拝見|拝読|感銘|お持ち|いらっしゃ"
    r"|手[がか掛]けられ|てこられ|ておられ|続けられ|創業|設立|開業"
)
#: 相手が主語のとき（「貴社では、…」）は、次の「、」のあとも相手のこと
_THEIR_TOPIC_RE = re.compile(rf"{_THEY}(?:は|が|も|では|には|におかれ)")


def _figures(text: str) -> list[str]:
    """「12件」「1000社」のような数字と単位（全角・半角と桁区切りの違いはならす）。"""
    text = re.sub(r"(?<=\d),(?=\d)", "", unicodedata.normalize("NFKC", text))
    text = re.sub(r"1([件社名人店校])1\1", "", text)  # 「1社1社」は数ではない
    return [a + b for a, b in _FIGURE_RE.findall(text)]


def _sentences(text: str) -> list[str]:
    """文に分ける。文の途中の改行はつなげ、空行と箇条書きの行では分ける。"""
    text = re.sub(r"\r\n?", "\n", unicodedata.normalize("NFKC", text))
    text = re.sub(r"\n(?=\s*[・●○■□◆◇*-])", "\n\n", text)
    parts = re.split(r"[。!?]|\n\s*\n", text)
    return [re.sub(r"\s*\n\s*", "", p).strip() for p in parts if p.strip()]


def _facts(messaging: str) -> set[str]:
    """messaging.md の「使える実績」「提供サービス」に書かれた数字と単位。"""
    text = re.sub(r"<!--.*?-->", "", messaging, flags=re.DOTALL)  # 書き方の例は読まない
    found: set[str] = set()
    for h in FACT_HEADINGS:
        m = re.search(rf"^##\s+{h}\s*$(.*?)(?=^##\s|\Z)", text, re.MULTILINE | re.DOTALL)
        found |= set(_figures(m.group(1))) if m else set()
    return found


def _our_figures(sentence: str, about_lead: set[str]) -> list[str]:
    """自社の実績の文から、相手のことを書いた数字を除いた数字。"""
    out: list[str] = []
    their_topic = False
    for clause in sentence.split("、"):
        theirs = bool(_THEIRS_RE.search(clause))
        ours = bool(_OURS_RE.search(clause) or (not theirs and _OURS_SOFT_RE.search(clause)))
        if ours:
            their_topic = False
        elif _THEIR_TOPIC_RE.search(clause):
            their_topic = True
        if ours or not (theirs or their_topic):
            out += [f for f in _figures(clause) if ours or f not in about_lead]
    return out


def check_numbers(text: str, messaging: str, about_lead: str = "") -> list[str]:
    """自社の実績の数字が、営業の設定（使える実績・提供サービス）にあるかを確かめる。

    about_lead は相手について調べた内容。そこにある数字は、相手のこととして扱う
    （「お手伝い」など、自分たちのことを言う言葉と一緒に書かれているときを除く）。
    """
    known = _facts(messaging)
    lead_figures = set(_figures(about_lead))
    left = [
        f
        for s in _sentences(text)
        if _TRACK_RECORD_RE.search(s)
        for f in _our_figures(s, lead_figures)
        if f not in known
    ]
    if not left:
        return []
    return [
        f"実績の数字「{'・'.join(dict.fromkeys(left))}」が、営業の設定の"
        "「使える実績」「提供サービス」にありません。数字と単位を設定に合わせます"
    ]
