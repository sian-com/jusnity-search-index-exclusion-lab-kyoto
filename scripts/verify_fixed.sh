#!/usr/bin/env bash
# solution ブランチの4層の修正を、層ごとに独立して検証する（1層でも戻すと失敗する）。
set -euo pipefail

cd "$(dirname "$0")/.."
PORT="${LAB_PORT:-22360}"
BASE_URL="http://127.0.0.1:${PORT}"
M1="lab_session=demo-session-member01"
M2="lab_session=demo-session-member02"
M3="lab_session=demo-session-member03"
BOT_UA="LabRudeBot/1.0 (+local lab crawler)"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "=== [0] Waiting for service readiness (${BASE_URL}/ready) ==="
ready_ok=0
for _ in $(seq 1 30); do
  resp="$(curl -fsS -m 2 "${BASE_URL}/ready" 2>/dev/null || true)"
  if printf '%s' "$resp" | python3 -c 'import sys,json; d=json.load(sys.stdin); sys.exit(0 if d.get("service")=="jusnity-learning-portal-lab" and d.get("variant")=="hardened-solution" and d.get("members_seeded")==4 else 1)' 2>/dev/null; then
    ready_ok=1
    break
  fi
  sleep 1
done
if [[ "$ready_ok" -ne 1 ]]; then
  echo "ERROR: jusnity-learning-portal-lab (hardened-solution) did not become ready on ${BASE_URL}" >&2
  exit 1
fi

# HTTP ステータスを返す。本文とヘッダーはファイルへ（リダイレクトはたどらない）。
get() {  # get <name> <path> [curl options...]
  local name="$1" path="$2"
  shift 2
  curl -sS -m 5 -o "$TMP_DIR/${name}.body" -D "$TMP_DIR/${name}.hdr" -w '%{http_code}' "$@" "${BASE_URL}${path}"
}
location_of() {
  python3 -c 'import sys; print(next((l.split(":",1)[1].strip() for l in open(sys.argv[1], encoding="utf-8") if l.lower().startswith("location:")), ""))' "$1"
}
expect_code() {  # expect_code <label> <actual> <expected>
  if [[ "$2" != "$3" ]]; then
    echo "FAIL: ${1}: expected HTTP ${3}, got ${2}" >&2
    exit 1
  fi
}
read_logs_after() {
  docker compose exec -T app python3 -c 'import os,sys,json,sqlite3; c=sqlite3.connect(os.environ["LAB_DB_PATH"]); c.row_factory=sqlite3.Row; print(json.dumps([dict(r) for r in c.execute("SELECT * FROM member_page_access_log WHERE log_id > ? ORDER BY log_id", (int(sys.argv[1]),))], ensure_ascii=False))' "$1"
}

# 本人の /mypage から、お気に入りページの URL を取り出す
expect_code "owner /mypage" "$(get mypage_m1 /mypage -H "Cookie: ${M1}")" 302
expect_code "member02 /mypage" "$(get mypage_m2 /mypage -H "Cookie: ${M2}")" 302
FAV1="$(location_of "$TMP_DIR/mypage_m1.hdr")"
FAV2="$(location_of "$TMP_DIR/mypage_m2.hdr")"
if [[ ! "$FAV1" =~ ^/favorites/[A-Za-z0-9_-]{16}$ || ! "$FAV2" =~ ^/favorites/[A-Za-z0-9_-]{16}$ || "$FAV1" == "$FAV2" ]]; then
  echo "FAIL: /mypage must redirect each member to a distinct /favorites/<16-char ref> (got '${FAV1}', '${FAV2}')" >&2
  exit 1
fi
expect_code "owner favorites" "$(get fav_m1 "$FAV1" -H "Cookie: ${M1}")" 200
expect_code "member02 favorites" "$(get fav_m2 "$FAV2" -H "Cookie: ${M2}")" 200

