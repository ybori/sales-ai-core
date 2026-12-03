-- 0016: 改善案の出どころ（2026-12-02）
-- kind は、AI の振り返りの案（ai）か、アプリの更新に伴う案（system）か。
-- upgrade_key は、アプリの更新に伴う案の名前。人が更新した・見送った案を、もう一度出さないために残す。
ALTER TABLE strategy_proposals ADD COLUMN kind TEXT NOT NULL DEFAULT 'ai' CHECK (kind IN ('ai', 'system'));
ALTER TABLE strategy_proposals ADD COLUMN upgrade_key TEXT;
