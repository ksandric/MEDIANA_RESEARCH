from __future__ import annotations

import gzip
import hashlib
import html
import json
import csv
import io
import math
import mimetypes
import re
import subprocess
import time
from bisect import bisect_right
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import formatdate, parsedate_to_datetime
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

from research import (BASE_DIR, DRAFTS_DIR, HTML_DIR, MONTHS_EN, MONTHS_RU, STATIC_DIR,
                      published, research_draft, research_path, research_pdf)

INDEX_FILE = HTML_DIR / "page.html"
EXPLORER_FILE = HTML_DIR / "explorer.html"  # project explorer widget, filled from the newest CSV
CHARTS_FILE = HTML_DIR / "charts.html"  # market charts in tabs on "/", filled from the newest CSV and research
BTC_FILE = STATIC_DIR / "btc-usd.csv"  # month-end bitcoin price, kept by sync_btc.py
PROJECTS_FILE = HTML_DIR / "projects.html"  # standalone page for the widget: /projects
PROJECT_FILE = HTML_DIR / "project.html"  # page of one project: /projects/{slug}
METHODOLOGY_FILE = HTML_DIR / "methodology.html"  # /methodology
SHARE_DIR = STATIC_DIR / "images" / "share"  # pictures for links, drawn by make_share_images.py
ARCHIVE_CSS_FILE = HTML_DIR / "archive.css"  # shared by the months before August 2026 and the press releases

for _type, _suffix in (("image/avif", ".avif"), ("image/webp", ".webp"), ("font/woff2", ".woff2")):
    mimetypes.add_type(_type, _suffix)  # unknown to Python 3.9, which served them as text

SITE_URL = "https://mediana-research.com"
INDEXNOW_KEY_FILE = BASE_DIR / "indexnow.key"  # IndexNow key: public by design, served at /<key>.txt
SITE_NAME = "Mediana Research"
ICON_URL = "/static/images/icon-180.png"
LOGO_URL = f"{SITE_URL}/static/images/icon-512.png"
STARTED = time.time()  # pages also depend on the code, and new code means a restart

MONTHS_OF = ["января", "февраля", "марта", "апреля", "мая", "июня",
             "июля", "августа", "сентября", "октября", "ноября", "декабря"]

DOWNLOAD_SUFFIXES = {".pdf", ".csv"}
TITLE_TAG = re.compile(rb"<title>.*?</title>", re.S | re.I)
DESCRIPTION_TAG = re.compile(rb'<meta\s+name="description"[^>]*>\s*', re.I)
HTML_TAG = re.compile(rb"<html(?![^>]*\blang=)", re.I)
BODY_TAG = re.compile(rb"<body[^>]*>", re.I)
CHARSET_TAG = re.compile(rb"<meta\s[^>]*charset=[^>]*>", re.I)
RESEARCH_PDF = re.compile(rf"mediana-research_({'|'.join(MONTHS_EN)})(\d{{4}})\.pdf")
DATA_CSV = re.compile(r"mediana-research_(0[1-9]|1[0-2])(\d{4})\.csv")
EXPLORER_MARK = "<!--MX:EXPLORER-->"
CSV_MARK = "<!--MX:CSV-->"
SLUGS_MARK = "<!--MX:SLUGS-->"
RETURNS_MARK = "<!--MX:RETURNS-->"
CHARTS_MARK = "<!--MX:CHARTS-->"
CHART_DATA_MARK = "<!--MX:CHARTDATA-->"
RESEARCH_MARK = "<!--MX:RESEARCH-->"
PROJECT_LINKS_MARK = "<!--MX:PROJECTLINKS-->"
DATASET_MARK = "<!--MX:DATASET-->"
SHARE_MARK = "<!--MX:SHARE-->"
FONTS_MARK = "<!--MX:FONTS-->"
# Headings of the research pages, put right while serving: the files keep the month alone in <h1>.
RESEARCH_H1 = re.compile(rb'<h1>([^ <]+ 20\d\d)</h1>\s*<p class="sub">([^<]+)</p>')
SUMMARY_H3 = re.compile(r"<h3>(Главное за месяц)</h3>".encode())
WIDGET_H3 = re.compile(r"<h3>([^<$]+)</h3>")  # section titles of explorer.html; "$" is a script's template
TITLE_LENGTH = 70  # search results cut longer titles
ARCHIVE_CSS_MARK = b"<!--MX:ARCHIVECSS-->"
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

# Raleway from our own server: one variable file for every weight, split by alphabet.
FONTS = """<link rel="preload" href="/static/fonts/raleway-cyrillic.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/static/fonts/raleway-latin.woff2" as="font" type="font/woff2" crossorigin>
<style>
@font-face{font-family:"Raleway";font-weight:400 800;font-display:swap;src:url(/static/fonts/raleway-cyrillic.woff2) format("woff2");
  unicode-range:U+0301,U+0400-045F,U+0490-0491,U+04B0-04B1,U+2116}
@font-face{font-family:"Raleway";font-weight:400 800;font-display:swap;src:url(/static/fonts/raleway-latin.woff2) format("woff2");
  unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
</style>"""

# Links around a research or a press release, added while serving; the class keeps them apart from the page's own styles.
NAV_CSS = """<style>
.mr-nav{font:600 14px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;background:#1c1725;color:#fff}
.mr-nav div{max-width:880px;margin:0 auto;padding:14px 16px;display:flex;flex-wrap:wrap;gap:8px 20px;align-items:center}
.mr-nav a{color:#fff;text-decoration:none;opacity:.85}
.mr-nav a:hover{opacity:1;text-decoration:underline}
.mr-nav a:first-child{margin-right:auto}
.mr-nav.end div{padding-block:22px}
.mr-nav .best{padding-bottom:0}
.mr-nav .best a{margin:0;text-decoration:underline;text-underline-offset:3px}
@media print{.mr-nav{display:none}}
</style>"""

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


