-- 0009: AI と会話して営業の設定を決める（2026-11-29）
-- 会話は AI ツールの「続きから再開」で続ける。そのための会話の番号を ai_runs.session_ref に残す。
-- ai_chats.draft は、まだ反映していない「決まった内容」（AI の案と、人が直した内容）。
-- ai_chats.status は、欄ごとの状態（saved：反映済み / ai：AI の案 / edited：人が直した）。
ALTER TABLE ai_runs ADD COLUMN session_ref TEXT NOT NULL DEFAULT '';

CREATE TABLE ai_chats (
    id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    stage INTEGER NOT NULL DEFAULT 0,
    session_ref TEXT NOT NULL DEFAULT '',
    draft TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE ai_chat_messages (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL REFERENCES ai_chats(id),
    role TEXT NOT NULL,              -- user / ai / note
    text TEXT NOT NULL DEFAULT '',
    choices TEXT NOT NULL DEFAULT '',
    run_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX ai_chat_messages_chat ON ai_chat_messages(chat_id);
