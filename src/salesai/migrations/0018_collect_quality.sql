-- 0018: まとめて集めたときの手抜きを防ぐ（2026-12-03）
-- 下調べ（lead precheck）をした相手のドメイン。下調べしていない相手は登録しない（1社ずつ読ませるため）
CREATE TABLE lead_prechecks (
    domain TEXT PRIMARY KEY,
    checked_at TEXT NOT NULL
);
-- リスト集めを何回に分けて頼んだかと、まとまりごとの品質の点検で見つかったこと
ALTER TABLE ai_runs ADD COLUMN rounds INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ai_runs ADD COLUMN quality TEXT NOT NULL DEFAULT '';