class TextGZipMiddleware(GZipMiddleware):
    """Leaves alone the files that are compressed already: packing them again only costs time."""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["path"].endswith((".avif", ".webp", ".png", ".woff2", ".ico")):
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


class CachedFiles(StaticFiles):
    """Static files a browser may keep for max_age seconds."""

    def __init__(self, *, directory: Path, max_age: int) -> None:
        super().__init__(directory=directory)
        self.cache_control = f"public, max-age={max_age}"

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = self.cache_control
        return response


DAY = 24 * 3600
app.add_middleware(TextGZipMiddleware, minimum_size=1024)
app.mount("/static/images", CachedFiles(directory=STATIC_DIR / "images", max_age=30 * DAY), name="images")
app.mount("/static/fonts", CachedFiles(directory=STATIC_DIR / "fonts", max_age=365 * DAY), name="fonts")


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
    if exc.status_code == 404:
        return HTMLResponse(NOT_FOUND_PAGE, status_code=404)
    return await http_exception_handler(request, exc)


# ---------------------------------------------------------------- SEO

def share_image(name: str = "default") -> str:
    """Address of the picture a link to the page shows; pages without their own share one."""
    if not (SHARE_DIR / f"{name}.png").is_file():
        name = "default"
    return f"{SITE_URL}/static/images/share/{name}.png"


def share_tags(image: str) -> str:
    return (f'<meta property="og:image" content="{image}">\n'
            '<meta property="og:image:width" content="1200">\n<meta property="og:image:height" content="630">\n'
            '<meta name="twitter:card" content="summary_large_image">')


def breadcrumb_list(*pages: tuple[str, str]) -> dict:
    """schema.org path to a page; pages are (name, path) after the homepage."""
    return {
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [{"@type": "ListItem", "position": i, "name": name, "item": SITE_URL + path}
                            for i, (name, path) in enumerate(((SITE_NAME, "/"), *pages), 1)],
    }


def fit_title(*options: str) -> str:
    """The first title search results show whole, or the last one."""
    return next((t for t in options if len(t) <= TITLE_LENGTH), options[-1])


def dataset(csv_file: Path, *, name: str, description: str, url: str) -> dict:
    """schema.org Dataset of a month's CSV, for Google Dataset Search."""
    with csv_file.open(encoding="utf-8-sig", newline="") as f:
        months = [m for h in next(csv.reader(f), []) if (m := MONTH_COLUMN.fullmatch(h.strip()))]
    data = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": name,
        "description": description,
        "url": url,
        "inLanguage": "ru",
        "isAccessibleForFree": True,
        "license": f"{SITE_URL}/methodology#usage",
        "keywords": ["алготрейдинг", "криптовалюты", "доходность", "просадка", "выживаемость проектов"],
        "variableMeasured": ["Доходность по месяцам, %", "Общая доходность, %", "Максимальная просадка, %",
                             "Срок жизни, мес.", "Коэффициент Шарпа"],
        "creator": {"@type": "Organization", "name": SITE_NAME, "url": SITE_URL + "/"},
        "distribution": [{"@type": "DataDownload", "encodingFormat": "text/csv",
                          "contentUrl": f"{SITE_URL}/{csv_file.name}"}],
    }
    if months:
        data["temporalCoverage"] = f"20{months[0][2]}-{months[0][1]}/20{months[-1][2]}-{months[-1][1]}"
    return data


def ld_script(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{payload}</script>'


def seo_head(*, title: str, headline: str, description: str, path: str,
             published: Optional[str] = None, pdf: Optional[str] = None, data: Optional[dict] = None,
             image: Optional[str] = None) -> bytes:
    """<head> block for a research / press-release page.

    The tags are added while serving: a new month needs no manual SEO work.
    """
    url = SITE_URL + path
    image = image or share_image()
    article = {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": headline,
        "description": description,
        "inLanguage": "ru",
        "mainEntityOfPage": url,
        "image": [image],
        "author": {"@type": "Organization", "name": SITE_NAME, "url": SITE_URL + "/"},
        "publisher": {
            "@type": "Organization",
            "name": SITE_NAME,
            "logo": {"@type": "ImageObject", "url": LOGO_URL},
        },
    }
    if published:
        article["datePublished"] = published
    breadcrumbs = breadcrumb_list((headline, path))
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
        share_tags(image),
        f'<link rel="icon" href="{ICON_URL}" type="image/png" sizes="180x180"/>',
        f'<link rel="apple-touch-icon" href="{ICON_URL}"/>',
    ]
    if published:
        lines.append(f'<meta property="article:published_time" content="{published}"/>')
    if pdf:
        lines.append(f'<link rel="alternate" type="application/pdf" href="{SITE_URL}/{pdf}"/>')
    lines += [ld_script(d) for d in (article, breadcrumbs, data) if d]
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


