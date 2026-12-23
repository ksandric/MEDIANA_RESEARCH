from __future__ import annotations

import gzip
import hashlib
import html
import json
import csv
import io
import mimetypes
import re
import subprocess
from bisect import bisect_right
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import formatdate
from functools import lru_cache
from pathlib import Path
from statistics import quantiles
from typing import Optional
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
HTML_DIR = STATIC_DIR / "html"
INDEX_FILE = HTML_DIR / "page.html"
DRAFTS_DIR = BASE_DIR / "drafts"
EXPLORER_FILE = HTML_DIR / "explorer.html"  # project explorer widget, filled from the newest CSV
CHARTS_FILE = HTML_DIR / "charts.html"  # market charts in tabs on "/", filled from the newest CSV and research
BTC_FILE = STATIC_DIR / "btc-usd.csv"  # month-end bitcoin price, kept by sync_btc.py
PROJECTS_FILE = HTML_DIR / "projects.html"  # standalone page for the widget: /projects

mimetypes.add_type("image/avif", ".avif")  # unknown to Python 3.9, which served it as text

SITE_URL = "https://mediana-research.com"
INDEXNOW_KEY_FILE = BASE_DIR / "indexnow.key"  # IndexNow key: public by design, served at /<key>.txt
SITE_NAME = "Mediana Research"
ICON_URL = "/static/images/icon-180.png"
SHARE_IMAGE_URL = f"{SITE_URL}/static/images/icon-512.png"

MONTHS_RU = ["январь", "февраль", "март", "апрель", "май", "июнь",
             "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
MONTHS_EN = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]

DOWNLOAD_SUFFIXES = {".pdf", ".csv"}
TITLE_TAG = re.compile(rb"<title>.*?</title>", re.S | re.I)
DESCRIPTION_TAG = re.compile(rb'<meta\s+name="description"[^>]*>\s*', re.I)
HTML_TAG = re.compile(rb"<html(?![^>]*\blang=)", re.I)
CHARSET_TAG = re.compile(rb"<meta\s[^>]*charset=[^>]*>", re.I)
RESEARCH_PDF = re.compile(rf"mediana-research_({'|'.join(MONTHS_EN)})(\d{{4}})\.pdf")
DATA_CSV = re.compile(r"mediana-research_(0[1-9]|1[0-2])(\d{4})\.csv")
EXPLORER_MARK = "<!--MX:EXPLORER-->"
CSV_MARK = "<!--MX:CSV-->"
SLUGS_MARK = "<!--MX:SLUGS-->"
RETURNS_MARK = "<!--MX:RETURNS-->"
CHARTS_MARK = "<!--MX:CHARTS-->"
CHART_DATA_MARK = "<!--MX:CHARTDATA-->"
INDEX_SERIES = re.compile(r'"idx": (\[\[.*?\]\])')  # published MEDIANA index inside a research page
HEAT_EDGES = [-20, -10, -5, -2, 0, 2, 5, 10, 20]  # heatmap rows, % a month; the same rows are named in charts.html
MONTH_COLUMN = re.compile(r"(0[1-9]|1[0-2])\.(\d{2})")  # 05.21 ... 09.26
OLD_NAME = re.compile(r"\(\s*ex\b\.?\s*([^)]*)\)?", re.I)  # "Meritocracy (ex. Old name)"
CYRILLIC = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", (
    "a b v g d e e zh z i y k l m n o p r s t u f h ts ch sh sch  y  e yu ya").split(" ")))
SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/e/2PACX-1vR04aAelBkYuAAWPwcN1cY5gu_8yQ8EDbyBoEe1xPfObbaO0bMUUlx6DkuHLsNLUCX9azVcsImTVXxf/pubhtml"
)
PR_LINK = re.compile(r'<a href="/pr/(\d{4})/(\d{2})/(\d{2})">(.*?)</a>(?:.*?/(pr_\d+\.pdf)")?')

