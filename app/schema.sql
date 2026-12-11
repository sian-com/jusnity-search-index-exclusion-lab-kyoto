-- 学び直しポータル（ラボ）の架空データ。実在の人物・組織とは関係ありません。

CREATE TABLE members (
    member_id     INTEGER PRIMARY KEY,
    login_id      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL DEFAULT '',
    display_name  TEXT NOT NULL,
    favorites_ref TEXT UNIQUE,            -- お気に入りページの URL に使う参照値（起動時に乱数で発行。氏名から作らない）
    joined_on     TEXT NOT NULL,          -- 登録年月日
    email         TEXT NOT NULL,
    phone         TEXT NOT NULL,
    address       TEXT NOT NULL
);

CREATE TABLE videos (
    video_id INTEGER PRIMARY KEY,
    title    TEXT NOT NULL,
    summary  TEXT NOT NULL
);

-- 会員が関心のある動画をマイページに保存しておく機能
CREATE TABLE favorites (
    member_id INTEGER NOT NULL REFERENCES members(member_id),
    video_id  INTEGER NOT NULL REFERENCES videos(video_id),
    PRIMARY KEY (member_id, video_id)
);

CREATE TABLE sessions (
    session_token TEXT PRIMARY KEY,
    member_id     INTEGER NOT NULL REFERENCES members(member_id),
    expires_at    INTEGER NOT NULL          -- 有効期限（UNIX 時刻。過ぎたセッションは使えない）
);

-- 会員専用ページの閲覧記録（事後の調査に使う表）。氏名・URL の氏名部分・セッションの値は入れない。
-- ラボでは app の起動のたびに DB を作り直し、ボリュームも使わないため、記録はコンテナの再起動・再作成で消える（揮発）。
-- 保存期間・ローテーション・外部への退避は実装していない（実運用では保存期間を決めて別の場所へ残す）。
CREATE TABLE member_page_access_log (
    log_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    accessed_at     TEXT NOT NULL,
    page_kind       TEXT NOT NULL,
    target_ref      TEXT NOT NULL,
    actor_kind      TEXT NOT NULL,
    actor_member_id INTEGER,
    decision        TEXT NOT NULL,
    http_status     INTEGER NOT NULL
);

-- 閲覧記録は追記専用にする（app からの書き換え・削除をトリガーで拒否する）。
-- DB ファイルそのものに書ける者は消せるので、改ざんへの耐性が要るなら別の場所へ退避する（ラボでは扱わない）。
CREATE TRIGGER member_page_access_log_no_update BEFORE UPDATE ON member_page_access_log
BEGIN
    SELECT RAISE(ABORT, 'member_page_access_log is append-only');
END;
CREATE TRIGGER member_page_access_log_no_delete BEFORE DELETE ON member_page_access_log
BEGIN
    SELECT RAISE(ABORT, 'member_page_access_log is append-only');
END;

INSERT INTO members (member_id, login_id, display_name, joined_on, email, phone, address) VALUES
    (1, 'member01', '山田 太郎', '2025-04-01', 'taro.yamada@example.invalid',     '090-0000-0011', '架空県サンプル市1-1'),
    (2, 'member02', '佐藤 花子', '2025-06-15', 'hanako.sato@example.invalid',     '090-0000-0012', '架空県サンプル市2-2'),
    (3, 'member03', '鈴木 一郎', '2025-09-30', 'ichiro.suzuki@example.invalid',   '090-0000-0013', '架空県サンプル市3-3'),
    (4, 'member04', '高橋 美咲', '2026-01-20', 'misaki.takahashi@example.invalid', '090-0000-0014', '架空県サンプル市4-4');

INSERT INTO videos (video_id, title, summary) VALUES
    (101, '表計算のはじめかた', '表の作り方と簡単な集計を学ぶ入門動画です。'),
    (102, '業務改善の基礎', '日々の仕事の流れを見直す考え方を学びます。'),
    (103, 'オンライン会議の進め方', '準備から記録までの段取りを学びます。');

-- お気に入り機能を使っている会員は 1〜3。4 は使っていない。
INSERT INTO favorites (member_id, video_id) VALUES
    (1, 101), (1, 103),
    (2, 102),
    (3, 101), (3, 102);

-- 演習スクリプト用の固定セッション（デモ用。本番で固定値を使わないこと）。有効期限は起動（DB 作成）から8時間。
INSERT INTO sessions (session_token, member_id, expires_at) VALUES
    ('demo-session-member01', 1, CAST(strftime('%s', 'now') AS INTEGER) + 28800),
    ('demo-session-member02', 2, CAST(strftime('%s', 'now') AS INTEGER) + 28800),
    ('demo-session-member03', 3, CAST(strftime('%s', 'now') AS INTEGER) + 28800),
    ('demo-session-member04', 4, CAST(strftime('%s', 'now') AS INTEGER) + 28800);
