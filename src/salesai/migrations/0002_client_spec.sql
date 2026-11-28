-- 0002: クライアント仕様書（v3.0）に合わせた項目の追加
--   5-2 収集項目、3章 ターゲット区分、4章 Instagram 類似度、5-4 営業適合度、
--   4-7 クライアント評価、9章⑤ 返信・商談管理
-- 値が確認できない項目は NULL のままにする（画面と書き出しでは「未確認」と表示する）。

ALTER TABLE leads ADD COLUMN category TEXT NOT NULL DEFAULT 'unset'
    CHECK (category IN ('school', 'content', 'multi_store', 'other', 'unset'));
ALTER TABLE leads ADD COLUMN owner_name TEXT;
ALTER TABLE leads ADD COLUMN business TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN instagram_url TEXT;
ALTER TABLE leads ADD COLUMN other_sns TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN sns_activity TEXT;
ALTER TABLE leads ADD COLUMN revenue TEXT;
ALTER TABLE leads ADD COLUMN employees TEXT;
ALTER TABLE leads ADD COLUMN stores TEXT;
ALTER TABLE leads ADD COLUMN fit_score INTEGER CHECK (fit_score IS NULL OR fit_score BETWEEN 0 AND 100);
ALTER TABLE leads ADD COLUMN fit_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN similarity_score INTEGER
    CHECK (similarity_score IS NULL OR similarity_score BETWEEN 0 AND 100);
ALTER TABLE leads ADD COLUMN similarity_reason TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN evidence_urls TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN verified INTEGER NOT NULL DEFAULT 0;
ALTER TABLE leads ADD COLUMN client_eval TEXT
    CHECK (client_eval IS NULL OR client_eval IN ('want', 'conditional', 'no'));
ALTER TABLE leads ADD COLUMN client_eval_note TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN deal_status TEXT NOT NULL DEFAULT 'none'
    CHECK (deal_status IN ('none', 'replied', 'meeting_set', 'proposal', 'won', 'lost'));
ALTER TABLE leads ADD COLUMN next_action TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN deal_note TEXT NOT NULL DEFAULT '';
ALTER TABLE leads ADD COLUMN source TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web', 'instagram'));

CREATE INDEX idx_leads_category ON leads(category);
CREATE INDEX idx_leads_instagram ON leads(instagram_url);
