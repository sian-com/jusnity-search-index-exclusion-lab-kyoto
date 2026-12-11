#!/usr/bin/env bash
# main ブランチ（脆弱性のある構成）で、会員の氏名が検索エンジン役の索引に入る構造を再現する。
set -euo pipefail

cd "$(dirname "$0")/.."
PORT="${LAB_PORT:-22360}"
BASE_URL="http://127.0.0.1:${PORT}"
OWNER_COOKIE="lab_session=demo-session-member01"
OTHER_COOKIE="lab_session=demo-session-member02"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "=== [0] Waiting for service readiness (${BASE_URL}/ready) ==="
ready_ok=0
for _ in $(seq 1 30); do
  resp="$(curl -fsS -m 2 "${BASE_URL}/ready" 2>/dev/null || true)"
  if printf '%s' "$resp" | python3 -c 'import sys,json; d=json.load(sys.stdin); sys.exit(0 if d.get("service")=="jusnity-learning-portal-lab" and d.get("members_seeded")==4 else 1)' 2>/dev/null; then
    ready_ok=1
    break
  fi
  sleep 1
done
if [[ "$ready_ok" -ne 1 ]]; then
  echo "ERROR: jusnity-learning-portal-lab did not become ready on ${BASE_URL} (another service on this port?)" >&2
  exit 1
fi

count_logs() {
  docker compose exec -T app python3 -c 'import os,sqlite3; c=sqlite3.connect(os.environ["LAB_DB_PATH"]); print(c.execute("SELECT count(*) FROM member_page_access_log").fetchone()[0])'
}
pre_logs="$(count_logs)"
if [[ ! "$pre_logs" =~ ^[0-9]+$ ]]; then
  echo "ERROR: could not read member_page_access_log (got '${pre_logs}')" >&2
  exit 1
fi

# HTTP ステータスを返す。本文とヘッダーはファイルへ。
get() {  # get <name> <path> [curl options...]
  local name="$1" path="$2"
  shift 2
  curl -sS -m 5 -o "$TMP_DIR/${name}.body" -D "$TMP_DIR/${name}.hdr" -w '%{http_code}' "$@" "${BASE_URL}${path}"
}

echo "=== [1] Layer 1: member-only pages are listed in the sitemap and are indexable ==="
code="$(get sitemap /sitemap.xml)"
[[ "$code" == "200" ]] || { echo "FAIL: /sitemap.xml returned ${code}" >&2; exit 1; }
code="$(get legacy_anon /members/yamada-taro/favorites)"
[[ "$code" == "200" ]] || { echo "FAIL: member favorites page returned ${code}" >&2; exit 1; }
python3 scripts/lab_crawler.py --base "$BASE_URL" --mode polite --out "$TMP_DIR/polite.json"

python3 - "$TMP_DIR/sitemap.body" "$TMP_DIR/legacy_anon.hdr" "$TMP_DIR/legacy_anon.body" "$TMP_DIR/polite.json" <<'PY'
import json, pathlib, re, sys
from urllib.parse import urlsplit

sitemap = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
hdr = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8").lower()
body = pathlib.Path(sys.argv[3]).read_text(encoding="utf-8")
crawl = json.loads(pathlib.Path(sys.argv[4]).read_text(encoding="utf-8"))

paths = [urlsplit(x).path for x in re.findall(r"<loc>(.*?)</loc>", sitemap)]
expected = ["/members/yamada-taro/favorites", "/members/sato-hanako/favorites", "/members/suzuki-ichiro/favorites"]
for p in expected:
    if p not in paths:
        sys.exit(f"FAIL: expected {p} in sitemap, got {paths}")
if "/members/takahashi-misaki/favorites" in paths:
    sys.exit("FAIL: member without favorites should not be in sitemap")
if "x-robots-tag" in hdr or 'content="index,follow"' not in body:
    sys.exit("FAIL: expected member page to be indexable (meta robots index,follow and no X-Robots-Tag)")