@lru_cache(maxsize=200)
def _research_figures(page: Path, csv_file: Path, index_page: Optional[Path], signature: tuple) -> list[tuple[str, str]]:
    text = re.sub(r"<[^>]+>", "", page.read_text(encoding="utf-8")).replace("\u2212", "-").replace("\u2013", "-")

    def told(number: str) -> bool:
        return re.search(rf"(?<![\d,]){re.escape(number)}(?![\d,]*\d)", text) is not None

    data = csv_file.read_text(encoding="utf-8-sig")
    projects = project_list(data)
    m = DATA_CSV.fullmatch(csv_file.name)
    month = f"{m[1]}.{m[2][2:]}"
    working = [p.returns[-1] for p in projects if p.last == month]
    found = []
    if working:
        average = f"{sum(working) / len(working):.1f}".replace(".", ",")
        if told(average.lstrip("-")) and (average[0] != "-" or average in text):
            sign = "" if average[0] == "-" or average == "0,0" else "+"
            found.append(("среднерыночная доходность", f"{sign}{average}%".replace("-", "\u2212")))
        if told(str(len(working))) and told(str(len(projects))):
            found.append(("работающих проектов", f"{len(working)} из {len(projects)}"))
    if index_page and (series := INDEX_SERIES.search(index_page.read_text(encoding="utf-8"))):
        value = dict(json.loads(series[1])).get(month)
        if value is not None and told(balance := f"{value:.2f}".replace(".", ",")):
            found.append(("индекс MEDIANA", f"{balance}$"))
    return found


def research_figures(year: str, month: str) -> list[tuple[str, str]]:
    """Main figures of a month, (name, value), for its description and share picture, counted from the month's CSV.

    Only those the page itself names: the table may change after the research is out.
    """
    page, csv_file = research_draft(year, month), STATIC_DIR / f"mediana-research_{month}{year}.csv"
    if not page.is_file():
        page = HTML_DIR / f"{month}{year}.html"
    if not page.is_file() or not csv_file.is_file():
        return []
    draft = latest_draft()
    return _research_figures(page, csv_file, draft, _signature(page, csv_file, draft))


