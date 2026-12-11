#!/usr/bin/env python3
"""
学び直しポータル（ラボ）— 教材用の最小 Web アプリ（solution ブランチ：多層修正済み）。

層1 構成：会員専用ページをサイトマップから外し、meta と X-Robots-Tag で noindex を出す（seo_config.json）
層2 設計：URL・題・見出し・説明文に氏名・登録年月日を使わない（乱数の参照値の URL）
層3 アクセス制御：会員専用ページは本人のセッションだけに表示し、未ログインはログイン画面へ、他人には 404
層4 運用：会員専用ページへのアクセスを本人・他の会員・未ログイン・クローラーに分けて記録する（個人情報は残さない）
Python の標準ライブラリと SQLite だけで動く。
"""
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import seo_plugin

SERVICE_ID = "jusnity-learning-portal-lab"
VARIANT = "hardened-solution"
SITE_NAME = "学び直しポータル（ラボ）"
DB_PATH = os.environ.get("LAB_DB_PATH", "/var/lib/lab/lab.db")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEMO_PASSWORD = "lab-demo-pass"  # 架空会員のデモ用パスワード（全員共通）
SESSION_COOKIE = "lab_session"
# サイトマップ・robots.txt の基点 URL は Host ヘッダーではなく設定値から作る（Host の書き換えで別ホストの URL を載せさせない）
PUBLIC_BASE_RE = re.compile(r"^https?://[A-Za-z0-9.\-]{1,253}(:[0-9]{1,5})?$")
PUBLIC_BASE_URL = os.environ.get("LAB_PUBLIC_BASE_URL", "http://127.0.0.1:22360").rstrip("/")
if not PUBLIC_BASE_RE.fullmatch(PUBLIC_BASE_URL):
    raise SystemExit("LAB_PUBLIC_BASE_URL must look like http://127.0.0.1:22360")
SESSION_TTL_SECONDS = 30 * 60  # ログインで発行したセッションの有効期限
TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{8,128}$")
REF_RE = re.compile(r"^[A-Za-z0-9_\-]{16}$")
CRAWLER_UA_RE = re.compile(r"bot|crawl|spider|slurp", re.I)
NO_STORE = {"Cache-Control": "private, no-store"}


# ---------------------------------------------------------------- DB

def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def password_hash(login_id: str, password: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), f"lab-salt:{login_id}".encode(), 100_000).hex()


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(DB_PATH + suffix)
        except FileNotFoundError:
            pass
    with open(os.path.join(APP_DIR, "schema.sql"), encoding="utf-8") as f:
        schema = f.read()
    conn = connect()
    try:
        conn.executescript(schema)
        for row in conn.execute("SELECT member_id, login_id FROM members").fetchall():
            conn.execute(
                "UPDATE members SET password_hash = ?, favorites_ref = ? WHERE member_id = ?",
                (password_hash(row["login_id"], DEMO_PASSWORD), secrets.token_urlsafe(12), row["member_id"]),
            )
        conn.commit()
    finally:
        conn.close()


def query(sql: str, params: tuple = ()) -> list:
    conn = connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def record_access(page_kind: str, target_ref: str, actor_kind: str, actor_member_id, decision: str, http_status: int) -> None:
    """会員専用ページの閲覧記録。氏名・URL の氏名部分・セッションの値・生の User-Agent は残さない。"""
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO member_page_access_log "
            "(accessed_at, page_kind, target_ref, actor_kind, actor_member_id, decision, http_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), page_kind, target_ref,
             actor_kind, actor_member_id, decision, http_status),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- SEO 部品へのページの型の登録

def _enum_home():
    return ["/"]


def _enum_videos():
    return [f"/videos/{r['video_id']}" for r in query("SELECT video_id FROM videos ORDER BY video_id")]


def _enum_member_favorites():
    # お気に入り機能を使っている会員のページ（seo_config.json でサイトマップから外している）
    rows = query(
        "SELECT DISTINCT m.favorites_ref FROM members m JOIN favorites f ON f.member_id = m.member_id ORDER BY m.member_id"
    )
    return [f"/favorites/{r['favorites_ref']}" for r in rows]


seo_plugin.register_page_type("home", _enum_home)
seo_plugin.register_page_type("video", _enum_videos)
seo_plugin.register_page_type("member_favorites", _enum_member_favorites)
seo_plugin.register_page_type("mypage")
seo_plugin.register_page_type("login")


# ---------------------------------------------------------------- HTML