indexed = json.dumps(crawl["index"], ensure_ascii=False)
for name, joined in (("山田 太郎", "2025-04-01"), ("佐藤 花子", "2025-06-15"), ("鈴木 一郎", "2025-09-30")):
    if name not in indexed or joined not in indexed:
        sys.exit(f"FAIL: expected polite crawler index to contain {name} / {joined}")
if "高橋 美咲" in indexed:
    sys.exit("FAIL: member without favorites unexpectedly indexed")
hits = [x["title"] for x in crawl["index"] if x["path"].startswith("/members/")]
print(f"REPRODUCED [1]: sitemap lists {len(expected)} member favorites pages; polite crawler indexed: {hits}")
PY

echo "=== [2] Layer 2: the member's name is used in the URL and the page title ==="
code="$(get mypage_owner /mypage -H "Cookie: ${OWNER_COOKIE}")"
[[ "$code" == "302" ]] || { echo "FAIL: /mypage (owner) returned ${code}" >&2; exit 1; }
loc="$(python3 -c 'import sys; print(next((l.split(":",1)[1].strip() for l in open(sys.argv[1], encoding="utf-8") if l.lower().startswith("location:")), ""))' "$TMP_DIR/mypage_owner.hdr")"
if [[ "$loc" != "/members/yamada-taro/favorites" ]]; then
  echo "FAIL: expected /mypage to redirect to the name-based URL, got '${loc}'" >&2
  exit 1
fi
code="$(get fav_owner "$loc" -H "Cookie: ${OWNER_COOKIE}")"
[[ "$code" == "200" ]] || { echo "FAIL: owner favorites page returned ${code}" >&2; exit 1; }
python3 - "$TMP_DIR/fav_owner.body" <<'PY'
import pathlib, re, sys
body = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
m = re.search(r"<title>(.*?)</title>", body, re.S)
title = m.group(1) if m else ""
if "山田 太郎" not in title or "2025-04-01" not in body:
    sys.exit(f"FAIL: expected name in title and join date in page, title={title!r}")
print(f"REPRODUCED [2]: URL=/members/yamada-taro/favorites title={title!r} (join date 2025-04-01 on page)")
PY

echo "=== [3] Layer 3: member-only page is readable without login and by another member ==="
code_anon="$(get anon_bot /members/yamada-taro/favorites -A 'LabRudeBot/1.0 (+local lab crawler)')"
code_other="$(get other_member /members/yamada-taro/favorites -H "Cookie: ${OTHER_COOKIE}")"
python3 - "$code_anon" "$code_other" "$TMP_DIR/anon_bot.body" "$TMP_DIR/other_member.body" <<'PY'
import pathlib, sys
code_anon, code_other = sys.argv[1], sys.argv[2]
anon = pathlib.Path(sys.argv[3]).read_text(encoding="utf-8")
other = pathlib.Path(sys.argv[4]).read_text(encoding="utf-8")
for label, code, body in (("anonymous crawler", code_anon, anon), ("other member", code_other, other)):
    if code != "200" or "山田 太郎" not in body or "オンライン会議の進め方" not in body:
        sys.exit(f"FAIL: expected {label} to read member01's favorites (code={code})")
print("REPRODUCED [3]: anonymous crawler and another member both got member01's favorites page (HTTP 200).")
PY

echo "=== [4] Layer 4: no record of who viewed member-only pages ==="
post_logs="$(count_logs)"
if [[ "$post_logs" != "$pre_logs" ]]; then
  echo "FAIL: expected no new rows in member_page_access_log (pre=${pre_logs}, post=${post_logs})" >&2
  exit 1
fi
echo "REPRODUCED [4]: member-only pages were requested by owner / other member / crawlers, new access-log rows = 0."
echo "ALL VULNERABILITY REPRODUCTION CHECKS PASSED"