echo "=== [1] Layer 1: sitemap lists public pages only; member-only pages carry noindex (meta + X-Robots-Tag) ==="
expect_code "/sitemap.xml" "$(get sitemap /sitemap.xml)" 200
expect_code "/robots.txt" "$(get robots /robots.txt)" 200
expect_code "/videos/101" "$(get video101 /videos/101)" 200
expect_code "/login" "$(get login /login)" 200
expect_code "/sitemap.xml (spoofed Host)" "$(get sitemap_spoof /sitemap.xml -H 'Host: attacker.example')" 200
expect_code "/robots.txt (spoofed Host)" "$(get robots_spoof /robots.txt -H 'Host: attacker.example')" 200
python3 scripts/lab_crawler.py --base "$BASE_URL" --mode polite --out "$TMP_DIR/polite.json" > /dev/null

python3 - "$TMP_DIR" <<'PY'
import json, pathlib, re, sys
from urllib.parse import urlsplit

d = pathlib.Path(sys.argv[1])
rd = lambda n: (d / n).read_text(encoding="utf-8")

def meta_robots(body):
    m = re.search(r'<meta name="robots" content="([^"]*)">', body)
    return m.group(1) if m else None

def header(hdr_text, name):
    for line in hdr_text.splitlines():
        k, _, v = line.partition(":")
        if k.strip().lower() == name:
            return v.strip()
    return None

paths = [urlsplit(x).path for x in re.findall(r"<loc>(.*?)</loc>", rd("sitemap.body"))]
for name in ("sitemap_spoof", "robots_spoof"):
    if "attacker.example" in rd(f"{name}.body"):
        sys.exit(f"FAIL: {name}: base URL must come from configuration, not the Host header")
if paths != ["/", "/videos/101", "/videos/102", "/videos/103"]:
    sys.exit(f"FAIL: sitemap must list exactly the public pages, got {paths}")

robots = rd("robots.body").splitlines()
if "User-agent: *" not in robots or "Disallow: /" in robots or not any(l.startswith("Sitemap: ") for l in robots):
    sys.exit(f"FAIL: unexpected robots.txt {robots}")

if header(rd("video101.hdr"), "x-robots-tag") is not None or meta_robots(rd("video101.body")) != "index,follow":
    sys.exit("FAIL: public video page must stay indexable (index,follow, no X-Robots-Tag)")

for name in ("fav_m1", "fav_m2", "mypage_m1", "login"):
    xr = (header(rd(f"{name}.hdr"), "x-robots-tag") or "").replace(" ", "").lower()
    if "noindex" not in xr or "nofollow" not in xr:
        sys.exit(f"FAIL: {name} response lacks X-Robots-Tag noindex,nofollow (got {xr!r})")
for name in ("fav_m1", "fav_m2", "login"):
    if meta_robots(rd(f"{name}.body")) != "noindex,nofollow":
        sys.exit(f"FAIL: {name} page lacks <meta name=robots content=noindex,nofollow>")

crawl = json.loads(rd("polite.json"))
indexed = [x["path"] for x in crawl["index"]]
if indexed != ["/", "/videos/101", "/videos/102", "/videos/103"]:
    sys.exit(f"FAIL: polite crawler index must contain public pages only, got {indexed}")
dump = json.dumps(crawl, ensure_ascii=False)
for marker in ("山田 太郎", "佐藤 花子", "鈴木 一郎", "高橋 美咲", "2025-04-01", "2025-06-15", "2025-09-30"):
    if marker in dump:
        sys.exit(f"FAIL: polite crawler index contains {marker!r}")
print("PASS [1]: sitemap = 4 public URLs, member pages/login carry meta + X-Robots-Tag noindex, polite index has no member data.")
PY

echo "=== [2] Layer 2: no names / join dates / name-based slugs in member page URL, title, or body ==="
expect_code "owner legacy name-based URL" "$(get legacy_m1 /members/yamada-taro/favorites -H "Cookie: ${M1}")" 404
python3 - "$TMP_DIR" "$FAV1" "$FAV2" <<'PY'
import pathlib, re, sys

d = pathlib.Path(sys.argv[1])
fav1, fav2 = sys.argv[2], sys.argv[3]
rd = lambda n: (d / n).read_text(encoding="utf-8")
pii = ["山田", "太郎", "佐藤", "花子", "鈴木", "一郎", "高橋", "美咲",
       "2025-04-01", "2025-06-15", "2025-09-30", "2026-01-20",
       "@example.invalid", "090-0000-", "サンプル市",
       "yamada", "taro", "sato", "hanako", "suzuki", "ichiro", "takahashi", "misaki"]

