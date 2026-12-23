"""Keep static/btc-usd.csv: the bitcoin price at the end of every month, for the MEDIANA index chart.

Source: public monthly BTC/USDT candles of Binance, months in UTC. The first row is March 2022, whose close
is the price on 1 April 2022, the day the index starts. Only finished months are added; saved rows never change.
Run by .github/workflows/sync-sheet.yml; can also be run by hand: python sync_btc.py
"""
from __future__ import annotations

import csv
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

START = datetime(2022, 3, 1, tzinfo=timezone.utc)
# The market-data host: unlike api.binance.com it also answers servers in the USA, where GitHub runs its jobs.
URL = "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1M&limit=1000&startTime={}"
TARGET = Path(__file__).resolve().parent / "static" / "btc-usd.csv"


def month_name(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%m.%y")


def main() -> None:
    saved: dict[str, str] = {}
    if TARGET.is_file():
        with TARGET.open(encoding="utf-8", newline="") as f:
            saved = {r["month"]: r["close"] for r in csv.DictReader(f)}

    request = urllib.request.Request(URL.format(int(START.timestamp() * 1000)), headers={"User-Agent": "price-sync"})
    with urllib.request.urlopen(request, timeout=60) as response:
        candles = json.load(response)
    now = time.time() * 1000
    # candle: [open time, open, high, low, close, volume, close time, ...]
    fresh = {month_name(c[0]): f"{float(c[4]):.2f}" for c in candles if c[6] < now}
    if not fresh or month_name(candles[0][0]) != START.strftime("%m.%y") or any(float(v) <= 0 for v in fresh.values()):
        sys.exit("sync_btc: unexpected answer from the exchange; nothing written")

    rows = {**fresh, **saved}  # candles come in order of time; a saved price wins
    if rows == saved:
        print("sync_btc: up to date")
        return
    with TARGET.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([("month", "close"), *rows.items()])
    print(f"sync_btc: {len(rows) - len(saved)} month(s) added, the last is {list(rows)[-1]}")


if __name__ == "__main__":
    main()
