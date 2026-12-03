-- 0017: 優先条件を確かめた記録（2026-12-02）
-- [{"condition": 条件, "met": true/false/null（未確認）, "evidence": 確かめた事実, "url": ページ}] の JSON。
ALTER TABLE leads ADD COLUMN priority_checks TEXT NOT NULL DEFAULT '';