# Yandex.Metrika for the research and press-release pages, added while serving like the SEO tags.
# "/" and "/projects" carry the same counter in their templates.
METRIKA = b"""<script>
(function(m,e,t,r,i,k,a){m[i]=m[i]||function(){(m[i].a=m[i].a||[]).push(arguments)};
m[i].l=1*new Date();
for (var j = 0; j < document.scripts.length; j++) {if (document.scripts[j].src === r) { return; }}
k=e.createElement(t),a=e.getElementsByTagName(t)[0],k.async=1,k.src=r,a.parentNode.insertBefore(k,a)})
(window, document, "script", "https://mc.yandex.ru/metrika/tag.js", "ym");
ym(94917498, "init", {clickmap:true, trackLinks:true, accurateTrackBounce:true});
</script>"""

NOT_FOUND_PAGE = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<title>Страница не найдена | {SITE_NAME}</title>
<meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="{ICON_URL}" type="image/png">
</head>
<body style="font-family: sans-serif; text-align: center; padding: 48px 16px; color: #332b40;">
<h1>404</h1>
<p>Такой страницы нет.</p>
<p><a href="/">На главную {SITE_NAME}</a></p>
</body>
</html>
"""

@asynccontextmanager
async def lifespan(_: FastAPI):
    # Build "/" and "/projects" once at startup, so the first visitor gets them from the cache.
    for template in (INDEX_FILE, PROJECTS_FILE):
        rendered_page(template)
    yield


app = FastAPI(title=SITE_NAME, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/static/images", StaticFiles(directory=STATIC_DIR / "images"), name="images")


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
    if exc.status_code == 404:
        return HTMLResponse(NOT_FOUND_PAGE, status_code=404)
    return await http_exception_handler(request, exc)


# ---------------------------------------------------------------- SEO

def seo_head(*, title: str, headline: str, description: str, path: str,
             published: Optional[str] = None, pdf: Optional[str] = None) -> bytes:
    """<head> block for a research / press-release page.

    Those pages are pdf2htmlEX exports with an empty <title>, so the tags are
    added while serving: a new month needs no manual SEO work.
    """
    url = SITE_URL + path
    article = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": headline,
        "description": description,
        "inLanguage": "ru",
        "mainEntityOfPage": url,
        "image": [SHARE_IMAGE_URL],
        "author": {"@type": "Organization", "name": SITE_NAME, "url": SITE_URL + "/"},
        "publisher": {
            "@type": "Organization",
            "name": SITE_NAME,
            "logo": {"@type": "ImageObject", "url": SHARE_IMAGE_URL},
        },
    }
    if published:
        article["datePublished"] = published
    breadcrumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE_URL + "/"},
            {"@type": "ListItem", "position": 2, "name": headline, "item": url},
        ],
    }
    e = html.escape
    lines = [
        f"<title>{e(title)}</title>",
        f'<meta name="description" content="{e(description)}"/>',
        f'<link rel="canonical" href="{url}"/>',
        '<meta property="og:type" content="article"/>',
        f'<meta property="og:site_name" content="{SITE_NAME}"/>',
        '<meta property="og:locale" content="ru_RU"/>',
        f'<meta property="og:title" content="{e(headline)}"/>',
        f'<meta property="og:description" content="{e(description)}"/>',
        f'<meta property="og:url" content="{url}"/>',
        f'<meta property="og:image" content="{SHARE_IMAGE_URL}"/>',
        '<meta name="twitter:card" content="summary"/>',
        f'<link rel="icon" href="{ICON_URL}" type="image/png" sizes="180x180"/>',
        f'<link rel="apple-touch-icon" href="{ICON_URL}"/>',
    ]
    if published:
        lines.append(f'<meta property="article:published_time" content="{published}"/>')
    if pdf:
        lines.append(f'<link rel="alternate" type="application/pdf" href="{SITE_URL}/{pdf}"/>')
    for data in (article, breadcrumbs):
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        lines.append(f'<script type="application/ld+json">{payload}</script>')
    return "\n".join(lines).encode()


@lru_cache(maxsize=1)
def _press_releases(index_mtime: int) -> dict[tuple[str, str, str], tuple[str, Optional[str]]]:
    text = INDEX_FILE.read_text(encoding="utf-8")
    return {
        (y, m, d): (html.unescape(title).strip(), pdf)
        for y, m, d, title, pdf in PR_LINK.findall(text)
    }


def press_releases() -> dict[tuple[str, str, str], tuple[str, Optional[str]]]:
    """Press-release titles and PDFs, taken from the list on the index page."""
    return _press_releases(INDEX_FILE.stat().st_mtime_ns)


def research_pdf(year: str, month: str) -> Optional[str]:
    name = f"mediana-research_{MONTHS_EN[int(month) - 1]}{year}.pdf"
    return name if (STATIC_DIR / name).is_file() else None


def research_draft(year: str, month: str) -> Path:
    return DRAFTS_DIR / f"mediana-research_{month}{year}.html"


def research_path(year: str, month: str) -> Optional[str]:
    """Address of a month's research page.

    From August 2026 on a month is an HTML research in drafts/ and lives at /{year}/{month};
    earlier months are pdf2htmlEX exports at /article/{year}/{month}.
    """
    if research_draft(year, month).is_file():
        return f"/{year}/{month}"
    if (HTML_DIR / f"{month}{year}.html").is_file():
        return f"/article/{year}/{month}"
    return None


def research_head(year: str, month: str) -> bytes:
    period = f"{MONTHS_RU[int(month) - 1]} {year}"
    pdf = research_pdf(year, month)
    return seo_head(
        title=f"Алготрейдинг криптовалют: исследование рынка за {period} | {SITE_NAME}",
        headline=f"Рынок алгоритмического трейдинга криптовалют: исследование за {period}",
        description=(
            f"Исследование {SITE_NAME} «Рынок алгоритмического трейдинга криптовалют» за {period}: "
            "доходность, убыточность и выживаемость алготрейдинговых проектов, индекс MEDIANA. "
            + ("Отчёт в PDF и данные в CSV." if pdf else "Данные в CSV.")
        ),
        path=research_path(year, month) or f"/article/{year}/{month}",
        pdf=pdf,
    )


def pdf_canonical(name: str) -> Optional[str]:
    """HTML page a PDF duplicates, so search engines index the page, not the file."""
    if m := RESEARCH_PDF.fullmatch(name):
        month = f"{MONTHS_EN.index(m[1]) + 1:02d}"
        if path := research_path(m[2], month):
            return SITE_URL + path
    for (y, mo, d), (_, pdf) in press_releases().items():
        if pdf == name:
            return f"{SITE_URL}/pr/{y}/{mo}/{d}"
    return None


# ---------------------------------------------------------------- pages

def html_page(request: Request, path: Path, head: bytes) -> Response:
    if not path.is_file():
        raise HTTPException(status_code=404)
    stat = path.stat()
    # "head-first" names the page layout: change it when the code below starts building pages differently.
    etag = '"' + hashlib.md5(f"head-first-{stat.st_mtime_ns}-{stat.st_size}-".encode() + head + METRIKA).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Last-Modified": formatdate(stat.st_mtime, usegmt=True),
        "Cache-Control": "public, max-age=300",
    }
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)

    data = path.read_bytes()
    if b"mc.yandex.ru/metrika" not in data:  # May 2023 has the counter in its file
        head += b"\n" + METRIKA
    if b'name="description"' in head:
        data = DESCRIPTION_TAG.sub(b"", data)  # the head brings its own
    data = TITLE_TAG.sub(b"", data, count=1)
    # The tags go to the top of <head>, right after the charset: pdf2htmlEX pages carry over
    # 100 KB of inline CSS and JS there, and Bing misses a title that comes after it.
    data, placed = CHARSET_TAG.subn(lambda m: m[0] + b"\n" + head, data, count=1)
    if not placed:
        data = data.replace(b"<head>", b"<head>\n" + head, 1)
    data = HTML_TAG.sub(b'<html lang="ru"', data, count=1)
    return Response(data, media_type="text/html; charset=utf-8", headers=headers)


# ---------------------------------------------------------------- project explorer

def latest_csv() -> Optional[Path]:
    """Newest monthly data file: static/mediana-research_MMYYYY.csv with the latest year and month.

    A new month needs only its CSV dropped into static/: "/" and "/projects" pick it up by themselves.
    """
    found = [
        ((int(m[2]), int(m[1])), f)
        for f in STATIC_DIR.glob("mediana-research_*.csv")
        if (m := DATA_CSV.fullmatch(f.name))
    ]
    return max(found)[1] if found else None


def _number(cell: str) -> Optional[float]:
    """CSV number in Russian notation: "1 122,40" -> 1122.4; empty or text -> None."""
    try:
        return float(cell.replace("\xa0", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None


def _pct(value: float) -> str:
    return f"{value:+.2f}".replace(".", ",").replace("-", "\u2212") + "%"


def _cell(value: Optional[float], total: str = "") -> str:
    """One table cell; total is the tooltip of the year's column."""
    if value is None:
        return '<td class="na">—</td>'
    # Colour strength grows with the size of the move, full at ±15%.
    alpha = min(abs(value) / 15, 1) * 0.55 + 0.08
    cls = "up" if value >= 0 else "down"
    extra = f' title="{total}"' if total else ""
    if total:
        cls += " total"
    return f'<td class="{cls}" style="--a:{alpha:.2f}"{extra}>{_pct(value)}</td>'


