-- 0015: 営業の設定（文面の型など）の改善案（2026-12-01）
-- 週次の振り返りで AI が作った変更を、確定せずに取っておく。人が管理画面で「この内容で更新する」を
-- 押したときだけ新しい版にする。files は {strategy/ からの相対パス: 中身（消すなら null）} の JSON。
CREATE TABLE strategy_proposals (
    id INTEGER PRIMARY KEY,
    note TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    files TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'dismissed', 'replaced', 'stale')),
    applied_version INTEGER,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
