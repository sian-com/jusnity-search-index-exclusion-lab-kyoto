#!/usr/bin/env python3
"""
ローカル専用のクローラー役（教材用）。127.0.0.1 / localhost 以外には接続しない。

  --mode polite : robots.txt と noindex（meta robots / X-Robots-Tag）を守る検索エンジン役
  --mode rude   : robots.txt も noindex も無視するクローラー役（robots の指示に強制力が無いことを見せる）

サイトマップ・トップページ・--seed で渡したパスから同じオリジンのリンクをたどり、
「索引」（URL・題・抜粋）を JSON で出力する。ログインはしない（未ログインの訪問者と同じ）。

使い方:
  python3 scripts/lab_crawler.py --base http://127.0.0.1:22360 --mode polite --out index.json
"""
import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

USER_AGENTS = {
    "polite": "LabPoliteBot/1.0 (+local lab crawler)",
    "rude": "LabRudeBot/1.0 (+local lab crawler)",
}
MAX_PAGES = 60
LOCAL_HOSTS = ("127.0.0.1", "localhost")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
ORIGIN = ""


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.robots = ""
        self.links = []
        self.text = []
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "meta" and (d.get("name") or "").lower() == "robots":
            self.robots = (d.get("content") or "").lower()
        elif tag == "a" and d.get("href"):
            self.links.append(d["href"])
        elif tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip and data.strip():
            self.text.append(data.strip())


def local_url(origin, path):
    """同じオリジン（127.0.0.1 / localhost の同じポート）の URL だけを組み立てる。外れたら None。

    文字列の連結（origin + path）だと、path が「@attacker.example/x」のとき
    http://127.0.0.1:22360@attacker.example/x になり接続先が外部へ変わるため、
    パスの形を確かめてから組み立て、組み立てた後のホストとポートも確かめる。
    """
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return None
    if any(c in path for c in "\\@") or any(ord(c) < 0x21 or ord(c) == 0x7F for c in path):
        return None
    url = urljoin(origin + "/", path)
    if not same_origin(origin, url):
        return None
    return url


def same_origin(origin, url):
    o, u = urlsplit(origin), urlsplit(url)
    try:
        return (u.scheme == o.scheme == "http" and u.hostname in LOCAL_HOSTS
                and u.hostname == o.hostname and u.port == o.port and not u.username and not u.password)
    except ValueError:
        return False


def fetch(url, ua):
    # 取得のたびに接続先を確かめる（ラボの外へは接続しない）
    if not same_origin(ORIGIN, url):
        raise ValueError(f"refusing non-local URL: {url!r}")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    try:
        with OPENER.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--mode", choices=sorted(USER_AGENTS), required=True)
    ap.add_argument("--seed", action="append", default=[], help="追加でたどるパス（例：以前に知られたURL）")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    base = urlsplit(a.base)
    if base.scheme != "http" or base.hostname not in ("127.0.0.1", "localhost"):
        print("ERROR: --base must be http://127.0.0.1:<port> or http://localhost:<port>", file=sys.stderr)
        return 2
    try:
        base_port = base.port
    except ValueError:
        base_port = None
    if base_port is None or base.username or base.password or base.path not in ("", "/") or base.query or base.fragment:
        print("ERROR: --base must be http://127.0.0.1:<port> or http://localhost:<port>", file=sys.stderr)
        return 2
    global ORIGIN
    origin = ORIGIN = f"http://{base.hostname}:{base_port}"
    for seed in a.seed:
        if local_url(origin, seed) is None:
            print(f"ERROR: --seed must be a path starting with a single '/' (got {seed!r})", file=sys.stderr)
            return 2
    ua = USER_AGENTS[a.mode]
    polite = a.mode == "polite"

    rp = urllib.robotparser.RobotFileParser()
    st, _, robots_body = fetch(local_url(origin, "/robots.txt"), ua)
    rp.parse(robots_body.splitlines() if st == 200 else [])

    queue = ["/"]
    st, _, sitemap_body = fetch(local_url(origin, "/sitemap.xml"), ua)
    if st == 200:
        for loc in re.findall(r"<loc>(.*?)</loc>", sitemap_body, re.S):
            loc = html.unescape(loc.strip())
            p = urlsplit(loc)
            # 絶対 URL は 127.0.0.1 / localhost の同じポートのものだけ、相対の形はパスとして扱う
            if p.scheme or p.netloc:
                try:
                    ok = p.scheme == "http" and p.hostname in LOCAL_HOSTS and p.port == base_port
                except ValueError:
                    ok = False
                if not ok:
                    continue
            queue.append(p.path or "/")
    queue += a.seed

    seen, fetched, index = set(), [], []
    while queue and len(seen) < MAX_PAGES:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        url = local_url(origin, path)
        if url is None:
            fetched.append({"path": path, "status": "skipped_non_local"})
            continue
        if polite and not rp.can_fetch(ua, url):
            fetched.append({"path": path, "status": "skipped_by_robots_txt"})
            continue
        status, headers, body = fetch(url, ua)
        fetched.append({"path": path, "status": status})
        if status in (301, 302, 303, 307, 308):
            nxt = urljoin(url, headers.get("Location", ""))
            if same_origin(origin, nxt):
                queue.append(urlsplit(nxt).path or "/")
            continue
        if status != 200 or "text/html" not in headers.get("Content-Type", ""):
            continue
        page = PageParser()
        page.feed(body)
        directives = (page.robots + "," + headers.get("X-Robots-Tag", "").lower()).replace(" ", "")
        noindex = "noindex" in directives
        nofollow = "nofollow" in directives
        if not (polite and noindex):
            index.append({"path": path, "title": page.title.strip(), "snippet": " ".join(page.text)[:200]})
        if not (polite and nofollow):
            for href in page.links:
                nxt = urljoin(url, href)
                if same_origin(origin, nxt):
                    queue.append(urlsplit(nxt).path or "/")

    result = {"mode": a.mode, "user_agent": ua, "fetched": fetched, "index": index}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"[{a.mode}] fetched={len(fetched)} indexed={len(index)}")
    for item in index:
        print(f"  {item['path']}  |  {item['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