def returns_table(data: str) -> str:
    """Average monthly return of all projects, by year and month, from a month's CSV.

    Each month is the mean over the projects that have a figure for it (the same as the CSV's
    "Среднее значение" row, without its rounding); a year is the months compounded.
    """
    rows = list(csv.reader(io.StringIO(data)))
    if not rows:
        return ""
    columns = [(j, int(m[1]), 2000 + int(m[2])) for j, h in enumerate(rows[0]) if (m := MONTH_COLUMN.fullmatch(h.strip()))]
    projects = [r for r in rows[1:] if r and r[0].strip()]  # the average row has no project name
    table: dict[int, dict[int, float]] = {}
    for j, month, year in columns:
        values = [v for r in projects if j < len(r) and (v := _number(r[j])) is not None]
        if values:
            table.setdefault(year, {})[month] = sum(values) / len(values)
    if not table:
        return ""
    last_year = max(table)
    head = "".join(f"<th>{m[:3].capitalize()}</th>" for m in MONTHS_RU)
    body = []
    for year in sorted(table, reverse=True):
        months = table[year]
        total = 1.0
        for r in months.values():
            total *= 1 + r / 100
        label = "С начала года" if year == last_year and max(months) < 12 else "За год"
        cells = "".join(_cell(months.get(m)) for m in range(1, 13))
        body.append(
            f'<tr><th scope="row">{year}</th>{cells}'
            f'{_cell((total - 1) * 100, label)}</tr>'
        )
    return (
        '<div class="returns"><table>'
        f'<thead><tr><th scope="col">Год</th>{head}<th scope="col" class="total">Итог</th></tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div>'
    )


