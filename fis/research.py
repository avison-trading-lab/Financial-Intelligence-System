"""Local review state and collection history for the Form 4 workflow."""

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Context, Decimal, InvalidOperation
from pathlib import Path

from .charts import purchase_charts
from .edgar import OBSERVATIONS, collect_form4, edgar_fetch
from .form4 import initialize_desk
from .review import PURCHASE_FILTER, REPORTING_OWNERS


STATUSES = {"pending": "For review", "watch": "Watch", "dismissed": "Dismissed"}
INTERVALS = {0: "Off", 15: "Every 15 minutes", 60: "Every hour", 240: "Every four hours"}

RESEARCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS purchase_reviews (
    accession TEXT NOT NULL,
    row_number INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('watch', 'dismissed')),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (accession, row_number),
    FOREIGN KEY (accession, row_number) REFERENCES transactions (accession, row_number)
);
CREATE TABLE IF NOT EXISTS collection_runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    observed INTEGER,
    imported INTEGER,
    failures INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS dashboard_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    collection_interval INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class Filters:
    ticker: str = ""
    status: str = "pending"
    minimum_value: str = ""

    def __post_init__(self):
        if len(self.ticker) > 32 or self.status not in {*STATUSES, "all"}:
            raise ValueError("Choose a valid ticker and review status.")
        if self.minimum_value and number(self.minimum_value) is None:
            raise ValueError("Enter a non-negative minimum value using digits and a decimal point.")


def number(value):
    """Parse an amount without accepting infinities or unbounded exponents."""
    if not value or len(value) > 32 or not all(character in "0123456789." for character in value):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def reported_value(shares, price):
    quantity, unit_price = number(shares), number(price)
    return Context(prec=64).multiply(quantity, unit_price) if quantity is not None and unit_price is not None else None


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(database):
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize(database: Path):
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(database)) as connection:
        initialize_desk(connection, OBSERVATIONS + RESEARCH_SCHEMA)


def collection_contact(database: Path):
    supplied = os.environ.get("FIS_SEC_CONTACT", "").strip()
    if supplied:
        return supplied
    try:
        return database.with_name("sec-contact.txt").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def save_contact(database: Path, contact: str):
    edgar_fetch(contact)  # Validate using the same rules as the collector.
    database.with_name("sec-contact.txt").write_text(contact + "\n", encoding="utf-8")


def collection_interval(database):
    with closing(connect(database)) as connection:
        row = connection.execute("SELECT collection_interval FROM dashboard_settings WHERE id = 1").fetchone()
    return row[0] if row else 0


def save_interval(database, minutes):
    if minutes not in INTERVALS:
        raise ValueError("Choose one of the available collection intervals.")
    with closing(connect(database)) as connection, connection:
        connection.execute(
            """INSERT INTO dashboard_settings VALUES (1, ?)
               ON CONFLICT (id) DO UPDATE SET collection_interval = excluded.collection_interval""",
            (minutes,),
        )


def run_collection(database, limit, fetch):
    initialize(database)
    with closing(connect(database)) as connection:
        with connection:
            run_id = connection.execute(
                "INSERT INTO collection_runs (started_at, status) VALUES (?, 'running')", (now(),)
            ).lastrowid
        try:
            observed, imported, failures = collect_form4(database, limit, fetch)
        except Exception as error:
            with connection:
                connection.execute(
                    "UPDATE collection_runs SET finished_at = ?, status = 'failed', error = ? WHERE id = ?",
                    (now(), str(error)[:500], run_id),
                )
            raise
        with connection:
            connection.execute(
                """UPDATE collection_runs SET finished_at = ?, status = ?, observed = ?, imported = ?, failures = ?
                   WHERE id = ?""",
                (now(), "partial" if failures else "complete", observed, imported, failures, run_id),
            )
    return observed, imported, failures


def save_review(database, accession, row_number, status):
    if status not in STATUSES:
        raise ValueError("Choose a valid review status.")
    with closing(connect(database)) as connection, connection:
        candidate = connection.execute(
            f"""SELECT 1 FROM transactions t WHERE accession = ? AND row_number = ?
                AND ({PURCHASE_FILTER})""",
            (accession, row_number),
        ).fetchone()
        if candidate is None:
            raise ValueError("That purchase candidate is unavailable.")
        if status == "pending":
            connection.execute(
                "DELETE FROM purchase_reviews WHERE accession = ? AND row_number = ?", (accession, row_number)
            )
        else:
            connection.execute(
                """INSERT INTO purchase_reviews VALUES (?, ?, ?, ?)
                   ON CONFLICT (accession, row_number)
                   DO UPDATE SET status = excluded.status, updated_at = excluded.updated_at""",
                (accession, row_number, status, now()),
            )


def dashboard_data(database, filters, page_size, page):
    with closing(connect(database)) as connection:
        counts = connection.execute(
            f"""SELECT (SELECT COUNT(*) FROM filings) AS imported,
                      (SELECT COUNT(*) FROM edgar_observations o WHERE NOT EXISTS
                          (SELECT 1 FROM filings f WHERE f.accession = o.accession)) AS queued,
                      (SELECT COUNT(*) FROM transactions t LEFT JOIN purchase_reviews r USING (accession, row_number)
                          WHERE r.status IS NULL AND ({PURCHASE_FILTER})) AS pending"""
        ).fetchone()
        history = connection.execute("SELECT * FROM collection_runs ORDER BY id DESC LIMIT 6").fetchall()
        rows = connection.execute(
            f"""SELECT f.accession, t.row_number, f.ticker, f.issuer_cik, f.issuer_name, f.form_type, t.transaction_date,
                       t.security_title, t.shares, t.price_per_share, t.footnote_ids, f.published_at,
                       o.first_seen_at, f.ingested_at, COALESCE(o.index_url, f.source_url) AS source_url,
                       COALESCE(r.status, 'pending') AS review_status, {REPORTING_OWNERS} AS owners
                FROM transactions t JOIN filings f USING (accession)
                LEFT JOIN edgar_observations o USING (accession)
                LEFT JOIN purchase_reviews r USING (accession, row_number)
                WHERE ({PURCHASE_FILTER}) AND (? = '' OR UPPER(f.ticker) = ?)
                      AND (? = 'all' OR COALESCE(r.status, 'pending') = ?)
                ORDER BY COALESCE(o.first_seen_at, f.ingested_at) DESC, f.accession, t.row_number""",
            (filters.ticker, filters.ticker, filters.status, filters.status),
        )
        matches = []
        minimum = number(filters.minimum_value)
        for row in rows:
            value = reported_value(row["shares"], row["price_per_share"])
            if minimum is None or (value is not None and value >= minimum):
                matches.append((row, value))
    last_page = max(1, (len(matches) + page_size - 1) // page_size)
    page = min(page, last_page)
    start = (page - 1) * page_size
    charts = purchase_charts(row for row, _ in matches)
    return counts, history, matches[start:start + page_size], len(matches), page, last_page, charts
