-- 0005: 定期実行（routine）の記録（2026-11-28）
-- 定期実行は AI ツールの定期実行機能から動く。営業AI 側では、オン・オフの判定と、
-- 実行ごとの記録（いつ動いたか・どうなったか・要約）だけを持つ。要約には宛先や本文を書かない。
CREATE TABLE routine_runs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('daily', 'weekly', 'monthly')),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'done', 'skipped', 'stopped')),
    summary TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_routine_runs_started_at ON routine_runs(started_at);