def latest_draft() -> Optional[Path]:
    """Newest research page in drafts/."""
    found = [
        ((int(m[2]), int(m[1])), f)
        for f in DRAFTS_DIR.glob("mediana-research_*.html")
        if (m := re.fullmatch(r"mediana-research_(0[1-9]|1[0-2])(\d{4})", f.stem))
    ]
    return max(found)[1] if found else None


def _slug(name: str) -> str:
    latin = "".join(CYRILLIC.get(c, c) for c in name.lower())
    return re.sub(r"[^a-z0-9]+", "-", latin).strip("-") or "project"


@dataclass(frozen=True)
class Project:
    row: int  # row of the CSV
    name: str
    slug: str  # address of the card: /projects/{slug}
    first: str  # MM.YY
    last: str
    active: bool
    returns: tuple[float, ...]


def project_list(data: str) -> list[Project]:
    """Projects of a month's CSV with the address of each one's card.

    The address is the name without its "(ex. ...)" part. Projects that share it also get their
    first month, which never changes: trade-bm-0522.
    """
    rows = list(csv.reader(io.StringIO(data)))
    if not rows:
        return []
    columns = [(j, h.strip()) for j, h in enumerate(rows[0]) if MONTH_COLUMN.fullmatch(h.strip())]
    found = []
    for i, r in enumerate(rows[1:], 1):
        known = [(m, v) for j, m in columns if j < len(r) and (v := _number(r[j])) is not None]
        if known and r[0].strip():
            name = r[0].strip()
            found.append((i, name, _slug(OLD_NAME.sub("", name)), known))
    shared = Counter(slug for _, _, slug, _ in found)
    taken: Counter = Counter()
    projects = []
    for i, name, slug, known in found:
        if shared[slug] > 1:
            slug += "-" + known[0][0].replace(".", "")
        taken[slug] += 1
        if taken[slug] > 1:
            slug += f"-{taken[slug]}"
        projects.append(Project(i, name, slug, known[0][0], known[-1][0], known[-1][0] == columns[-1][1],
                                tuple(v for _, v in known)))
    return projects


