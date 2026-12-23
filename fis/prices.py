"""Build a reproducible, bounded Q3 2026 common-stock research sample."""

import argparse
import csv
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .research import number

START = date(2026, 6, 1)
STOP = date(2026, 12, 23)  # exclusive, avoid the partial current session
SAMPLE_SIZE = 120


def universe(database, directory):
    """Select without inspecting returns. Exclude filings containing other security titles."""
    listings = json.loads(directory.read_bytes())
    if listings["fields"] != ["cik", "name", "ticker", "exchange"]:
        raise ValueError("Unexpected SEC exchange directory format.")
    listed = defaultdict(set)
    for cik, _, symbol, exchange in listings["data"]:
        if exchange in {"NYSE", "Nasdaq"} and re.fullmatch("[A-Z]{1,5}", symbol):
            listed[symbol].add(int(cik))
    reader = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(reader, uri=True)) as db:
        filings = db.execute("""
            SELECT accession, issuer_cik, ticker, issuer_name
            FROM historical_filings JOIN historical_purchases USING (accession)
            WHERE filing_date BETWEEN '2026-07-01' AND '2026-09-30'
            GROUP BY accession HAVING MIN(LOWER(TRIM(COALESCE(security_title,'')))='common stock')=1
            ORDER BY accession
        """)
        return {key: (int(cik), ticker, name) for key, cik, ticker, name in filings
                if listed.get(ticker) == {int(cik)} and ticker != "SPY"}


def sample(eligible):
    def rank(cik):
        return hashlib.sha256(f"FIS-2026Q3-{cik}".encode()).digest()

    issuers = sorted({item[0] for item in eligible.values()}, key=rank)
    chosen = set(issuers[:SAMPLE_SIZE])
    return {key: record for key, record in eligible.items() if record[0] in chosen}


def price_url(ticker):
    start, stop = (int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp()) for d in (START, STOP))
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={start}&period2={stop}&interval=1d"


class NoSeries(ValueError):
    """The provider returned no comparable US adjusted series."""


def parse_chart(content, ticker):
    series, = json.loads(content, parse_float=Decimal)["chart"]["result"]
    meta = series["meta"]
    if meta["symbol"] != ticker or meta["currency"] != "USD" or meta["exchangeTimezoneName"] != "America/New_York":
        raise NoSeries(f"Unexpected market for {ticker}.")
    adjusted = series["indicators"].get("adjclose")
    if not adjusted or not adjusted[0].get("adjclose"):
        raise NoSeries(f"No adjusted closes for {ticker}.")
    closes = adjusted[0]["adjclose"]
    prices = {}
    for stamp, price in zip(series["timestamp"], closes, strict=True):
        session = datetime.fromtimestamp(stamp, UTC).date()
        if price is None:
            continue
        if not START <= session < STOP or session in prices or number(str(price)) is None or price <= 0:
            raise ValueError(f"Invalid daily close for {ticker} on {session}.")
        prices[session] = price
    if not prices:
        raise NoSeries(f"No adjusted closes for {ticker}.")
    return prices, meta.get("longName") or meta.get("shortName") or ""


def collect(symbols, folder, download):
    folder.mkdir(parents=True, exist_ok=True)
    for ticker in ["SPY", *sorted(symbols)]:
        cache = folder / f"{ticker}.json"
        url = price_url(ticker)
        if not cache.exists():
            if not download:
                raise ValueError(f"Missing cached response for {ticker}.")
            sleep(1)
            request = Request(url, headers={"User-Agent": "FIS Research/1.0"})
            try:
                with urlopen(request, timeout=20) as response:
                    content = response.read()
            except HTTPError as error:
                if error.code != 404 or ticker == "SPY":
                    raise
                content = b"null"
            json.loads(content)
            with cache.open("xb") as output:
                output.write(content)
        content = cache.read_bytes()
        if content == b"null" and ticker != "SPY":
            print(f"{ticker} unavailable (404)")
            continue
        try:
            prices, name = parse_chart(content, ticker)
        except NoSeries as error:
            if ticker == "SPY":
                raise
            print(error, flush=True)
            continue
        for day, close in sorted(prices.items()):
            yield day, ticker, close, name, url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/history.sqlite3"))
    parser.add_argument("--directory", type=Path, default=Path("data/2026-12-23-sec-exchanges.json"))
    parser.add_argument("--cache", type=Path, default=Path("data/q3-charts"))
    parser.add_argument("--output", type=Path, default=Path("data/q3-closes.csv"))
    parser.add_argument("--download", action="store_true", help="fetch missing chart responses from Yahoo Finance")
    args = parser.parse_args()
    eligible = universe(args.db, args.directory)
    selected = sample(eligible)
    symbols = {record[1] for record in selected.values()}
    if not symbols or len(symbols) > SAMPLE_SIZE:
        parser.error("Expected one ticker per selected issuer.")
    if args.output.exists():
        parser.error("Choose a new --output file.")
    print(f"Selected {len(symbols)} symbols across {len(selected)} filings.", flush=True)
    rows = list(collect(symbols, args.cache, args.download))
    with args.output.open("x", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["date", "ticker", "adjusted_close", "provider_name", "source"])
        writer.writerows(rows)
    print(f"Saved {len(rows)} closes to {args.output}.")


if __name__ == "__main__":
    main()