def research_head(year: str, month: str) -> bytes:
    period = f"{MONTHS_RU[int(month) - 1]} {year}"
    pdf = research_pdf(year, month)
    csv_file = STATIC_DIR / f"mediana-research_{month}{year}.csv"
    path = research_path(year, month) or f"/article/{year}/{month}"
    known = research_figures(year, month)
    figures = ", ".join(f"{name} {value}" if "доходность" in name else f"{name} — {value}" for name, value in known)
    if not known:
        figures = "доходность, убыточность и выживаемость проектов, индекс MEDIANA"
    elif "доходность" not in known[0][0]:
        figures += ", анализ доходности и выживаемости"
    return seo_head(
        title=f"Рынок алготрейдинга криптовалют, {period} | {SITE_NAME}",
        headline=f"Рынок алгоритмического трейдинга криптовалют: исследование за {period}",
        description=(
            f"Рынок алготрейдинга криптовалют за {period}: {figures}. "
            + ("Отчёт в PDF, данные в CSV." if pdf else "Данные в CSV.")
        ),
        path=path,
        published=research_date(year, month),
        image=share_image(month + year),
        pdf=pdf,
        data=dataset(
            csv_file,
            name=f"Доходность алготрейдинговых проектов криптовалют: данные за {period}",
            description=(f"Доходность алготрейдинговых проектов из выборки {SITE_NAME} по месяцам с мая 2021 года, "
                         f"данные за {period}: просадка, срок жизни и коэффициенты каждого проекта."),
            url=SITE_URL + path,
        ) if csv_file.is_file() else None,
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

def page_nav(section: str, title: str, older: Optional[tuple[str, str]], newer: Optional[tuple[str, str]],
             files: list[tuple[str, str]], more: str = "") -> tuple[bytes, bytes]:
    """Bars above and below a page: the way to the homepage, the neighbouring pages and the files; links are (address, text)."""
    def link(address: str, text: str) -> str:
        return f'<a href="{address}">{html.escape(text)}</a>'

    top = [link("/", "MEDIANA RESEARCH"), link(section, title), link("/projects", "Все проекты"),
           link("/methodology", "Методология")]
    end = [link(older[0], "← " + older[1]) if older else link(section, title)]
    end += [link(*f) for f in files]
    if newer:
        end.append(link(newer[0], newer[1] + " →"))
    return (
        f'{NAV_CSS}<nav class="mr-nav" aria-label="Разделы сайта"><div>{"".join(top)}</div></nav>'.encode(),
        f'<nav class="mr-nav end" aria-label="Соседние страницы">{more}<div>{"".join(end)}</div></nav>'.encode(),
    )


def neighbours(pages: list, current: int) -> tuple:
    """(older, newer) of a list that starts with the newest."""
    return (pages[current + 1] if current + 1 < len(pages) else None, pages[current - 1] if current else None)


def research_nav(year: str, month: str) -> tuple[bytes, bytes]:
    months = published()
    i = next((i for i, r in enumerate(months) if (r.year, r.month) == (year, month)), None)
    if i is None:
        raise HTTPException(status_code=404)
    older, newer = neighbours([(r.path, r.period.capitalize()) for r in months], i)
    files = [(f"/{name}", kind) for name, kind in ((months[i].pdf, "PDF"), (months[i].csv, "CSV")) if name]
    return page_nav("/#research", "Все исследования", older, newer, files, best_projects(year, month))


def best_projects(year: str, month: str) -> str:
    """Links to the projects with the best returns of a month, by the month's own CSV."""
    csv_file, newest = STATIC_DIR / f"mediana-research_{month}{year}.csv", latest_csv()
    if not newest or not csv_file.is_file():
        return ""
    then, now = (_projects_of(f, _signature(f)) for f in (csv_file, newest))
    working = sorted((p for p in then if p.last == f"{month}.{year[2:]}"), key=lambda p: -p.returns[-1])
    links = []
    for p in working:
        # The address of today; a namesake is told apart by its first month
        same = [q for q in now if q.name == p.name and q.first == p.first]
        if len(same) == 1 and len(links) < 5:
            links.append(f'<a href="/projects/{same[0].slug}">{html.escape(short_name(p))}</a> <span>{_percent(p.returns[-1])}</span>')
    return f'<div class="best"><span>Лучшие за месяц:</span>{"".join(f"<span>{x}</span>" for x in links)}</div>' if links else ""


@lru_cache(maxsize=4)
def _link_names(csv_file: Path, signature: tuple) -> tuple[re.Pattern, dict[str, str]]:
    projects = _projects_of(csv_file, signature)
    owners: dict[str, set[str]] = {}
    for p in projects:
        for name in (p.name, short_name(p)):
            owners.setdefault(name, set()).add(p.slug)
    # A name shared by several projects stays in the pattern without an address: it must not turn into a link
    # to a project whose name is a part of it. Names of up to five letters may be ordinary words.
    names = {name: slugs.copy().pop() if len(slugs) == 1 else "" for name, slugs in owners.items() if len(name) > 5}
    longest_first = "|".join(re.escape(html.escape(n)) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{longest_first})(?!\w)"), names


def link_projects(page: str) -> str:
    """The first mention of every project in the text of a research becomes a link to its page."""
    newest = latest_csv()
    start = page.find("<main")
    if not newest or start < 0:
        return page
    pattern, names = _link_names(newest, _signature(newest))
    if not names:
        return page
    linked: set[str] = set()

    def link(m: re.Match) -> str:
        slug = names[html.unescape(m[0])]
        if not slug or slug in linked:
            return m[0]
        linked.add(slug)
        return f'<a href="/projects/{slug}">{m[0]}</a>'

    closed = {"a", "script", "style", "svg", "h1", "h2", "h3", "button", "summary"}
    inside: list[str] = []  # open tags whose text stays as it is
    parts = re.split(r"(<!--.*?-->|<script\b.*?</script>|<style\b.*?</style>|<[^>]+>)", page[start:], flags=re.S)
    for i, part in enumerate(parts):
        if i % 2:
            if (tag := re.match(r"<(/?)([a-z0-9]+)", part)) and tag[2] in closed and not part.startswith(("<script", "<style")):
                if not tag[1]:
                    inside.append(tag[2])
                elif tag[2] in inside:
                    inside.remove(tag[2])
        elif not inside:
            parts[i] = pattern.sub(link, part)
    return page[:start] + "".join(parts)


def not_modified(request: Request, etag: str, modified: str) -> bool:
    """Whether the copy the browser or the search robot has is still good."""
    if tags := request.headers.get("if-none-match"):
        return etag in tags
    try:
        return parsedate_to_datetime(request.headers["if-modified-since"]) >= parsedate_to_datetime(modified)
    except (KeyError, TypeError, ValueError, IndexError):
        return False


def press_nav(key: tuple[str, str, str]) -> tuple[bytes, bytes]:
    releases = press_releases()
    dates = sorted(releases, reverse=True)
    if key not in releases:
        return page_nav("/#press", "Все пресс-релизы", None, None, [])
    pages = [(f"/pr/{y}/{m}/{d}", f"Пресс-релиз от {d}.{m}.{y}") for y, m, d in dates]
    pdf = releases[key][1]
    return page_nav("/#press", "Все пресс-релизы", *neighbours(pages, dates.index(key)), [(f"/{pdf}", "PDF")] if pdf else [])


def html_page(request: Request, path: Path, head: bytes, nav: tuple[bytes, bytes],
              projects: bool = False) -> Response:
    if not path.is_file():
        raise HTTPException(status_code=404)
    stat = path.stat()
    css = ARCHIVE_CSS_FILE.read_bytes()
    # "nav3" names the page layout: change it when the code below starts building pages differently.
    newest = latest_csv() if projects else None
    key = f"nav3-{stat.st_mtime_ns}-{stat.st_size}-{_signature(newest)}-".encode() + b"".join((head, METRIKA, css, *nav))
    etag = '"' + hashlib.md5(key).hexdigest() + '"'
    headers = {
        "ETag": etag,
        "Last-Modified": formatdate(max(stat.st_mtime, STARTED), usegmt=True),
        "Cache-Control": "public, max-age=300",
    }
    if not_modified(request, etag, headers["Last-Modified"]):
        return Response(status_code=304, headers=headers)

    data = path.read_bytes().replace(ARCHIVE_CSS_MARK, css)
    if projects:
        data = link_projects(data.decode("utf-8")).encode()
    if b"mc.yandex.ru/metrika" not in data:  # May 2023 has the counter in its file
        head += b"\n" + METRIKA
    if b'name="description"' in head:
        data = DESCRIPTION_TAG.sub(b"", data)  # the head brings its own
    data = TITLE_TAG.sub(b"", data, count=1)
    # The topic joins the month in <h1>, looking as before
    data = RESEARCH_H1.sub(
        rb'<h1>\1 <span class="sub" style="display:block;margin-top:8px;font-weight:400;line-height:1.6">\2</span></h1>',
        data, count=1)
    data = SUMMARY_H3.sub(rb'<h2 style="font-size:18px;line-height:inherit;margin:0 0 8px;color:inherit">\1</h2>', data)
    # The tags go to the top of <head>, right after the charset: Bing misses a title that comes after a lot of CSS and JS.
    data, placed = CHARSET_TAG.subn(lambda m: m[0] + b"\n" + head, data, count=1)
    if not placed:
        data = data.replace(b"<head>", b"<head>\n" + head, 1)
    data = HTML_TAG.sub(b'<html lang="ru"', data, count=1)
    data = BODY_TAG.sub(lambda m: m[0] + b"\n" + nav[0], data, count=1)
    before, end, after = data.rpartition(b"</body>")
    data = before + nav[1] + b"\n" + end + after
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


def research_list() -> str:
    """The "Исследования" section of the homepage: every published month, by year."""
    years: dict[str, list[str]] = {}
    for r in published():
        files = " ".join(f'<a href="/{name}">{kind}</a>' for name, kind in ((r.pdf, "PDF"), (r.csv, "CSV")) if name)
        years.setdefault(r.year, []).append(
            f'<li><a href="{r.path}"><small>Исследование</small> {r.period}</a> <span>{files}</span></li>')
    return "\n".join(
        f'<section class="year">\n<h3>{year}</h3>\n<ul class="months">\n' + "\n".join(items) + "\n</ul>\n</section>"
        for year, items in years.items())


def short_name(project: Project) -> str:
    """Name without its "(ex. ...)" part."""
    return OLD_NAME.sub("", project.name).strip(" ,") or project.name


def project_labels(projects: list[Project], short: bool = False) -> dict[str, str]:
    """Names for titles and lists by address, all different; short ones go without "(ex. ...)".

    Namesakes also get their first month, or all their months when the first one is the same.
    """
    names = {p.slug: short_name(p) if short else p.name for p in projects}
    same = Counter(name.lower() for name in names.values())
    started = Counter((names[p.slug].lower(), p.first) for p in projects)
    labels: dict[str, str] = {}
    taken: Counter = Counter()
    for p in projects:
        label = names[p.slug]
        if same[label.lower()] > 1:
            if started[label.lower(), p.first] > 1 and not p.active:
                months = _month(p.first, MONTHS_RU)
                label += f" ({months})" if p.first == p.last else f" ({months} — {_month(p.last, MONTHS_RU)})"
            else:
                label += f" (с {_month(p.first, MONTHS_OF)})"
        taken[label.lower()] += 1
        if taken[label.lower()] > 1:
            label += f" № {taken[label.lower()]}"
        labels[p.slug] = label
    return labels


def project_links(projects: list[Project]) -> str:
    """Plain links to every project's page, for those who come without JavaScript: search engines first of all."""
    labels = project_labels(projects)
    return "".join(f'<li><a href="/projects/{p.slug}">{html.escape(labels[p.slug])}</a></li>'
                   for p in sorted(projects, key=lambda p: p.name.lower()))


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
def _render(template: Path, csv: Optional[Path], draft: Optional[Path], months: str, signature: tuple) -> CachedPage:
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
        projects = project_list(data)
        page = page.replace(PROJECT_LINKS_MARK, project_links(projects))
        # The homepage loads the CSV when the reader gets near the table; the hash keeps the file and the page in step.
        later = template == INDEX_FILE
        source = f"/{csv.name}?v={hashlib.md5(csv.read_bytes()).hexdigest()[:10]}" if later else ""
        widget = (
            EXPLORER_FILE.read_text(encoding="utf-8")
            .replace("{{CSV_NAME}}", csv.name)
            .replace("{{PERIOD}}", period)
            .replace(SLUGS_MARK, json.dumps({p.row: p.slug for p in projects}, separators=(",", ":")))
            .replace("{{CSV_SRC}}", source)
            .replace(CSV_MARK, "" if later else data)
        )
        if template == PROJECTS_FILE:  # there the widget comes right after <h1>
            widget = WIDGET_H3.sub(r"<h2>\1</h2>", widget)
            page = page.replace(DATASET_MARK, ld_script(breadcrumb_list(("Проекты", "/projects"))) + "\n" + ld_script(dataset(
                csv,
                name="Доходность алготрейдинговых проектов криптовалют по месяцам",
                description=(f"Доходность всех алготрейдинговых проектов из выборки {SITE_NAME} по месяцам с мая 2021 года: "
                             f"просадка, срок жизни и коэффициенты каждого проекта. Последние данные — за {period}."),
                url=SITE_URL + "/projects",
            )))
    else:
        period = "последний месяц"
        charts = ""
        widget = f'<p><a class="more" href="{SHEET_URL}">Открыть сводную таблицу в Google Таблицах →</a></p>'
    body = (
        page.replace("{{PERIOD}}", period)
        .replace(FONTS_MARK, FONTS)
        .replace(RESEARCH_MARK, months)
        .replace(PROJECT_LINKS_MARK, "")
        .replace(DATASET_MARK, "")
        .replace(SHARE_MARK, share_tags(share_image()))
        .replace(CHARTS_MARK, charts)
        .replace(EXPLORER_MARK, widget)
        .encode()
    )
    return packed(body, signature)


def packed(body: bytes, signature: tuple) -> CachedPage:
    newest = max(STARTED, max(mtime for _, mtime, _ in signature) / 1e9)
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
    months = research_list() if template == INDEX_FILE else ""
    return _render(template, csv, draft, months, _signature(template, EXPLORER_FILE, CHARTS_FILE, BTC_FILE if BTC_FILE.is_file() else None, csv, draft))


def cached_html(request: Request, page: CachedPage) -> Response:
    headers = {
        "ETag": page.etag,
        "Last-Modified": page.modified,
        "Cache-Control": "public, max-age=300",
        "Vary": "Accept-Encoding",
    }
    if not_modified(request, page.etag, page.modified):
        return Response(status_code=304, headers=headers)
    body = page.body
    if "gzip" in request.headers.get("accept-encoding", ""):
        body = page.gzipped
        headers["Content-Encoding"] = "gzip"  # GZipMiddleware leaves encoded responses alone
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


# ---------------------------------------------------------------- pages (continued)

@app.api_route("/", methods=["GET", "HEAD"])
def page_index(request: Request) -> Response:
    return cached_html(request, rendered_page(INDEX_FILE))


@app.api_route("/projects", methods=["GET", "HEAD"])
def page_projects(request: Request) -> Response:
    return cached_html(request, rendered_page(PROJECTS_FILE))


@lru_cache(maxsize=1)
def _methodology(signature: tuple) -> CachedPage:
    fill = {
        FONTS_MARK: FONTS,
        SHARE_MARK: share_tags(share_image()),
        "<!--MX:METRIKA-->": METRIKA.decode(),
        "<!--MX:CRUMBS-->": ld_script(breadcrumb_list(("Методология", "/methodology"))),
    }
    page = re.sub(r"<!--MX:[A-Z]+-->", lambda m: fill[m[0]], METHODOLOGY_FILE.read_text(encoding="utf-8"))
    return packed(page.encode(), signature)


@app.api_route("/methodology", methods=["GET", "HEAD"])
def page_methodology(request: Request) -> Response:
    return cached_html(request, _methodology(_signature(METHODOLOGY_FILE)))


@lru_cache(maxsize=60)
def _projects_of(csv: Path, signature: tuple) -> list[Project]:
    return project_list(csv.read_text(encoding="utf-8-sig"))


def _month(m: str, names: list[str]) -> str:
    """05.22 -> "май 2022" or "мая 2022"."""
    return f"{names[int(m[:2]) - 1]} 20{m[3:]}"


def _percent(value: Optional[float], digits: int = 1) -> str:
    if value is None:
        return "—"
    sign = "+" if round(value, digits) > 0 else ""
    return sign + f"{value:,.{digits}f}".replace(",", "\u00a0").replace(".", ",").replace("-", "\u2212") + "%"


def growth_chart(months: list[str], own: list[float], market: list[float]) -> str:
    """SVG: 100 put into the project and into the average project, on a logarithmic scale."""
    width, height, left, right, top, bottom = 860, 280, 58, 96, 12, 28

    def lg(v: float) -> float:
        return math.log(max(v, 1))

    low, high = min(map(lg, own + market)), max(map(lg, own + market))
    span = (high - low) or 1

    def x(i: float) -> float:
        return left + i / len(months) * (width - left - right)

    def y(v: float) -> float:
        return top + (1 - (lg(v) - low) / span) * (height - top - bottom)

    def number(v: float) -> str:
        return f"{v:,.0f}".replace(",", "\u00a0")

    parts = []
    for v in (n * 10 ** e for e in range(7) for n in (1, 2, 5)):
        if low - .01 <= lg(v) <= high + .01:
            parts.append(f'<line x1="{left}" x2="{width - right}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                         f'<text x="{left - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{number(v)}</text>')
    step = -(-len(months) // 6)
    for i in range(0, len(months), step):
        parts.append(f'<text x="{x(i + .5):.1f}" y="{height - 6}" text-anchor="middle">{months[i]}</text>')
    for values, style in ((market, 'stroke="var(--faint)" stroke-width="2" stroke-dasharray="4 3"'),
                          (own, 'stroke="var(--accent)" stroke-width="2.4" stroke-linejoin="round"')):
        points = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(values))
        parts.append(f'<polyline points="{points}" fill="none" {style}/>')
    own_y, market_y = y(own[-1]), y(market[-1])
    if abs(own_y - market_y) < 16:  # keep the two labels apart
        shift = 8 if own_y > market_y else -8
        own_y, market_y = own_y + shift, market_y - shift
    end = x(len(months))
    parts.append(f'<circle cx="{end:.1f}" cy="{y(own[-1]):.1f}" r="4" fill="var(--accent)"/>'
                 f'<text x="{end + 9:.1f}" y="{own_y + 4:.1f}" style="fill:var(--ink);font-weight:800">{number(own[-1])}</text>'
                 f'<text x="{end + 9:.1f}" y="{market_y + 4:.1f}">рынок {number(market[-1])}</text>')
    return f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Рост 100 вложенных единиц по месяцам">{"".join(parts)}</svg>'


def project_table(returns: dict[str, float]) -> str:
    """Returns by year and month; returns is {"05.22": 3.1, ...}."""
    head = "".join(f"<th>{m[:3].capitalize()}</th>" for m in MONTHS_RU)
    body = []
    for year in sorted({m[3:] for m in returns}, reverse=True):
        cells, total = [], 1.0
        for month in range(1, 13):
            value = returns.get(f"{month:02d}.{year}")
            cells.append(_cell(value))
            if value is not None:
                total *= max(0.0, 1 + value / 100)
        body.append(f'<tr><th scope="row">20{year}</th>{"".join(cells)}{_cell((total - 1) * 100, "За год")}</tr>')
    return f'<table><thead><tr><th scope="col">Год</th>{head}<th scope="col">Итог</th></tr></thead><tbody>{"".join(body)}</tbody></table>'


@lru_cache(maxsize=300)
def _project_page(slug: str, csv_file: Path, signature: tuple) -> CachedPage:
    """Page of one project. The figures come from the CSV's own columns, as in explorer.html, or are counted from the months."""
    rows = list(csv.reader(io.StringIO(csv_file.read_text(encoding="utf-8-sig"))))
    projects = _projects_of(csv_file, _signature(csv_file))
    project = next(p for p in projects if p.slug == slug)
    row, titles = rows[project.row], [h.lower() for h in rows[0]]
    columns = {h.strip(): j for j, h in enumerate(rows[0]) if MONTH_COLUMN.fullmatch(h.strip())}

    def figure(title: str) -> Optional[float]:
        j = next((j for j, h in enumerate(titles) if title in h), len(row))
        return _number(row[j]) if j < len(row) else None

    average = next((r for r in rows if len(r) > 1 and r[1].strip().lower().startswith("среднее")), [])
    names = list(columns)
    names = names[names.index(project.first):names.index(project.last) + 1]
    returns, own, market, drop = {}, [100.0], [100.0], 0.0
    for m in names:
        j = columns[m]
        value = _number(row[j]) if j < len(row) else None
        if value is not None:
            returns[m] = value
        own.append(own[-1] * max(0.0, 1 + (value or 0) / 100))
        market.append(market[-1] * (1 + ((_number(average[j]) if j < len(average) else None) or 0) / 100))
        drop = min(drop, own[-1] / max(own) * 100 - 100)

    def known(value: Optional[float], fallback: Optional[float]) -> Optional[float]:
        return fallback if value is None else value

    life = figure("срок жизни") or len(names)
    total = known(figure("общая доходность"), own[-1] - 100)
    drop = known(figure("max просадка"), drop)
    best, worst = known(figure("лучший"), max(returns.values())), known(figure("худший"), min(returns.values()))
    sharpe = figure("шарп")
    period = _month(list(columns)[-1], MONTHS_RU)
    e = html.escape

    growth = _percent(total, 0)
    status = "работает" if project.active else f"закрыт, последний месяц — {_month(project.last, MONTHS_RU)}"
    lead = f"В выборке Mediana Research с {_month(project.first, MONTHS_OF)}. " + (
        f"По данным за {period} проект работает. " if project.active
        else f"Проект закрыт: последний месяц с данными — {_month(project.last, MONTHS_RU)}. ")
    lead += (f"Общая доходность — {growth}, максимальная просадка — {_percent(drop)}. "
             f"100 единиц, вложенных в средний проект выборки на тот же срок, стали бы {market[-1]:.0f}.")
    stats = [
        (f"{life:.0f} мес.", "Срок жизни"), (growth, "Общая доходность"),
        (_percent(figure("среднемесячная"), 2), "В среднем за месяц"), (_percent(drop), "Max просадка"),
        (_percent(best), "Лучший месяц"), (_percent(worst), "Худший месяц"),
        ("—" if sharpe is None else f"{sharpe:.2f}".replace(".", ",").replace("-", "\u2212"), "Коэф. Шарпа"),
        ("Работает" if project.active else "Закрыт", "Статус"),
    ]
    links = [("/projects", "Все проекты и карта рынка", ""), (f"/{csv_file.name}", f"CSV за {period}", "")]
    site = row[1].strip() if len(row) > 1 else ""
    if re.match(r"https?://", site):
        links.insert(0, (site, "Мониторинг проекта ↗", ' rel="nofollow noopener" target="_blank"'))
    by_name = sorted(projects, key=lambda p: p.name.lower())
    place = by_name.index(project)
    peers = [p for p in projects if p.first == project.first and p.slug != slug]
    labels = project_labels(projects)
    links += [(f"/projects/{p.slug}", labels[p.slug], "") for p in sorted(peers, key=lambda p: not p.active)[:8]]
    # The next two by name, in a circle: so every project is linked from somewhere besides the full list
    near = [by_name[(place + i) % len(by_name)] for i in (1, 2)]
    links += [(a, labels[p.slug], "") for p in near if p.slug != slug and (a := f"/projects/{p.slug}") not in {x[0] for x in links}]

    url = f"{SITE_URL}/projects/{slug}"
    crumbs = breadcrumb_list(("Проекты", "/projects"), (project.name, f"/projects/{slug}"))
    title = f"{project_labels(projects, short=True)[slug]}: доходность"
    fill = {
        "{{PAGETITLE}}": e(fit_title(f"{title} и просадка | {SITE_NAME}", f"{title} и просадка", title)),
        "{{TITLE}}": e(f"{title} и просадка"),
        "{{DESCRIPTION}}": e(f"Доходность за всё время {growth}, месяцев в выборке: {life:.0f}, первый — "
                             f"{_month(project.first, MONTHS_RU)}. Статус: {status}. Доходность по месяцам и сравнение с рынком."),
        "{{URL}}": url,
        "{{NAME}}": e(labels[slug]),
        "{{LEAD}}": e(lead),
        "{{PERIOD}}": period,
        FONTS_MARK: FONTS,
        SHARE_MARK: share_tags(share_image()),
        "<!--MX:METRIKA-->": METRIKA.decode(),
        "<!--MX:BREADCRUMBS-->": json.dumps(crumbs, ensure_ascii=False).replace("</", "<\\/"),
        "<!--MX:STATS-->": "".join(f"<div><b>{value}</b><span>{name}</span></div>" for value, name in stats),
        "<!--MX:CHART-->": growth_chart(names, own, market),
        "<!--MX:TABLE-->": project_table(returns),
        "<!--MX:LINKS-->": "".join(f'<li><a href="{e(a)}"{extra}>{e(text)}</a></li>' for a, text, extra in links),
    }
    # In one pass, so nothing inside a project's name is taken for a mark
    page = re.sub(r"\{\{[A-Z]+\}\}|<!--MX:[A-Z]+-->", lambda m: fill[m[0]], PROJECT_FILE.read_text(encoding="utf-8"))
    return packed(page.encode(), signature)


@app.api_route("/projects/{slug}", methods=["GET", "HEAD"])
def page_project(request: Request, slug: str) -> Response:
    """One project: its figures, growth chart and returns by month."""
    csv_file = latest_csv()
    project = find_project(_projects_of(csv_file, _signature(csv_file)), slug.lower()) if csv_file else None
    if not project:
        raise HTTPException(status_code=404)
    if project.slug != slug:
        # For good, but remembered for a day only: the name may go to another project later
        return RedirectResponse(f"/projects/{project.slug}", status_code=301, headers={"Cache-Control": f"max-age={DAY}"})
    return cached_html(request, _project_page(slug, csv_file, _signature(PROJECT_FILE, csv_file)))


@app.api_route("/article/{year}/{month}", methods=["GET", "HEAD"])
def page_article(request: Request, year: str, month: str) -> Response:
    if not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"0[1-9]|1[0-2]", month):
        raise HTTPException(status_code=404)
    if research_draft(year, month).is_file():
        # The month moved to /{year}/{month}: old links and search results follow it.
        return RedirectResponse(f"/{year}/{month}", status_code=301)
    return html_page(request, HTML_DIR / f"{month}{year}.html", research_head(year, month),
                     research_nav(year, month), projects=True)


@app.api_route("/pr/{year}/{month}/{day}", methods=["GET", "HEAD"])
def page_press_release(request: Request, year: str, month: str, day: str) -> Response:
    if not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"\d{2}", month) or not re.fullmatch(r"\d{2}", day):
        raise HTTPException(status_code=404)
    date = f"{day}.{month}.{year}"
    headline, pdf = press_releases().get((year, month, day), (f"Пресс-релиз от {date}", None))
    head = seo_head(
        title=fit_title(f"{headline} | {SITE_NAME}", headline),
        headline=headline,
        description=f"Пресс-релиз {SITE_NAME} от {date}: {headline}. Аналитика рынка алготрейдинга криптовалют.",
        path=f"/pr/{year}/{month}/{day}",
        published=f"{year}-{month}-{day}",
        pdf=pdf,
    )
    return html_page(request, HTML_DIR / f"pr{day}{month}{year}.html", head, press_nav((year, month, day)))