def find_project(projects: list[Project], slug: str) -> Optional[Project]:
    """Project by address; an address from before a rename or before a namesake appeared still leads to it."""
    def started(p: Project) -> tuple[str, str]:
        return p.first[3:], p.first[:2]

    for matches in (
        lambda p: p.slug == slug,
        lambda p: _slug(OLD_NAME.sub("", p.name)) == slug,
        lambda p: any(_slug(old) == slug for old in OLD_NAME.findall(p.name)),
    ):
        if found := [p for p in projects if matches(p)]:
            return min(found, key=started)
    return None


def btc_series(months: list[str]) -> list[Optional[float]]:
    """What $1000 put into bitcoin on 1 April 2022 is worth at the end of each month, None where there is no price."""
    if not BTC_FILE.is_file():
        return []
    with BTC_FILE.open(encoding="utf-8", newline="") as f:
        price = {r["month"]: float(r["close"]) for r in csv.DictReader(f)}
    start = price.get("03.22")  # the close of March is the price on 1 April, the day the index starts
    if not start:
        return []
    return [round(price[m] / start * 1000, 2) if m in price else None for m in months]


def chart_data(data: str, research: str) -> dict:
    """Numbers for charts.html: monthly series from a month's CSV, the index from a research page."""
    rows = list(csv.reader(io.StringIO(data)))
    columns = [(j, h.strip()) for j, h in enumerate(rows[0]) if MONTH_COLUMN.fullmatch(h.strip())]
    projects, names = [], []
    slugs = {p.row: p.slug for p in project_list(data)}
    for row, r in enumerate(rows[1:], 1):
        returns = [_number(r[j]) if j < len(r) else None for j, _ in columns]
        if r and r[0].strip() and any(v is not None for v in returns):
            projects.append(returns)
            names.append((r[0].strip(), slugs[row]))
    size = len(columns)
    n, pos, q1, med, q3, heat = [], [], [], [], [], []
    for i in range(size):
        values = [p[i] for p in projects if p[i] is not None]
        n.append(len(values))
        pos.append(sum(v > 0 for v in values))
        counts = [0] * (len(HEAT_EDGES) + 1)  # projects in each range, from the worst up
        for v in values:
            counts[bisect_right(HEAT_EDGES, v)] += 1
        heat.append(counts)
        low, middle, high = quantiles(values, n=4, method="inclusive") if len(values) > 1 else (values or [0]) * 3
        q1.append(round(low, 2))
        med.append(round(middle, 2))
        q3.append(round(high, 2))

    born, died = [0] * size, [0] * size
    lives = []  # (months observed, closed)
    for p in projects:
        known = [i for i, v in enumerate(p) if v is not None]
        first, last = known[0], known[-1]
        if first:  # the first month is the starting sample, not an inflow
            born[first] += 1
        if last < size - 1:
            died[last + 1] += 1
        lives.append((last - first + 1, last < size - 1))

    # Kaplan-Meier: share of projects still working after t months; ends where fewer than 10 are left to watch.
    survival, share = [100.0], 1.0
    for t in range(1, size):
        watched = sum(months >= t for months, _ in lives)
        if watched < 10:
            break
        share *= 1 - sum(closed and months == t for months, closed in lives) / watched
        survival.append(round(share * 100, 1))

    # Equity of every project: $1000 put in before its first month, returns compounded; a wiped-out one stays at 0.
    equity = []  # [name, address of the card, index of the first month, [value before it, value after each month]]
    for (name, slug), p in zip(names, projects):
        known = [i for i, v in enumerate(p) if v is not None]
        value, curve = 1000.0, [1000]
        for v in p[known[0]:known[-1] + 1]:
            value = max(0.0, value * (1 + (v or 0) / 100))
            curve.append(round(value))
        equity.append([name, slug, known[0], curve])

    found = INDEX_SERIES.search(research)
    index = json.loads(found[1]) if found else []
    return {
        "months": [h for _, h in columns], "n": n, "pos": pos, "q1": q1, "med": med, "q3": q3,
        "born": born, "died": died, "survival": survival, "equity": equity, "heat": heat,
        "index": index,
        "btc": btc_series([m for m, _ in index]),
    }