for url in (fav1, fav2):
    for p in pii:
        if p in url:
            sys.exit(f"FAIL: favorites URL {url} contains {p!r}")

for name in ("fav_m1", "fav_m2", "legacy_m1", "mypage_m1"):
    text = rd(f"{name}.hdr") + rd(f"{name}.body")
    for p in pii:
        if p in text:
            sys.exit(f"FAIL: {name} response contains personal marker {p!r}")

m1, m2 = rd("fav_m1.body"), rd("fav_m2.body")
title = re.search(r"<title>(.*?)</title>", m1, re.S)
h1 = re.search(r"<h1>(.*?)</h1>", m1, re.S)
if not title or title.group(1) != "お気に入り一覧｜学び直しポータル（ラボ）" or not h1 or h1.group(1) != "お気に入り一覧":
    sys.exit("FAIL: favorites page title/h1 must be the generic 'お気に入り一覧'")
if not ("表計算のはじめかた" in m1 and "オンライン会議の進め方" in m1 and "業務改善の基礎" not in m1):
    sys.exit("FAIL: owner (member01) must still see exactly their own favorites (101, 103)")
if not ("業務改善の基礎" in m2 and "表計算のはじめかた" not in m2 and "オンライン会議の進め方" not in m2):
    sys.exit("FAIL: member02 must still see exactly their own favorites (102)")
print(f"PASS [2]: favorites URLs are random refs ({len(fav1)} chars path), titles generic, no names/dates/slugs; legacy name URL = 404; owners still see their lists.")
PY

echo "=== [3] Layer 3: member-only pages require the owner's session ==="
expect_code "anonymous favorites" "$(get anon_fav "$FAV1")" 302
expect_code "crawler favorites" "$(get bot_fav "$FAV1" -A "$BOT_UA")" 302
expect_code "invalid session favorites" "$(get bad_fav "$FAV1" -H 'Cookie: lab_session=not-a-real-session-token')" 302
expect_code "anonymous /mypage" "$(get anon_mypage /mypage)" 302
expect_code "other member favorites" "$(get m2_fav1 "$FAV1" -H "Cookie: ${M2}")" 404
expect_code "owner unknown ref" "$(get m1_unknown /favorites/AAAAAAAAAAAAAAAA -H "Cookie: ${M1}")" 404
expect_code "anonymous legacy URL" "$(get anon_legacy /members/yamada-taro/favorites -A "$BOT_UA")" 404
EXPIRED="expired-session-for-verify"
docker compose exec -T app python3 -c 'import os,sys,time,sqlite3; c=sqlite3.connect(os.environ["LAB_DB_PATH"]); c.execute("INSERT OR REPLACE INTO sessions (session_token, member_id, expires_at) VALUES (?, 1, ?)", (sys.argv[1], int(time.time()) - 1)); c.commit()' "$EXPIRED"
expect_code "expired session favorites" "$(get expired_fav "$FAV1" -H "Cookie: lab_session=${EXPIRED}")" 302
login_code="$(curl -sS -m 5 -o /dev/null -D "$TMP_DIR/login_m4.hdr" -w '%{http_code}' --data 'login_id=member04&password=lab-demo-pass' "${BASE_URL}/login")"
expect_code "member04 login" "$login_code" 303
M4_TOKEN="$(python3 -c 'import re,sys; m=re.search(r"(?im)^set-cookie:\s*lab_session=([A-Za-z0-9_-]+);[^\r\n]*max-age=([0-9]+)", open(sys.argv[1], encoding="utf-8").read()); print(m.group(1) if m and 0 < int(m.group(2)) <= 3600 else "")' "$TMP_DIR/login_m4.hdr")"
if [[ -z "$M4_TOKEN" ]]; then
  echo "FAIL: login must issue a lab_session cookie with a Max-Age of at most 1 hour" >&2
  exit 1
