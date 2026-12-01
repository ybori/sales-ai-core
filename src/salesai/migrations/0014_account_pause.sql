-- 0014: 送信アドレスを、届き方の問題で止める（#6、2026-12-01）
-- paused_reason：止めた理由（空なら止めていない）。paused_until：この時刻まで止める（NULL なら、人が再開するまで）。
-- health_since：届かなかった割合を数え始める時刻（人が再開したら、そこから数え直す）。
ALTER TABLE accounts ADD COLUMN paused_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE accounts ADD COLUMN paused_until TEXT;
ALTER TABLE accounts ADD COLUMN health_since TEXT;
