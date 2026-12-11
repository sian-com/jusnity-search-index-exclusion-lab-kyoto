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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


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


def fetch(url, ua):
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
    origin = f"{base.scheme}://{base.netloc}"
    ua = USER_AGENTS[a.mode]
    polite = a.mode == "polite"

    rp = urllib.robotparser.RobotFileParser()
    st, _, robots_body = fetch(origin + "/robots.txt", ua)
    rp.parse(robots_body.splitlines() if st == 200 else [])

    queue = ["/"]
    st, _, sitemap_body = fetch(origin + "/sitemap.xml", ua)
    if st == 200:
        for loc in re.findall(r"<loc>(.*?)</loc>", sitemap_body, re.S):
            p = urlsplit(html.unescape(loc.strip()))
            queue.append(p.path or "/")
    queue += a.seed

    seen, fetched, index = set(), [], []
    while queue and len(seen) < MAX_PAGES:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        url = origin + path
        if polite and not rp.can_fetch(ua, url):
            fetched.append({"path": path, "status": "skipped_by_robots_txt"})
            continue
        status, headers, body = fetch(url, ua)
        fetched.append({"path": path, "status": status})
        if status in (301, 302, 303, 307, 308):
            loc = urlsplit(urljoin(url, headers.get("Location", "")))
            if f"{loc.scheme}://{loc.netloc}" == origin:
                queue.append(loc.path or "/")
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
                p = urlsplit(urljoin(url, href))
                if f"{p.scheme}://{p.netloc}" == origin:
                    queue.append(p.path or "/")

    result = {"mode": a.mode, "user_agent": ua, "fetched": fetched, "index": index}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"[{a.mode}] fetched={len(fetched)} indexed={len(index)}")
    for item in index:
        print(f"  {item['path']}  |  {item['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
