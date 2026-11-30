-- 0011: 右下の AI を、その場で続けて話せる会話にする（2026-11-30）
-- 質問には読むだけで答え、作業（設定を変える・リストを集めるなど）は、利用者が「実行する」を
-- 押してから行う。action は AI が確かめてきた作業の中身、done_run_id はそれを行った作業。
CREATE TABLE ai_help_threads (
    id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    session_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE ai_help_messages (
    id INTEGER PRIMARY KEY,
    thread_id INTEGER NOT NULL REFERENCES ai_help_threads(id),
    role TEXT NOT NULL,              -- user / ai / note
    text TEXT NOT NULL DEFAULT '',
    screen TEXT NOT NULL DEFAULT '',
    run_id INTEGER,
    action TEXT NOT NULL DEFAULT '',
    done_run_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX ai_help_messages_thread ON ai_help_messages(thread_id);