@dataclass(frozen=True)
class CachedPage:
    body: bytes
    gzipped: bytes
    etag: str
    modified: str


def _signature(*paths: Optional[Path]) -> tuple:
    """Changes whenever one of the files is edited or replaced: the cache key of a rendered page."""
    return tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in paths if p)


@lru_cache(maxsize=8)
def _render(template: Path, csv: Optional[Path], draft: Optional[Path], signature: tuple) -> CachedPage:
    page = template.read_text(encoding="utf-8")
    if csv:
        m = DATA_CSV.fullmatch(csv.name)
        period = f"{MONTHS_RU[int(m[1]) - 1]} {m[2]}"
        data = csv.read_text(encoding="utf-8-sig").replace("</", "<\\/")  # keep it inside <script>
        charts = ""
        if CHARTS_MARK in page:
            numbers = chart_data(data, draft.read_text(encoding="utf-8") if draft else "")
            charts = (
                CHARTS_FILE.read_text(encoding="utf-8")
                .replace("{{PERIOD}}", period)
                .replace(RETURNS_MARK, returns_table(data))
                .replace(CHART_DATA_MARK, json.dumps(numbers, separators=(",", ":")))
            )
        widget = (
            EXPLORER_FILE.read_text(encoding="utf-8")
            .replace("{{CSV_NAME}}", csv.name)
            .replace("{{PERIOD}}", period)
            .replace(SLUGS_MARK, json.dumps({p.row: p.slug for p in project_list(data)}, separators=(",", ":")))
            .replace(CSV_MARK, data)
        )
    else:
        period = "последний месяц"
        charts = ""
        widget = f'<p><a class="more" href="{SHEET_URL}">Открыть сводную таблицу в Google Таблицах →</a></p>'
    body = (
        page.replace("{{PERIOD}}", period)
        .replace(CHARTS_MARK, charts)
        .replace(EXPLORER_MARK, widget)
        .encode()
    )
    newest = max(mtime for _, mtime, _ in signature) / 1e9
    return CachedPage(
        body=body,
        gzipped=gzip.compress(body, compresslevel=9, mtime=0),
        etag='W/"' + hashlib.md5(body).hexdigest() + '"',
        modified=formatdate(newest, usegmt=True),
    )


def rendered_page(template: Path) -> CachedPage:
    """Template with the explorer and the newest CSV inside, built once and kept in memory
    (plain and gzipped) until the template, the widget or the CSV changes."""
    csv, draft = latest_csv(), latest_draft()
    return _render(template, csv, draft, _signature(template, EXPLORER_FILE, CHARTS_FILE, BTC_FILE if BTC_FILE.is_file() else None, csv, draft))


def cached_html(request: Request, template: Path) -> Response:
    page = rendered_page(template)
    headers = {
        "ETag": page.etag,
        "Last-Modified": page.modified,
        "Cache-Control": "public, max-age=300",
        "Vary": "Accept-Encoding",
    }
    if page.etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    body = page.body
    if "gzip" in request.headers.get("accept-encoding", ""):
        body = page.gzipped
        headers["Content-Encoding"] = "gzip"  # GZipMiddleware leaves encoded responses alone
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


# ---------------------------------------------------------------- pages (continued)

@app.api_route("/", methods=["GET", "HEAD"])
def page_index(request: Request) -> Response:
    return cached_html(request, INDEX_FILE)


@app.api_route("/projects", methods=["GET", "HEAD"])
def page_projects(request: Request) -> Response:
    return cached_html(request, PROJECTS_FILE)


@lru_cache(maxsize=2)
def _projects_of(csv: Path, signature: tuple) -> list[Project]:
    return project_list(csv.read_text(encoding="utf-8-sig"))