fi
expect_code "member04 /mypage after login" "$(get m4_mypage /mypage -H "Cookie: lab_session=${M4_TOKEN}")" 302
expect_code "member04 logout" "$(get m4_logout /logout -X POST -H "Cookie: lab_session=${M4_TOKEN}")" 303
expect_code "member04 /mypage after logout" "$(get m4_after /mypage -H "Cookie: lab_session=${M4_TOKEN}")" 302
python3 scripts/lab_crawler.py --base "$BASE_URL" --mode rude --seed "$FAV1" --seed "$FAV2" \
  --seed /members/yamada-taro/favorites --seed /members/sato-hanako/favorites --out "$TMP_DIR/rude.json" > /dev/null

python3 - "$TMP_DIR" <<'PY'
import json, pathlib, sys

d = pathlib.Path(sys.argv[1])
rd = lambda n: (d / n).read_text(encoding="utf-8")

def header(hdr_text, name):
    for line in hdr_text.splitlines():
        k, _, v = line.partition(":")
        if k.strip().lower() == name:
            return v.strip()
    return None

for name in ("anon_fav", "bot_fav", "bad_fav", "anon_mypage", "expired_fav", "m4_after"):
    if header(rd(f"{name}.hdr"), "location") != "/login":
        sys.exit(f"FAIL: {name} must redirect to /login")
if not (header(rd("m4_mypage.hdr"), "location") or "").startswith("/favorites/"):
    sys.exit("FAIL: a freshly logged-in member must reach their own favorites from /mypage")
for name in ("anon_fav", "bot_fav", "bad_fav", "m2_fav1", "m1_unknown", "anon_legacy"):
    body = rd(f"{name}.body")
    for marker in ("山田 太郎", "オンライン会議の進め方", "表計算のはじめかた"):
        if marker in body:
            sys.exit(f"FAIL: {name} leaked {marker!r}")
for name in ("fav_m1", "anon_fav", "m2_fav1"):
    cc = (header(rd(f"{name}.hdr"), "cache-control") or "").lower()
    if "no-store" not in cc or "private" not in cc:
        sys.exit(f"FAIL: {name} must send Cache-Control: private, no-store (got {cc!r})")

crawl = json.loads(rd("rude.json"))
bad = [x["path"] for x in crawl["index"] if x["path"].startswith(("/favorites", "/members", "/mypage"))]
dump = json.dumps(crawl["index"], ensure_ascii=False)
if bad or any(n in dump for n in ("山田 太郎", "佐藤 花子", "鈴木 一郎", "高橋 美咲")):
    sys.exit(f"FAIL: rude crawler (ignores robots/noindex) indexed member pages: {bad}")
print("PASS [3]: anonymous / crawler / invalid / expired / logged-out session -> 302 /login, other member & unknown ref -> 404, no-store, rude crawler indexed no member page.")
PY

echo "=== [4] Layer 4: every member-page request is recorded 1-to-1 without personal data ==="
start_id="$(docker compose exec -T app python3 -c 'import os,sqlite3; c=sqlite3.connect(os.environ["LAB_DB_PATH"]); print(c.execute("SELECT coalesce(max(log_id),0) FROM member_page_access_log").fetchone()[0])')"
if [[ ! "$start_id" =~ ^[0-9]+$ || "$start_id" -lt 1 ]]; then
  echo "FAIL: expected earlier member-page requests to be recorded (max log_id=${start_id})" >&2
  exit 1
fi
expect_code "L4 owner favorites" "$(get l4_1 "$FAV1" -H "Cookie: ${M1}")" 200
expect_code "L4 anonymous favorites" "$(get l4_2 "$FAV1")" 302
expect_code "L4 crawler favorites" "$(get l4_3 "$FAV1" -A "$BOT_UA")" 302
expect_code "L4 other member favorites" "$(get l4_4 "$FAV1" -H "Cookie: ${M2}")" 404
expect_code "L4 anonymous legacy URL" "$(get l4_5 /members/yamada-taro/favorites)" 404
expect_code "L4 owner /mypage" "$(get l4_6 /mypage -H "Cookie: ${M1}")" 302
expect_code "L4 member03 unknown ref" "$(get l4_7 /favorites/AAAAAAAAAAAAAAAA -H "Cookie: ${M3}")" 404
read_logs_after "$start_id" > "$TMP_DIR/new_logs.json"
read_logs_after 0 > "$TMP_DIR/all_logs.json"
# 記録は追記専用（app の DB 接続からの UPDATE・DELETE はトリガーで拒否される）
for stmt in "UPDATE member_page_access_log SET decision = 'allowed'" "DELETE FROM member_page_access_log"; do
  if docker compose exec -T app python3 -c 'import os,sys,sqlite3; c=sqlite3.connect(os.environ["LAB_DB_PATH"]); c.execute(sys.argv[1]); c.commit()' "$stmt" > /dev/null 2>&1; then
    echo "FAIL: access log must be append-only, but '${stmt}' succeeded" >&2
    exit 1
  fi