@app.api_route("/{year}/{month}", methods=["GET", "HEAD"])
def page_research(request: Request, year: str, month: str) -> Response:
    """Month's research: standalone HTML built from the month's CSV (drafts/mediana-research_MMYYYY.html).

    The main address of every month from August 2026 on; /article/{year}/{month} redirects here.
    """
    if not re.fullmatch(r"\d{4}", year) or not re.fullmatch(r"0[1-9]|1[0-2]", month):
        raise HTTPException(status_code=404)
    return html_page(request, research_draft(year, month), research_head(year, month), research_nav(year, month),
                     projects=True)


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


@lru_cache(maxsize=1)
def first_commits() -> dict[str, str]:
    """Day every page was first committed, 2026-12-21. Files of the very first commit are left out:
    they are older than the repository, and git does not know their dates."""
    try:
        log = subprocess.run(
            ["git", "log", "--reverse", "--format=@%ct %P", "--name-only", "--no-renames", "--", "static/html", "drafts"],
            cwd=BASE_DIR, capture_output=True, text=True, encoding="utf-8", timeout=20, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    days: dict[str, str] = {}
    day = ""
    first = ""
    for line in log.splitlines():
        if line.startswith("@"):
            day = datetime.fromtimestamp(int(line[1:].split()[0]), timezone.utc).date().isoformat()
            first = first or day
        elif line:
            days.setdefault(line, day)
    return {name: day for name, day in days.items() if day > first}


def research_date(year: str, month: str) -> Optional[str]:
    """Day a month's research came out, None where it is not known (everything before April 2026)."""
    names = f"static/html/{month}{year}.html", f"drafts/mediana-research_{month}{year}.html"
    return min((day for name in names if (day := first_commits().get(name))), default=None)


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
        pages.append(((0, 0, 0), "/methodology", METHODOLOGY_FILE))
        # A closed project's page stays as it is, so it goes without a date
        pages += [((9999, 0, 0), f"/projects/{p.slug}", *([csv] if p.active else []))
                  for p in _projects_of(csv, _signature(csv))]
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
        date = f"<lastmod>{last_modified(*files)}</lastmod>" if files else ""
        urls.append(f"  <url><loc>{SITE_URL}{path}</loc>{date}</url>")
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
    # The newest CSV changes with the table, the files of past months do not
    headers = {"Cache-Control": f"public, max-age={300 if path == latest_csv() else DAY}"}
    if path.suffix.lower() == ".pdf" and (canonical := pdf_canonical(path.name)):
        headers["Link"] = f'<{canonical}>; rel="canonical"'
    return FileResponse(path, headers=headers)


if __name__ == "__main__":
    # Local only: the site is reached through nginx (nginx/default.conf), never on :8080 directly.
    uvicorn.run(app, host="127.0.0.1", port=8080, access_log=False)