@app.api_route("/projects/{slug}", methods=["GET", "HEAD"])
def page_project(request: Request, slug: str) -> Response:
    """Link to one project: the /projects page with that project's card open (explorer.html reads the address).

    Title and description are the project's own, for link previews; canonical stays /projects, because
    the page itself is the same for every project.
    """
    csv = latest_csv()
    project = find_project(_projects_of(csv, _signature(csv)), slug.lower()) if csv else None
    if not project:
        raise HTTPException(status_code=404)
    if project.slug != slug:
        return RedirectResponse(f"/projects/{project.slug}", status_code=302)
    total = 1.0
    for r in project.returns:
        total *= max(0.0, 1 + r / 100)

    def month(m: str) -> str:
        return f"{MONTHS_RU[int(m[:2]) - 1]} 20{m[3:]}"

    growth = f"{(total - 1) * 100:+,.0f}".replace(",", "\u00a0").replace("-", "\u2212")
    status = "работает" if project.active else f"закрыт, последний месяц — {month(project.last)}"
    title = f"{project.name}: доходность и просадка"
    description = (
        f"Доходность за всё время {growth}%, месяцев в выборке: {len(project.returns)}, первый — {month(project.first)}. "
        f"Статус: {status}. Доходность по месяцам и сравнение с рынком."
    )
    page = rendered_page(PROJECTS_FILE).body.decode()
    head, rest = page.split("</head>", 1)
    for tag, value in (
        (r"(<title>).*?(</title>)", f"{title} | {SITE_NAME}"),
        (r'(<meta name="description" content=").*?(">)', description),
        (r'(<meta property="og:title" content=").*?(">)', title),
        (r'(<meta property="og:description" content=").*?(">)', description),
        (r'(<meta property="og:url" content=").*?(">)', f"{SITE_URL}/projects/{project.slug}"),
    ):
        head = re.sub(tag, lambda m: m[1] + html.escape(value) + m[2], head, count=1, flags=re.S)
    return HTMLResponse(head + "</head>" + rest, headers={"Cache-Control": "public, max-age=300"})


@app.api_route("/article/{year}/{month}", methods=["GET", "HEAD"])
def page_article(request: Request, year: str, month: str) -> Response:
    if not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"0[1-9]|1[0-2]", month):
        raise HTTPException(status_code=404)
    if research_draft(year, month).is_file():
        # The month moved to /{year}/{month}: old links and search results follow it.
        return RedirectResponse(f"/{year}/{month}", status_code=301)
    return html_page(request, HTML_DIR / f"{month}{year}.html", research_head(year, month))


@app.api_route("/pr/{year}/{month}/{day}", methods=["GET", "HEAD"])
def page_press_release(request: Request, year: str, month: str, day: str) -> Response:
    if not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"\d{2}", month) or not re.fullmatch(r"\d{2}", day):
        raise HTTPException(status_code=404)
    date = f"{day}.{month}.{year}"
    headline, pdf = press_releases().get((year, month, day), (f"Пресс-релиз от {date}", None))
    head = seo_head(
        title=f"{headline} | {SITE_NAME}",
        headline=headline,
        description=(
            f"Пресс-релиз {SITE_NAME} от {date}: {headline}. "
            "Аналитика рынка алгоритмического трейдинга криптовалют."
        ),
        path=f"/pr/{year}/{month}/{day}",
        published=f"{year}-{month}-{day}",
        pdf=pdf,
    )
    return html_page(request, HTML_DIR / f"pr{day}{month}{year}.html", head)


@app.api_route("/{year}/{month}", methods=["GET", "HEAD"])
def page_research(request: Request, year: str, month: str) -> Response:
    """Month's research: standalone HTML built from the month's CSV (drafts/mediana-research_MMYYYY.html).

    The main address of every month from August 2026 on; /article/{year}/{month} redirects here.
    """
    if not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"0[1-9]|1[0-2]", month):
        raise HTTPException(status_code=404)
    return html_page(request, research_draft(year, month), research_head(year, month))


# ---------------------------------------------------------------- robots, sitemap, files

@app.api_route("/robots.txt", methods=["GET", "HEAD"])
def robots() -> PlainTextResponse:
    return PlainTextResponse(f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}/sitemap.xml\n")


