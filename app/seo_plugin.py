"""
教材用の小さな SEO 部品（サイトマップ・robots.txt・robots の meta と応答ヘッダー）。

アプリが「ページの型」を登録し、この部品が seo_config.json の設定に従って
サイトマップへ載せるか、検索エンジンに索引させない（noindex）かを決める。
設定に何も書かなければ、登録された型はすべて「サイトマップに載せる・索引させる」扱いになる。
"""
import json
import os
from xml.sax.saxutils import escape

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seo_config.json")

with open(CONFIG_PATH, encoding="utf-8") as _f:
    CONFIG = json.load(_f)

_page_types: dict = {}


def register_page_type(page_type: str, enumerate_paths=None) -> None:
    """ページの型を登録する。enumerate_paths はサイトマップに載せるパスの一覧を返す関数（無ければ載せない）。"""
    _page_types[page_type] = enumerate_paths


def _set(key: str) -> set:
    value = CONFIG.get(key, [])
    return set(value) if isinstance(value, list) else set()


def sitemap_xml(base_url: str) -> str:
    excluded = _set("sitemap_exclude_page_types")
    locs = []
    for page_type, enumerate_paths in _page_types.items():
        if enumerate_paths is None or page_type in excluded:
            continue
        for path in enumerate_paths():
            locs.append(f"  <url><loc>{escape(base_url + path)}</loc></url>")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(locs)
        + "\n</urlset>\n"
    )


def robots_meta(page_type: str) -> str:
    if page_type in _set("noindex_page_types"):
        return "noindex,nofollow"
    return str(CONFIG.get("default_robots", "index,follow"))


def response_headers(page_type: str) -> dict:
    if page_type in _set("x_robots_tag_noindex_page_types"):
        return {"X-Robots-Tag": "noindex, nofollow"}
    return {}


def robots_txt(base_url: str) -> str:
    lines = ["User-agent: *"]
    disallow = CONFIG.get("robots_txt_disallow", [])
    if isinstance(disallow, list) and disallow:
        lines += [f"Disallow: {p}" for p in disallow]
    else:
        lines.append("Allow: /")
    lines += ["", f"Sitemap: {base_url}/sitemap.xml", ""]
    return "\n".join(lines)
