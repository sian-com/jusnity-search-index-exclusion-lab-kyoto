#!/usr/bin/env python3
"""
学び直しポータル（ラボ）— 教材用の最小 Web アプリ（main ブランチ：脆弱性のある構成）。

検索順位を上げる部品（seo_plugin）を足したとき、会員専用ページを検索対象から外す設定が
無かった、という公表された構造を、架空データだけで再現する。実在のシステムの再現ではない。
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
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import seo_plugin

SERVICE_ID = "jusnity-learning-portal-lab"
VARIANT = "vulnerable-main"
SITE_NAME = "学び直しポータル（ラボ）"
DB_PATH = os.environ.get("LAB_DB_PATH", "/var/lib/lab/lab.db")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEMO_PASSWORD = "lab-demo-pass"  # 架空会員のデモ用パスワード（全員共通）
SESSION_COOKIE = "lab_session"
HOST_RE = re.compile(r"^[A-Za-z0-9.\-]{1,253}(:[0-9]{1,5})?$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{8,128}$")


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
                "UPDATE members SET password_hash = ? WHERE member_id = ?",
                (password_hash(row["login_id"], DEMO_PASSWORD), row["member_id"]),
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


# ---------------------------------------------------------------- SEO 部品へのページの型の登録

def _enum_home():
    return ["/"]


def _enum_videos():
    return [f"/videos/{r['video_id']}" for r in query("SELECT video_id FROM videos ORDER BY video_id")]


def _enum_member_favorites():
    # お気に入り機能を使っている会員のページ
    rows = query(
        "SELECT DISTINCT m.profile_slug FROM members m JOIN favorites f ON f.member_id = m.member_id ORDER BY m.member_id"
    )
    return [f"/members/{r['profile_slug']}/favorites" for r in rows]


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
        host = self.headers.get("Host", "")
        if not HOST_RE.fullmatch(host):
            host = "localhost"
        return f"http://{host}"

    def current_member(self):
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
        rows = query(
            "SELECT m.member_id, m.login_id, m.display_name, m.profile_slug FROM sessions s "
            "JOIN members m ON m.member_id = s.member_id WHERE s.session_token = ?",
            (morsel.value,),
        )
        return rows[0] if rows else None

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
                m = re.fullmatch(r"/members/([a-z0-9\-]{1,64})/favorites", path)
                if m:
                    return self.member_favorites(m.group(1))
                if path == "/mypage":
                    return self.mypage()
                if path == "/login":
                    return self.login_form()
            elif method == "POST" and path == "/login":
                return self.login_submit()
            return self.not_found()
        except Exception as exc:  # 例外の中身は応答に出さない
            self.log_error("handler error: %s", type(exc).__name__)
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

    # -- 会員専用ページ
    def member_favorites(self, slug: str) -> None:
        rows = query("SELECT member_id, display_name, joined_on FROM members WHERE profile_slug = ?", (slug,))
        if not rows:
            return self.not_found()
        m = rows[0]
        videos = query(
            "SELECT v.video_id, v.title FROM favorites f JOIN videos v ON v.video_id = f.video_id "
            "WHERE f.member_id = ? ORDER BY v.video_id",
            (m["member_id"],),
        )
        items = "".join(f'<li><a href="/videos/{r["video_id"]}">{html.escape(r["title"])}</a></li>' for r in videos)
        name = m["display_name"]
        body = (
            f"<h1>{html.escape(name)}さんのお気に入り</h1>"
            f"<p>登録日：{html.escape(m['joined_on'])}</p><ul>{items}</ul>"
        )
        self.send_page(
            200,
            "member_favorites",
            f"{name}さんのお気に入り｜{SITE_NAME}",
            body,
            f"{name}さん（登録日 {m['joined_on']}）のお気に入り動画",
        )

    def mypage(self) -> None:
        member = self.current_member()
        if member is None:
            return self.redirect("/login", page_type="mypage")
        return self.redirect(f"/members/{member['profile_slug']}/favorites", page_type="mypage")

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
        self.send_page(status, "login", f"ログイン｜{SITE_NAME}", body)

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
            conn.execute("INSERT INTO sessions (session_token, member_id) VALUES (?, ?)", (token, rows[0]["member_id"]))
            conn.commit()
        finally:
            conn.close()
        self.redirect(
            "/mypage", status=303,
            headers={"Set-Cookie": f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax"},
        )


def main() -> None:
    init_db()
    server = ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
    server.daemon_threads = True
    print(f"{SERVICE_ID} ({VARIANT}) listening on :8000", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
