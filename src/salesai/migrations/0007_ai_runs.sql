-- 0007: AI への依頼の記録（2026-11-29、FR-16）
-- アプリ・管理画面のボタンや AI アイコンから AI ツールに頼んだ作業。画面に出す記録は、
-- 会社名・宛先・本文を含めない形（何をしたかの種類だけ）で残す。AI の最後の報告は result に残す。
CREATE TABLE ai_runs (
    id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    task TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL,           -- running / done / failed / stopped
    started_at TEXT NOT NULL,
    finished_at TEXT,
    result TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    screen TEXT NOT NULL DEFAULT ''
);

CREATE TABLE ai_run_events (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES ai_runs(id),
    at TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX ai_run_events_run ON ai_run_events(run_id);
