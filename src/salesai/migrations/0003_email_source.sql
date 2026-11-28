-- 0003: 公表されている事業用アドレスだけに送るための記録（2026-11-27 決定）
-- email_source_url は、そのメールアドレスが載っていたページ（本人のサイトか本人の SNS）。
-- これがないアドレスには送らない（固定ルール R-03）。
ALTER TABLE leads ADD COLUMN email_source_url TEXT;
