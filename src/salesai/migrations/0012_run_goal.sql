-- 0012: AI の作業の進み具合のバー（2026-11-30）
-- 作業を始めたときの今日の目標（リスト集め：送れる枠 − まだ送っていない送信対象、
-- 文面作り：送れる枠 − まだ送っていない下書き）と、その内訳の説明。0 なら件数で数えない作業。
ALTER TABLE ai_runs ADD COLUMN goal INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ai_runs ADD COLUMN goal_note TEXT NOT NULL DEFAULT '';
