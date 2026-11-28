-- 0001: 初期スキーマ（開発ドキュメント 3.5）
-- 時刻はすべて UTC の ISO 8601 文字列（例: 2026-11-27T01:23:45+00:00）で持つ。

CREATE TABLE leads (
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
    updated_at TEXT NOT NULL
);

CREATE TABLE drafts (
    id INTEGER PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads(id),
    channel TEXT NOT NULL CHECK (channel IN ('email', 'form')),
    subject_ai TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_ai TEXT NOT NULL,
    body_final TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN
        ('draft', 'approved', 'rejected', 'redo_requested', 'sending', 'sent', 'failed')),
    strategy_version INTEGER NOT NULL,
    redo_comment TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_drafts_status ON drafts(status);
CREATE INDEX idx_drafts_lead ON drafts(lead_id);

CREATE TABLE accounts (
    id INTEGER PRIMARY KEY,
    address TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('gmail', 'smtp')),
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    security TEXT NOT NULL DEFAULT 'ssl' CHECK (security IN ('ssl', 'starttls', 'plain')),
    imap_host TEXT NOT NULL DEFAULT '',
    imap_port INTEGER NOT NULL DEFAULT 993,
    imap_security TEXT NOT NULL DEFAULT 'ssl' CHECK (imap_security IN ('ssl', 'plain')),
    daily_cap INTEGER NOT NULL,
    warmup_stage INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE sends (
    id INTEGER PRIMARY KEY,
    draft_id INTEGER NOT NULL UNIQUE REFERENCES drafts(id),
    account_id INTEGER REFERENCES accounts(id),
    channel TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('pending', 'sent', 'failed', 'skipped')),
    error TEXT NOT NULL DEFAULT '',
    message_id TEXT,
    body_hash TEXT NOT NULL DEFAULT '',
    strategy_version INTEGER NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    recipient_domain TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL
);
CREATE INDEX idx_sends_sent_at ON sends(sent_at);
CREATE INDEX idx_sends_message_id ON sends(message_id);

CREATE TABLE replies (
    id INTEGER PRIMARY KEY,
    send_id INTEGER REFERENCES sends(id),
    account_id INTEGER REFERENCES accounts(id),
    imap_uid TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL CHECK (kind IN ('reply', 'unsubscribe', 'bounce', 'auto')),
    snippet TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    UNIQUE (account_id, imap_uid)
);

CREATE TABLE suppressions (
    id INTEGER PRIMARY KEY,
    value TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('email', 'domain')),
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (value, kind)
);

CREATE TABLE form_maps (
    id INTEGER PRIMARY KEY,
    lead_id INTEGER NOT NULL UNIQUE REFERENCES leads(id),
    fields_json TEXT NOT NULL,
    char_limit INTEGER,
    checked_at TEXT NOT NULL
);

CREATE TABLE strategy_versions (
    version INTEGER PRIMARY KEY,
    git_commit TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
