-- 0008: 定期実行の種類に「夜」と「朝」を足す（2026-11-29、#43）
-- アプリが時刻を管理し、夜（リスト集め・文面作り）と朝（自動送信モードのときの送信）を分けて行う。
-- SQLite は CHECK を変えられないため、作り直して写す。
CREATE TABLE routine_runs_new (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('daily', 'night', 'morning', 'weekly', 'monthly')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'done', 'skipped', 'stopped')),
    summary TEXT NOT NULL DEFAULT ''
);
INSERT INTO routine_runs_new (id, kind, started_at, finished_at, status, summary)
    SELECT id, kind, started_at, finished_at, status, summary FROM routine_runs;
DROP TABLE routine_runs;
ALTER TABLE routine_runs_new RENAME TO routine_runs;
CREATE INDEX idx_routine_runs_started_at ON routine_runs(started_at);
