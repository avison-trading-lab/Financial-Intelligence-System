"""Evaluate Form 4 events with documented publication or an explicit index proxy."""

import csv
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from .form4 import utc_timestamp
from .research import number
from .review import PURCHASE_FILTER


@dataclass(frozen=True)
class Result:
    ticker: str
    accession: str
    published_at: str | None
    entry: date
    exit: date
    stock_return: Decimal
    benchmark_return: Decimal
    index_modified_at: str | None = None


def adjusted_closes(path):
    prices = defaultdict(dict)
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        headers = rows.fieldnames or []
        if len(set(headers)) != len(headers) or not {"date", "ticker", "adjusted_close"}.issubset(headers):
            raise ValueError("Price CSV needs date, ticker and adjusted_close columns.")
        for row in rows:
            ticker = (row["ticker"] or "").strip().upper()
            try:
                session = date.fromisoformat(row["date"] or "")
            except ValueError as error:
                raise ValueError(f"Price CSV row {rows.line_num} requires an ISO date.") from error
            price = number((row["adjusted_close"] or "").strip())
            if None in row or not ticker or price is None or price <= 0 or session in prices[ticker]:
                raise ValueError(f"Price CSV row {rows.line_num} needs a unique ticker/date and a positive close.")
            prices[ticker][session] = price
    return prices


def read_evidence(path):
    evidence = {}
    if path is None:
        return evidence
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        if rows.fieldnames != ["accession", "published_at", "publication_evidence"]:
            raise ValueError("Expected accession,published_at,publication_evidence in that order.")
        for row in rows:
            key = (row["accession"] or "").strip()
            reference = (row["publication_evidence"] or "").strip()
            if None in row or not key or not reference or key in evidence:
                raise ValueError(f"Evidence row {rows.line_num} needs a unique accession and a reference.")
            evidence[key] = utc_timestamp((row["published_at"] or "").strip()), reference
    return evidence


def events(database, evidence_file=None, *, index_proxy=False):
    """One research event per original purchase filing, from exactly one dataset."""
    if index_proxy and evidence_file is not None:
        raise ValueError("Choose one timing basis per run.")
    supplied = read_evidence(evidence_file)
    reader = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(reader, uri=True)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "historical_filings" in tables and "filings" in tables:
            raise ValueError("Mixed historical and desk databases are not supported.")
        if index_proxy:
            if not {"historical_filings", "daily_indexes", "index_matches"} <= tables:
                raise ValueError("Run index-quarter against the historical database first.")
            query = """SELECT f.accession, f.ticker, MAX(p.transaction_date), d.modified_at, d.source_url
                       FROM historical_filings f JOIN historical_purchases p ON p.accession=f.accession
                       LEFT JOIN index_matches m ON m.accession=f.accession AND m.index_day=f.filing_date
                       LEFT JOIN daily_indexes d ON d.index_day=m.index_day
                       GROUP BY f.accession ORDER BY f.accession"""
        elif "historical_filings" in tables:
            query = """SELECT accession, ticker, MAX(transaction_date), NULL, NULL
                       FROM historical_filings JOIN historical_purchases USING (accession)
                       GROUP BY accession ORDER BY accession"""
        else:
            query = f"""SELECT accession, ticker, MAX(transaction_date), published_at, publication_evidence
                        FROM filings JOIN transactions t USING (accession)
                        WHERE form_type = '4' AND ({PURCHASE_FILTER})
                        GROUP BY accession ORDER BY accession"""
        for accession, ticker, latest_trade, timestamp, reference in connection.execute(query):
            if accession in supplied:
                stamp, ref = supplied.pop(accession)
                if timestamp and utc_timestamp(timestamp) != stamp:
                    raise ValueError(f"Conflicting publication time for {accession}.")
                timestamp, reference = stamp, ref
            anchor = utc_timestamp(timestamp) if timestamp and (reference or "").strip() else None
            if anchor and latest_trade and date.fromisoformat(latest_trade) > datetime.fromisoformat(anchor).date():
                raise ValueError(f"Timing reference precedes a purchase in {accession}.")
            yield accession, (ticker or "").strip().upper(), anchor
    if supplied:
        raise ValueError(f"No qualifying original purchase filing for {next(iter(supplied))}.")


@dataclass
class Audit:
    filings: int = 0
    ticker_matches: int = 0
    unknown_publication: int = 0
    unmatched_index: int = 0
    outside_calendar: int = 0
    missing_close: int = 0


def assess(database, price_file, benchmark, hold_sessions, evidence_file=None, *, index_proxy=False):
    prices = adjusted_closes(price_file)
    candidates = events(database, evidence_file, index_proxy=index_proxy)
    return evaluate_window(candidates, prices, benchmark, hold_sessions, index_proxy=index_proxy)


def evaluate_window(candidates, prices, benchmark, hold_sessions, *, index_proxy, delay=0):
    """Evaluate one holding period, optionally waiting extra benchmark sessions."""
    if hold_sessions < 1 or delay < 0:
        raise ValueError("Hold must be positive and delay cannot be negative.")
    market = prices.get(benchmark)
    if not market:
        raise ValueError(f"Price CSV needs benchmark sessions for {benchmark}.")
    sessions = sorted(market)
    audit = Audit()
    results = []
    for accession, ticker, anchor in candidates:
        audit.filings += 1
        stock = prices.get(ticker, {})
        audit.ticker_matches += int(bool(stock))
        if not anchor:
            if index_proxy:
                audit.unmatched_index += 1
            else:
                audit.unknown_publication += 1
            continue
        anchor_day = datetime.fromisoformat(anchor).date()
        first_session = bisect_right(sessions, anchor_day)
        entry_index = first_session + delay
        exit_index = entry_index + hold_sessions
        # Require a calendar anchor on or before publication. Otherwise a late
        # price series silently shifts entry to the first date in the file.
        if first_session == 0 or exit_index >= len(sessions):
            audit.outside_calendar += 1
            continue
        entry, exit = sessions[entry_index], sessions[exit_index]
        if entry not in stock or exit not in stock:
            audit.missing_close += 1
            continue
        results.append(Result(
            ticker, accession, None if index_proxy else anchor, entry, exit,
            stock[exit] / stock[entry] - 1, market[exit] / market[entry] - 1,
            index_modified_at=anchor if index_proxy else None,
        ))
    results.sort(key=lambda result: (result.published_at or result.index_modified_at, result.accession))
    return results, audit


def evaluate(database, price_file, benchmark, hold_sessions):
    results, audit = assess(database, price_file, benchmark, hold_sessions)
    return results, audit.unknown_publication, audit.outside_calendar + audit.missing_close
