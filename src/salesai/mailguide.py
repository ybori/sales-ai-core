# ruff: noqa: E501  （決まりの文は、AI に渡すそのままの形で読めるよう1行ずつ書く）
"""新規開拓メールの決まり（AI が文面を作るときに守る）と、送る前の自動の点検。

決まりは、公開されている調査を読んでまとめた（主な出典）:

- 売り込みから入らない・依頼は関心を問う1つ・短く
  https://www.gong.io/blog/this-surprising-cold-email-cta-will-help-you-book-a-lot-more-meetings
  https://www.gong.io/resources/labs/does-cold-email-even-work-any-more-heres-what-the-data-says/
- 誇張（ROI・何倍）を避ける https://www.gong.io/blog/how-to-write-a-sales-email
- 追いかけは少なく・送る数を絞る https://hunter.io/the-state-of-cold-email-2025
- 日本の受け手が嫌うこと（無関係な提案・定型文・根拠のなさ・件名の「無料」「至急」「重要」）
  https://www.businessinsider.jp/article/2607-rakus-sales-email-data/
- 名乗り・件名の長さ・催促に読める結び https://atsoho.com/blog/sales-email-new-business-examples

文面の中身（相手のこと）は AI が書く。ここは、どの相手にも当てはまる書き方の決まりだけを持つ。
"""

from __future__ import annotations

import re

#: AI が文面（型・1社ずつの文面）を作るときに守る決まり
RULES = """\
新規開拓メールの決まり:
1. 最初の2文は相手の話にする。自社の紹介や商品の説明から始めない。名乗りは「初めてご連絡いたします。〇〇の△△です。」の1文だけ。
2. 連絡した理由として、その会社を調べて分かった事実を1つ書く（サイトで見た取り組み・施工事例・メニューなど）。その会社でしか成り立たない一文にする。調べていない事実は書かない。
3. その事実から考えられる困りごとを1つだけ、断定せずに添える（「〜ではありませんか」ではなく「〜の方も多いと伺います」程度）。
4. できることは1〜2文。同じ業種での実績を、数字つきの事実で書く（件数・期間・成果）。使える実績にないことは書かない。「必ず」「何倍」「ROI」のような誇張や保証はしない。
5. 依頼は1つだけ。日時は指定せず、関心を問う軽い一問で終える（例：「事例を1枚お送りしてもよろしいでしょうか」）。料金は初回のメールに書かない。
6. 本文は 250〜400 字。スマホの1画面に収まるよう、段落を短くする。
7. 件名は 25 字前後。相手にとっての具体的な中身を書き、「ご挨拶」「ご案内」だけにしない。「無料」「至急」「重要」、■★【】！などの飾りを使わない。
8. 「いつもお世話になっております」「ご返信をお待ちしております」を使わない。敬語を重ねすぎない。
"""

#: 型（どの相手にも使う骨組み）を作るときの決まり（RULES に足す）
TEMPLATE_RULES = """\
文面の型の作り方:
- 型には本文だけを書く。差し込み項目（{{company}} など）と、1社ずつ AI が書く部分の指示（（ ）で囲む）で作る。
- 調べた事実の一文は「（調べた事実を1つ。その会社でしか成り立たない一文）」のような（ ）の指示にする。{{memo}} をそのまま差し込まない（調査メモは文章ではないため）。
- 最初は、切り口の違う3つの案を考える（A 相手の困りごとから / B 同業での実績から / C 手軽な次の一歩から）。いちばん合う1つを文面の型の案にし、残り2つの切り口を選択肢に出す（選ばれたら、その切り口で作り直す）。
- 実績に数字がない・初回に出せる手軽な次の一歩（事例の資料・簡単な診断など）が決まっていないときは、案を出す前に1つずつ聞く。
- 案を出す前に、下の点検の項目を自分で確かめ、満たしていなければ直してから出す。
"""

#: 案を出す前に AI が自分で確かめる項目
SELF_CHECK = """\
出す前の点検（すべて「はい」になるまで直す）:
- 最初の2文は、自社の紹介ではなく相手の話か
- 調べた事実の一文は、その会社でしか成り立たない内容か
- 依頼は1つで、日時を指定せず関心を問う形か
- 本文は 400 字以内で、段落は短いか
- 誇張・保証・倍率の表現はないか。実績は使える実績にある事実か
- 件名は 25 字前後で、飾りや「無料」「至急」「重要」はないか
- ほかの会社の名前が残っていないか
"""


def guide(for_template: bool = False) -> str:
    """AI に渡す決まり（型を作るときは、型の作り方も足す）。"""
    parts = [RULES, TEMPLATE_RULES if for_template else "", SELF_CHECK]
    return "\n".join(p for p in parts if p)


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
)
_TIMES_RE = re.compile(r"\d+(?:\.\d+)?\s*倍")


def check(subject: str, body: str) -> list[str]:
    """送る前の自動の点検。直したほうがよい点を返す（送るのは止めない）。"""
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
    if _TIMES_RE.search(text):
        out.append("「何倍」のような効果の誇示は避けます")
    return out
