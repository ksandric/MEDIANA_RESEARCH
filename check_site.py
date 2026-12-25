"""Check a copy of the site before it goes live: start it on a free port and open every page.

update.sh runs this on a new commit in a temporary folder; exit code 1 keeps the old version online.
By hand: python check_site.py
"""
from __future__ import annotations

import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import uvicorn

import run_site

LEFTOVER = re.compile(r"<!--MX:[A-Z]+-->|\{\{[A-Z_]+\}\}")  # template marks that were not filled in


def main() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(run_site.app, log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started:
        if not thread.is_alive() or time.time() > deadline:
            print("check: the site did not start")
            return 1
        time.sleep(0.05)

    problems = []

    def get(path: str) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(base + path, timeout=30) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, ""
        except OSError as e:
            problems.append(f"{path}: {e}")
            return 0, ""

    status, sitemap = get("/sitemap.xml")
    pages = [u[len(run_site.SITE_URL):] for u in re.findall(r"<loc>(.*?)</loc>", sitemap)]
    if status != 200 or not {"/", "/projects"} <= set(pages):
        problems.append(f"/sitemap.xml: HTTP {status}, {len(pages)} pages")

    csv = run_site.latest_csv()
    projects = run_site.project_list(csv.read_text(encoding="utf-8-sig")) if csv else []
    if not projects:
        problems.append("no projects in the newest CSV")

    files = set()  # pictures and fonts the pages use
    for path in pages:
        status, body = get(path)
        if status != 200:
            problems.append(f"{path}: HTTP {status}")
            continue
        titles = len(re.findall(r"<title>[^<]+</title>", body.split("</head>")[0]))
        if titles != 1:
            problems.append(f"{path}: {titles} titles")
        if found := LEFTOVER.search(body):
            problems.append(f"{path}: {found[0]} is not filled in")
        if f'rel="canonical" href="{run_site.SITE_URL}{path}"' not in body:
            problems.append(f"{path}: the canonical address is not its own")
        files.update(re.findall(r"/static/(?:images|fonts)/[\w./-]+", body))

    for path in sorted(files):
        if not (run_site.BASE_DIR / path[1:]).is_file():
            problems.append(f"{path} is missing")

    if csv and get(f"/{csv.name}")[0] != 200:
        problems.append(f"/{csv.name} does not download")
    if get("/no-such-page")[0] != 404:
        problems.append("/no-such-page is not a 404")

    server.should_exit = True
    thread.join(10)
    for p in problems:
        print("check:", p)
    print(f"check: {len(pages)} pages, {len(projects)} projects, problems: {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
