"""Archive EDGAR daily dissemination indexes for a separate timing sensitivity test."""

import csv
import gzip
import hashlib
import re
import sqlite3
from calendar import monthrange
from contextlib import closing
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime

from .edgar import ORIGIN

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_indexes (
    index_day TEXT PRIMARY KEY,
    source_url TEXT NOT NULL,
    modified_at TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    compressed_index BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS index_matches (
    accession TEXT PRIMARY KEY REFERENCES historical_filings(accession),
    index_day TEXT NOT NULL REFERENCES daily_indexes(index_day)
);
"""


def index_url(day):
    quarter = (day.month - 1) // 3 + 1
    return f"{ORIGIN}/Archives/edgar/daily-index/{day.year}/QTR{quarter}/master.{day:%Y%m%d}.idx"


def index_entries(content, day):
    """Match issuer-side Form 4 listings, ignoring separate reporting-owner rows."""
    header = b"CIK|Company Name|Form Type|Date Filed|File Name"
    lines = iter(content.splitlines())
    if header not in lines or not next(lines, b"").startswith(b"----"):
        raise ValueError(f"Invalid SEC master index for {day}.")
    entries = set()
    for line in lines:
        if not line.strip():
            continue
        company, form, filed, path = line.decode("latin-1").rsplit("|", 3)
        cik, _ = company.split("|", 1)
        if form != "4" or filed != day.strftime("%Y%m%d"):
            continue
        match = re.fullmatch(r"edgar/data/[0-9]+/([0-9]{10}-[0-9]{2}-[0-9]{6})\.txt", path)
        if not match or not cik.isdecimal():
            raise ValueError(f"Malformed Form 4 listing in {day} index.")
        entries.add((match[1], int(cik)))
    return entries


def quarter_bounds(quarter):
    if not re.fullmatch(r"[0-9]{4}Q[1-4]", quarter):
        raise ValueError("Specify a quarter such as 2026Q3.")
    first_month = int(quarter[-1]) * 3 - 2
    start = f"{quarter[:4]}-{first_month:02d}-01"
    last_month = first_month + 2
    last_day = monthrange(int(quarter[:4]), last_month)[1]
    end = f"{quarter[:4]}-{last_month:02d}-{last_day}"
    return start, end


def export_index_audit(database, quarter, path):
    """Write every purchase filing, including unmatched rows, without modifying evidence."""
    bounds = quarter_bounds(quarter)
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute("""
            SELECT f.accession, f.ticker, f.issuer_cik, MAX(p.transaction_date) AS latest_trade_date,
                   f.filing_date, m.index_day, d.modified_at AS index_last_modified_utc,
                   d.retrieved_at AS index_retrieved_utc, d.source_url, d.sha256
            FROM historical_filings f JOIN historical_purchases p ON p.accession=f.accession
            LEFT JOIN index_matches m ON m.accession=f.accession AND m.index_day=f.filing_date
            LEFT JOIN daily_indexes d ON d.index_day=m.index_day
            WHERE f.filing_date BETWEEN ? AND ?
            GROUP BY f.accession ORDER BY f.filing_date, f.accession
        """, bounds)
        with path.open("x", encoding="utf-8-sig", newline="") as output:
            writer = csv.writer(output)
            writer.writerow([column[0] for column in rows.description])
            for row in rows:
                writer.writerow(["'" + value if value and value.lstrip().startswith(("=", "+", "-", "@"))
                                 else value for value in row])


def download_indexes(database, quarter, fetch=None):
    """Fetch only days with original purchase filings. Commit each day for safe resumption."""
    start, end = quarter_bounds(quarter)
    uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        filings = db.execute("""
            SELECT f.filing_date, f.accession, f.issuer_cik
            FROM historical_filings f
            WHERE f.filing_date BETWEEN ? AND ? AND EXISTS (
                SELECT 1 FROM historical_purchases p WHERE p.accession=f.accession)
            ORDER BY f.filing_date, f.accession
        """, (start, end)).fetchall()
        if not filings:
            raise ValueError(f"No original purchase filings for {quarter}.")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        by_day = {}
        for day, accession, cik in filings:
            by_day.setdefault(day, []).append((accession, int(cik)))
        downloaded = matched = 0
        for key, candidates in by_day.items():
            day = date.fromisoformat(key)
            cached = db.execute("SELECT compressed_index, sha256 FROM daily_indexes WHERE index_day=?", (key,)).fetchone()
            if cached:
                content = gzip.decompress(cached[0])
                if hashlib.sha256(content).hexdigest() != cached[1]:
                    raise ValueError(f"Index checksum mismatch for {key}.")
            else:
                url = index_url(day)
                if fetch is None:
                    raise ValueError(f"Missing cached index for {key}. Run without --offline to download it.")
                content, header = fetch(url)
                retrieved = datetime.now(UTC)
                modified = parsedate_to_datetime(header or "")
                if modified.utcoffset() is None or modified > retrieved or modified.astimezone(UTC).date() < day:
                    raise ValueError(f"Unusable Last-Modified on {url}.")
                downloaded += 1
            listings = index_entries(content, day)
            matches = [(accession, key) for accession, cik in candidates if (accession, cik) in listings]
            with db:
                if not cached:
                    db.execute("INSERT INTO daily_indexes VALUES (?,?,?,?,?,?)", (
                        key, url, modified.astimezone(UTC).isoformat(), retrieved.isoformat(),
                        hashlib.sha256(content).hexdigest(), gzip.compress(content, compresslevel=3),
                    ))
                db.executemany("INSERT INTO index_matches VALUES (?,?) ON CONFLICT(accession) DO NOTHING", matches)
            matched += len(matches)
        return downloaded, len(by_day), matched, len(filings)