def render_page(page_type: str, title: str, body_html: str, description: str = "") -> str:
    e = html.escape
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<title>{e(title)}</title>
<meta name="robots" content="{e(seo_plugin.robots_meta(page_type))}">
<meta name="description" content="{e(description)}">
<meta property="og:title" content="{e(title)}">
</head>
<body>
<header><a href="/">{e(SITE_NAME)}</a> | <a href="/mypage">マイページ</a> | <a href="/login">ログイン</a></header>
<main>
{body_html}
</main>
<footer>架空データの学習用ラボ（非公式）</footer>
</body>
</html>
"""


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "lab-portal"

    def version_string(self) -> str:
        return self.server_version

    def log_request(self, code="-", size="-") -> None:
        # 標準出力のアクセスログにも URL の中身（参照値や旧 URL の氏名部分）を残さない
        try:
            path = urlsplit(getattr(self, "path", "") or "").path
        except ValueError:
            path = "?"
        if path.startswith("/favorites/"):
            path = "/favorites/*"
        elif path.startswith("/members/"):
            path = "/members/*"
        self.log_message("%s %s -> %s", getattr(self, "command", None) or "-", path[:80], code)

    def log_error(self, format, *args) -> None:
        # 標準ライブラリは形の崩れた要求を受けると、要求行（パスを含む）を引数にしてここを呼ぶ。
        # 伏せ字化を通らないので、引数は出さずに状態コードだけを残す。
        code = args[0] if args and isinstance(args[0], int) else "-"
        self.log_message("request error (code %s)", code)

    # -- 送信の補助
    def send(self, status: int, body: str, content_type: str, headers: dict | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_page(self, status, page_type, title, body_html, description="", headers=None) -> None:
        hdrs = dict(seo_plugin.response_headers(page_type))
        hdrs.update(headers or {})
        self.send(status, render_page(page_type, title, body_html, description), "text/html; charset=utf-8", hdrs)

    def redirect(self, location: str, status: int = 302, page_type: str | None = None, headers: dict | None = None) -> None:
        hdrs = dict(seo_plugin.response_headers(page_type)) if page_type else {}
        hdrs.update(headers or {})
        hdrs["Location"] = location
        self.send(status, "", "text/plain; charset=utf-8", hdrs)

    def not_found(self) -> None:
        self.send_page(404, "error", f"ページが見つかりません｜{SITE_NAME}", "<h1>ページが見つかりません</h1>")

    def base_url(self) -> str:
        return PUBLIC_BASE_URL

    def session_token(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            cookie = SimpleCookie(raw)
        except CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        if morsel is None or not TOKEN_RE.fullmatch(morsel.value):
            return None
        return morsel.value

    def current_member(self):
        token = self.session_token()
        if token is None:
            return None
        rows = query(
            "SELECT m.member_id, m.login_id, m.favorites_ref FROM sessions s "
            "JOIN members m ON m.member_id = s.member_id WHERE s.session_token = ? AND s.expires_at > ?",
            (token, int(time.time())),
        )
        return rows[0] if rows else None

    def actor_kind(self, member, owner_member_id=None) -> str:
        if member is not None:
            if owner_member_id is None:
                return "member"
            return "owner" if member["member_id"] == owner_member_id else "other_member"
        if CRAWLER_UA_RE.search(self.headers.get("User-Agent", "")):
            return "crawler"
        return "anonymous"

    # -- ルーティング
    def do_GET(self) -> None:
        self.dispatch("GET")

    def do_POST(self) -> None:
        self.dispatch("POST")

    def dispatch(self, method: str) -> None:
        path = urlsplit(self.path).path
        try:
            if method == "GET":
                if path == "/ready":
                    return self.ready()
                if path == "/":
                    return self.home()
                if path == "/robots.txt":
                    return self.send(200, seo_plugin.robots_txt(self.base_url()), "text/plain; charset=utf-8")
                if path == "/sitemap.xml":
                    return self.send(200, seo_plugin.sitemap_xml(self.base_url()), "application/xml; charset=utf-8")
                m = re.fullmatch(r"/videos/([0-9]{1,6})", path)
                if m:
                    return self.video(int(m.group(1)))
                if path.startswith("/favorites/"):
                    return self.favorites(path.removeprefix("/favorites/"))
                if path == "/members" or path.startswith("/members/"):
                    return self.legacy_member_path()
                if path == "/mypage":
                    return self.mypage()
                if path == "/login":
                    return self.login_form()
            elif method == "POST" and path == "/login":
                return self.login_submit()
            elif method == "POST" and path == "/logout":
                return self.logout()
            return self.not_found()
        except Exception as exc:  # 例外の中身は応答に出さない
            self.log_message("handler error: %s", type(exc).__name__)
            self.send(500, json.dumps({"detail": "internal_server_error"}), "application/json")

    # -- 公開ページ
    def ready(self) -> None:
        count = query("SELECT count(*) AS n FROM members")[0]["n"]
        body = {"service": SERVICE_ID, "variant": VARIANT, "members_seeded": count}
        self.send(200, json.dumps(body), "application/json")

    def home(self) -> None:
        items = "".join(
            f'<li><a href="/videos/{r["video_id"]}">{html.escape(r["title"])}</a></li>'
            for r in query("SELECT video_id, title FROM videos ORDER BY video_id")
        )
        body = f"<h1>{html.escape(SITE_NAME)}</h1><p>働く人の学び直しを支える動画の一覧です。</p><ul>{items}</ul>"
        self.send_page(200, "home", SITE_NAME, body, "学び直しのための動画サイト（架空）")

    def video(self, video_id: int) -> None:
        rows = query("SELECT title, summary FROM videos WHERE video_id = ?", (video_id,))
        if not rows:
            return self.not_found()
        v = rows[0]
        body = f"<h1>{html.escape(v['title'])}</h1><p>{html.escape(v['summary'])}</p>"
        self.send_page(200, "video", f"{v['title']}｜{SITE_NAME}", body, v["summary"])

    # -- 会員専用ページ（層2：氏名を使わない URL と表示、層3：本人だけ、層4：記録）
    def favorites(self, ref: str) -> None:
        member = self.current_member()
        rows = query("SELECT member_id, favorites_ref FROM members WHERE favorites_ref = ?", (ref,)) if REF_RE.fullmatch(ref) else []
        target = rows[0] if rows else None
        target_ref = target["favorites_ref"] if target else "unknown"
        kind = self.actor_kind(member, target["member_id"] if target else None)
        if member is None:
            record_access("favorites", target_ref, kind, None, "denied", 302)
            return self.redirect("/login", page_type="member_favorites", headers=NO_STORE)
        if target is None or target["member_id"] != member["member_id"]:
            record_access("favorites", target_ref, kind, member["member_id"], "denied", 404)
            return self.send_page(404, "member_favorites", f"ページが見つかりません｜{SITE_NAME}",
                                  "<h1>ページが見つかりません</h1>", headers=NO_STORE)
        videos = query(
            "SELECT v.video_id, v.title FROM favorites f JOIN videos v ON v.video_id = f.video_id "
            "WHERE f.member_id = ? ORDER BY v.video_id",
            (member["member_id"],),
        )
        items = "".join(f'<li><a href="/videos/{r["video_id"]}">{html.escape(r["title"])}</a></li>' for r in videos)
        record_access("favorites", target_ref, kind, member["member_id"], "allowed", 200)
        self.send_page(
            200, "member_favorites", f"お気に入り一覧｜{SITE_NAME}",
            f"<h1>お気に入り一覧</h1><ul>{items}</ul>", "保存したお気に入り動画の一覧", headers=NO_STORE,
        )

    def legacy_member_path(self) -> None:
        # 氏名のローマ字を使った旧 URL は廃止。記録には URL の中身を残さない。
        member = self.current_member()
        record_access("legacy_member_path", "-", self.actor_kind(member), member["member_id"] if member else None, "denied", 404)
        self.send_page(404, "member_favorites", f"ページが見つかりません｜{SITE_NAME}",
                       "<h1>ページが見つかりません</h1>", headers=NO_STORE)

    def mypage(self) -> None:
        member = self.current_member()
        if member is None:
            record_access("mypage", "self", self.actor_kind(None), None, "denied", 302)
            return self.redirect("/login", page_type="mypage", headers=NO_STORE)
        record_access("mypage", "self", "owner", member["member_id"], "allowed", 302)
        return self.redirect(f"/favorites/{member['favorites_ref']}", page_type="mypage", headers=NO_STORE)

    # -- ログイン
    def login_form(self, status: int = 200, message: str = "") -> None:
        note = f"<p>{html.escape(message)}</p>" if message else ""
        body = (
            "<h1>ログイン</h1>" + note +
            '<form method="post" action="/login">'
            '<label>ログインID <input name="login_id"></label> '
            '<label>パスワード <input name="password" type="password"></label> '
            "<button>ログイン</button></form>"
        )
        self.send_page(status, "login", f"ログイン｜{SITE_NAME}", body, headers=NO_STORE)

    def login_submit(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 4096:
            return self.login_form(400, "入力が正しくありません。")
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        login_id = (form.get("login_id") or [""])[0][:64]
        password = (form.get("password") or [""])[0][:128]
        rows = query("SELECT member_id, password_hash FROM members WHERE login_id = ?", (login_id,))
        if not rows or not hmac.compare_digest(rows[0]["password_hash"], password_hash(login_id, password)):
            return self.login_form(401, "ログインIDかパスワードが違います。")
        token = secrets.token_urlsafe(24)
        conn = connect()
        try:
            now = int(time.time())
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            conn.execute(
                "INSERT INTO sessions (session_token, member_id, expires_at) VALUES (?, ?, ?)",
                (token, rows[0]["member_id"], now + SESSION_TTL_SECONDS),
            )
            conn.commit()
        finally:
            conn.close()
        self.redirect(
            "/mypage", status=303, page_type="login",
            headers={"Set-Cookie": f"{SESSION_COOKIE}={token}; Path=/; Max-Age={SESSION_TTL_SECONDS}; HttpOnly; SameSite=Lax",
                     **NO_STORE},
        )

    def logout(self) -> None:
        token = self.session_token()
        if token is not None:
            conn = connect()
            try:
                conn.execute("DELETE FROM sessions WHERE session_token = ?", (token,))
                conn.commit()
            finally:
                conn.close()
        self.redirect(
            "/login", status=303, page_type="login",
            headers={"Set-Cookie": f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax", **NO_STORE},
        )


def main() -> None:
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
    server.daemon_threads = True
    print(f"{SERVICE_ID} ({VARIANT}) listening on :8000", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
