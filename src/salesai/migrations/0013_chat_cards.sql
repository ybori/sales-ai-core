-- 0013: 営業の設定を、AI との会話だけで決める（2026-11-30）
-- AI の返事に付いた「まとめ」の、欄ごとの出どころ（you：利用者の言葉 / ai：AI が補った / ask：確かめてほしい）
-- と理由（JSON）。saved は、そのまとめを利用者が「これでいい」で保存したか。
ALTER TABLE ai_chat_messages ADD COLUMN proposal TEXT NOT NULL DEFAULT '';
ALTER TABLE ai_chat_messages ADD COLUMN saved INTEGER NOT NULL DEFAULT 0;
