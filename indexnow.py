"""Tell Bing and other IndexNow search engines which pages changed.

Opens every page of the sitemap on the local site, compares it with what was there last time and posts
only the new, changed and removed addresses; update.sh runs it after a deploy. The first run sends them all.
The key lives in indexnow.key and is served at /<key>.txt by run_site.py.

By hand, to see the list without sending it: python indexnow.py --dry-run
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

SITE_URL = "https://mediana-research.com"
LOCAL_URL = "http://127.0.0.1:8080"  # the same pages without the trip through the network
BASE_DIR = Path(__file__).resolve().parent
KEY = (BASE_DIR / "indexnow.key").read_text().strip()
STATE_FILE = BASE_DIR / ".git" / "mediana-indexnow.json"  # inside .git, so the hard reset leaves it alone


def fetch(path: str) -> bytes:
    with urllib.request.urlopen(LOCAL_URL + path, timeout=30) as r:
        return r.read()


def main() -> int:
    paths = [u[len(SITE_URL):] for u in re.findall(r"<loc>(.*?)</loc>", fetch("/sitemap.xml").decode())]
    if not paths:
        print("IndexNow: the sitemap is empty")
        return 1
    now = {path: hashlib.md5(fetch(path)).hexdigest() for path in paths}
    try:
        before = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        before = {}
    changed = [path for path in now if before.get(path) != now[path]]
    changed += [path for path in before if path not in now]  # removed pages are reported too
    if "--dry-run" in sys.argv:
        print("\n".join(changed))
        print(f"IndexNow: {len(changed)} of {len(now)} pages to send")
        return 0
    if not changed:
        print("IndexNow: no pages changed")
        return 0

    body = json.dumps({
        "host": SITE_URL.split("//")[1],
        "key": KEY,
        "keyLocation": f"{SITE_URL}/{KEY}.txt",
        "urlList": [SITE_URL + path for path in changed],
    }).encode()
    req = urllib.request.Request(
        "https://api.indexnow.org/indexnow", body,
        {"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        print(f"IndexNow: {len(changed)} of {len(now)} URLs sent, HTTP {r.status}")
    # Only after a successful answer: a failed list goes out again with the next update
    STATE_FILE.write_text(json.dumps(now))
    return 0


if __name__ == "__main__":
    sys.exit(main())
