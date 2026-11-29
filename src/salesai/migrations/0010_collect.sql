-- 0010: リスト収集の効率化（2026-11-29）
-- lead_rejects：調べて外した会社（ドメインと理由だけ。個人情報は残さない）。翌日に同じ会社を調べ直さない
-- lead_candidates：一覧ページなどからまとめて取った、まだ確かめていない候補
-- search_log：試した検索語・一覧ページと、そこから送信対象が何件できたか（探し方を学ぶ）
-- leads.source_kind / source_list：そのリードを見つけた探し方（search / list / instagram）と、その検索語や一覧ページ
CREATE TABLE lead_rejects (
    domain TEXT PRIMARY KEY,
    company TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL,
    source_list TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE lead_candidates (
    domain TEXT PRIMARY KEY,
    company TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT '',
    source_list TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',          -- new / checked
    created_at TEXT NOT NULL
);

CREATE TABLE search_log (
    id INTEGER PRIMARY KEY,
    query TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'search',
    found INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

ALTER TABLE leads ADD COLUMN source_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN source_list TEXT NOT NULL DEFAULT '';