done
# 形の崩れた要求（要求行にパスを含む 400）でも、標準出力に参照値を出さない
docker compose exec -T app python3 -c 'import socket,sys; s=socket.create_connection(("127.0.0.1",8000),3); s.sendall(("GET /favorites/"+sys.argv[1]+" extra HTTP/1.1\r\n\r\n").encode()); s.recv(4096); s.close()' "${FAV1#/favorites/}" > /dev/null
sleep 1
docker compose logs --no-color app > "$TMP_DIR/app_stdout.log"
docker compose logs --no-color gateway > "$TMP_DIR/gateway_stdout.log"
for marker in "${FAV1#/favorites/}" "${FAV2#/favorites/}" yamada-taro sato-hanako demo-session "$EXPIRED"; do
  for svc in app gateway; do
    if grep -qF -- "$marker" "$TMP_DIR/${svc}_stdout.log"; then
      echo "FAIL: ${svc} stdout access log contains '${marker}' (favorites refs / name slugs / session values must be masked)" >&2
      exit 1
    fi
  done
done
for svc in app gateway; do
  if ! grep -qF -- "/favorites/*" "$TMP_DIR/${svc}_stdout.log"; then
    echo "FAIL: ${svc} stdout access log should record member-page requests with the path masked as /favorites/*" >&2
    exit 1
  fi
done
if ! grep -qF -- "request error (code 400)" "$TMP_DIR/app_stdout.log"; then
  echo "FAIL: a malformed request line should be logged as 'request error (code 400)' without the request line" >&2
  exit 1
fi

python3 - "$TMP_DIR/new_logs.json" "$TMP_DIR/all_logs.json" "${FAV1#/favorites/}" <<'PY'
import json, pathlib, sys

rows = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
all_raw = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
ref1 = sys.argv[3]
expected = [
    ("favorites", ref1, "owner", 1, "allowed", 200),
    ("favorites", ref1, "anonymous", None, "denied", 302),
    ("favorites", ref1, "crawler", None, "denied", 302),
    ("favorites", ref1, "other_member", 2, "denied", 404),
    ("legacy_member_path", "-", "anonymous", None, "denied", 404),
    ("mypage", "self", "owner", 1, "allowed", 302),
    ("favorites", "unknown", "member", 3, "denied", 404),
]
actual = [(r["page_kind"], r["target_ref"], r["actor_kind"], r["actor_member_id"], r["decision"], r["http_status"]) for r in rows]
if actual != expected:
    sys.exit(f"FAIL: access log mismatch\nexpected ({len(expected)}): {expected}\nactual   ({len(actual)}): {actual}")
if any(not r.get("accessed_at") for r in rows):
    sys.exit("FAIL: accessed_at missing")
for marker in ("山田", "佐藤", "鈴木", "高橋", "yamada", "sato-", "suzuki", "takahashi", "2025-04-01",
               "@example.invalid", "090-0000-", "demo-session", "not-a-real-session", "expired-session", "LabRudeBot", "LabPoliteBot"):
    if marker in all_raw:
        sys.exit(f"FAIL: access log contains {marker!r}")
print(f"PASS [4]: {len(actual)} requests recorded 1-to-1 (owner/other_member/member/anonymous/crawler, allowed/denied) with no personal data, slugs, session values or raw UA; log is append-only; app/gateway stdout masked.")
PY

echo "ALL FIXED VERIFICATION CHECKS PASSED"
