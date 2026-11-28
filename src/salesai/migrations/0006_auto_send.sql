-- 0006: 自動送信モード（2026-11-28）
-- 自動送信モードがオンのとき、自動チェックを通った下書きはスクリプトが承認する（approved_by = 'auto'）。
-- 人が管理画面で承認したものは approved_by = 'user'。自動チェックで止めた理由は auto_check に残す。
ALTER TABLE drafts ADD COLUMN approved_by TEXT NOT NULL DEFAULT '';
ALTER TABLE drafts ADD COLUMN auto_check TEXT NOT NULL DEFAULT '';