@lru_cache(maxsize=1)
def commit_times() -> dict[str, int]:
    """Time of the last commit of every page and data file; empty outside a git repository.

    File dates do not work for the sitemap: a fresh clone gives every file the same one.
    Read once: a deploy restarts the site.
    """
    try:
        log = subprocess.run(
            ["git", "log", "--format=@%ct", "--name-only", "--", "static", "drafts"],
            cwd=BASE_DIR, capture_output=True, text=True, encoding="utf-8", timeout=20, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    times: dict[str, int] = {}
    commit = 0
    for line in log.splitlines():  # newest commit first
        if line.startswith("@"):
            commit = int(line[1:])
        elif line:
            times.setdefault(line, commit)
    return times


def last_modified(*paths: Optional[Path]) -> str:
    """Date of the latest change to any of the files, for the sitemap."""
    times = commit_times()
    newest = max(times.get(p.relative_to(BASE_DIR).as_posix()) or p.stat().st_mtime
                 for p in paths if p and p.is_file())
    return datetime.fromtimestamp(newest, timezone.utc).date().isoformat()


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"])
def sitemap() -> Response:
    csv = latest_csv()
    pages = [((0, 0, 0), "/", INDEX_FILE, CHARTS_FILE, EXPLORER_FILE, BTC_FILE, csv, latest_draft())]
    if csv:
        pages.append(((0, 0, 0), "/projects", PROJECTS_FILE, EXPLORER_FILE, csv))
    for f in DRAFTS_DIR.glob("mediana-research_*.html"):
        if m := re.fullmatch(r"mediana-research_(0[1-9]|1[0-2])(\d{4})", f.stem):
            pages.append(((int(m[2]), int(m[1]), 0), f"/{m[2]}/{m[1]}", f))
    for f in HTML_DIR.glob("*.html"):
        if (m := re.fullmatch(r"(\d{2})(\d{4})", f.stem)) and not research_draft(m[2], m[1]).is_file():
            pages.append(((int(m[2]), int(m[1]), 0), f"/article/{m[2]}/{m[1]}", f))
        elif m := re.fullmatch(r"pr(\d{2})(\d{2})(\d{4})", f.stem):
            pages.append(((int(m[3]), int(m[2]), int(m[1])), f"/pr/{m[3]}/{m[2]}/{m[1]}", f))
    urls = []
    for _, path, *files in sorted(pages, key=lambda p: (p[1] != "/", p[1].startswith("/pr/"), p[0])):
        urls.append(f"  <url><loc>{SITE_URL}{path}</loc><lastmod>{last_modified(*files)}</lastmod></url>")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(urls)
        + "\n</urlset>\n"
    )
    return Response(xml, media_type="application/xml")


@app.api_route("/{key}.txt", methods=["GET", "HEAD"])
def indexnow_key(key: str) -> PlainTextResponse:
    """IndexNow ownership proof: /<key>.txt answers with the key itself."""
    if not INDEXNOW_KEY_FILE.is_file() or key != INDEXNOW_KEY_FILE.read_text().strip():
        raise HTTPException(status_code=404)
    return PlainTextResponse(key)


@app.api_route("/favicon.ico", methods=["GET", "HEAD"])
def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "images" / "icon-180.png", media_type="image/png")


# Registered after the pages and before the files: /pr/2023/10/18/ → /pr/2023/10/18
@app.api_route("/{path:path}/", methods=["GET", "HEAD"])
def drop_trailing_slash(request: Request, path: str) -> RedirectResponse:
    """Links with a trailing slash follow to the one address of the page, the one without it."""
    # Exactly one leading slash: "//host" in a Location header would lead to another site.
    target = "/" + quote(path.strip("/"))
    if request.url.query:
        target += f"?{request.url.query}"
    return RedirectResponse(target, status_code=301)


# Registered last: /mediana-research_aug2026.pdf, /mediana-research_082026.csv, /pr_1.pdf ...
@app.api_route("/{filename:path}", methods=["GET", "HEAD"])
def download(filename: str) -> FileResponse:
    path = (STATIC_DIR / filename).resolve()
    if (
        path.suffix.lower() not in DOWNLOAD_SUFFIXES
        or not path.is_relative_to(STATIC_DIR)
        or not path.is_file()
    ):
        raise HTTPException(status_code=404)
    headers = {}
    if path.suffix.lower() == ".pdf" and (canonical := pdf_canonical(path.name)):
        headers["Link"] = f'<{canonical}>; rel="canonical"'
    return FileResponse(path, headers=headers)


if __name__ == "__main__":
    # Local only: the site is reached through nginx (nginx/default.conf), never on :8080 directly.
    uvicorn.run(app, host="127.0.0.1", port=8080, access_log=False)
