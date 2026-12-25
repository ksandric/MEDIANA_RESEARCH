"""Published months, read from the files: a month is on the site as soon as its page is in the repository.

Standard library only: run_site.py builds the homepage list from it, update_readme.py the tables of README.md.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple, Optional

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
HTML_DIR = STATIC_DIR / "html"
DRAFTS_DIR = BASE_DIR / "drafts"

MONTHS_RU = ["январь", "февраль", "март", "апрель", "май", "июнь",
             "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
MONTHS_EN = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


class Research(NamedTuple):
    year: str
    month: str  # 01 ... 12
    path: str
    pdf: Optional[str]  # file names in static/
    csv: Optional[str]

    @property
    def period(self) -> str:
        return f"{MONTHS_RU[int(self.month) - 1]} {self.year}"


def research_pdf(year: str, month: str) -> Optional[str]:
    name = f"mediana-research_{MONTHS_EN[int(month) - 1]}{year}.pdf"
    return name if (STATIC_DIR / name).is_file() else None


def research_draft(year: str, month: str) -> Path:
    return DRAFTS_DIR / f"mediana-research_{month}{year}.html"


def research_path(year: str, month: str) -> Optional[str]:
    """Address of a month's research page.

    From August 2026 on a month is an HTML research in drafts/ and lives at /{year}/{month};
    earlier months are in static/html/ and live at /article/{year}/{month}.
    """
    if research_draft(year, month).is_file():
        return f"/{year}/{month}"
    if (HTML_DIR / f"{month}{year}.html").is_file():
        return f"/article/{year}/{month}"
    return None


def published() -> list[Research]:
    """Every month that has a page, newest first."""
    names = [f.stem for f in HTML_DIR.glob("*.html")]
    names += [f.stem.replace("mediana-research_", "") for f in DRAFTS_DIR.glob("mediana-research_*.html")]
    months = {(m[2], m[1]) for n in names if (m := re.fullmatch(r"(0[1-9]|1[0-2])(\d{4})", n))}
    found = []
    for year, month in sorted(months, reverse=True):
        csv = f"mediana-research_{month}{year}.csv"
        found.append(Research(year, month, research_path(year, month) or "", research_pdf(year, month),
                              csv if (STATIC_DIR / csv).is_file() else None))
    return found
