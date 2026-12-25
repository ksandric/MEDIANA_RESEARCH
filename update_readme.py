"""Rebuild the tables of published months in README.md, between the RESEARCH marks.

Run by .github/workflows/sync-sheet.yml; can also be run by hand: python update_readme.py
"""
from __future__ import annotations

import sys
from itertools import groupby
from pathlib import Path

from research import published

README = Path(__file__).resolve().parent / "README.md"
SITE_URL = "https://mediana-research.com"
START, END = "<!-- RESEARCH:START -->", "<!-- RESEARCH:END -->"


def tables() -> str:
    parts = []
    months = published()
    for year, group in groupby(months, key=lambda r: r.year):
        rows = ["| Месяц | Аналитическая статья | Отчёт (PDF) | Данные (CSV) |", "| :--- | :---: | :---: | :---: |"]
        for r in group:
            new = " *(новое)*" if r == months[0] else ""
            pdf = f"[📄 PDF]({SITE_URL}/{r.pdf})" if r.pdf else "—"
            csv = f"[📊 CSV]({SITE_URL}/{r.csv})" if r.csv else "—"
            rows.append(f"| **{r.period.capitalize()}**{new} | [Читать онлайн]({SITE_URL}{r.path}) | {pdf} | {csv} |")
        table = "\n".join(rows)
        if year == months[0].year:
            parts.append(f"### 🔹 {year} год\n\n{table}")
        else:
            parts.append(f"<details>\n<summary><b>Архив {year} года (нажмите, чтобы развернуть)</b></summary>\n<br>\n\n{table}\n\n</details>")
    return "\n\n".join(parts)


def main() -> None:
    text = README.read_text(encoding="utf-8")
    if text.count(START) != 1 or text.count(END) != 1:
        sys.exit("update_readme: the RESEARCH marks are missing from README.md")
    before, rest = text.split(START)
    after = rest.split(END)[1]
    new = f"{before}{START}\n{tables()}\n{END}{after}"
    if new == text:
        print("update_readme: up to date")
        return
    with README.open("w", encoding="utf-8", newline="\n") as f:
        f.write(new)
    print("update_readme: README.md updated")


if __name__ == "__main__":
    main()
