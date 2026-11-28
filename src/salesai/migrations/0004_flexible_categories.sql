-- salesai: foreign_keys=off
-- 0004: ターゲットの区分を、利用者ごとにプロファイルで決められるようにする。
-- 区分の値の CHECK 制約（固定の4区分）を外す。SQLite では制約だけを外せないため、
-- 外部キーを止めた状態で leads を作り直す（SQLite の推奨手順）。データはそのまま移す。

CREATE TABLE leads_new (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    domain TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    email TEXT,
    form_url TEXT,
    source_url TEXT NOT NULL,
    memo TEXT NOT NULL DEFAULT '',
    eligibility TEXT NOT NULL CHECK (eligibility IN ('ok', 'no_solicit', 'captcha', 'no_contact', 'excluded')),
    eligibility_evidence TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'unset',
    owner_name TEXT,
    business TEXT NOT NULL DEFAULT '',
    instagram_url TEXT,
    other_sns TEXT NOT NULL DEFAULT '',
    sns_activity TEXT,
    revenue TEXT,
    employees TEXT,
    stores TEXT,
    fit_score INTEGER CHECK (fit_score IS NULL OR fit_score BETWEEN 0 AND 100),
    fit_reason TEXT NOT NULL DEFAULT '',
    similarity_score INTEGER CHECK (similarity_score IS NULL OR similarity_score BETWEEN 0 AND 100),
    similarity_reason TEXT NOT NULL DEFAULT '',
    evidence_urls TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    client_eval TEXT CHECK (client_eval IS NULL OR client_eval IN ('want', 'conditional', 'no')),
    client_eval_note TEXT NOT NULL DEFAULT '',
    deal_status TEXT NOT NULL DEFAULT 'none'
        CHECK (deal_status IN ('none', 'replied', 'meeting_set', 'proposal', 'won', 'lost')),
    next_action TEXT NOT NULL DEFAULT '',
    deal_note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web', 'instagram')),
    email_source_url TEXT
);

INSERT INTO leads_new (
    id, company, domain, url, industry, region, size, email, form_url, source_url, memo,
    eligibility, eligibility_evidence, created_at, updated_at, category, owner_name, business,
    instagram_url, other_sns, sns_activity, revenue, employees, stores, fit_score, fit_reason,
    similarity_score, similarity_reason, evidence_urls, verified, client_eval, client_eval_note,
    deal_status, next_action, deal_note, source, email_source_url
)
SELECT
    id, company, domain, url, industry, region, size, email, form_url, source_url, memo,
    eligibility, eligibility_evidence, created_at, updated_at, category, owner_name, business,
    instagram_url, other_sns, sns_activity, revenue, employees, stores, fit_score, fit_reason,
    similarity_score, similarity_reason, evidence_urls, verified, client_eval, client_eval_note,
    deal_status, next_action, deal_note, source, email_source_url
FROM leads;

DROP TABLE leads;
ALTER TABLE leads_new RENAME TO leads;
CREATE INDEX idx_leads_category ON leads(category);
CREATE INDEX idx_leads_instagram ON leads(instagram_url);
