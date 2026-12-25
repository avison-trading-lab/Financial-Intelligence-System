"""Parse SEC ownership XML and store filings atomically."""

import re
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = """
CREATE TABLE IF NOT EXISTS filings (
    accession TEXT PRIMARY KEY,
    source_url TEXT NOT NULL,
    form_type TEXT NOT NULL CHECK (form_type IN ('4', '4/A')),
    issuer_cik TEXT NOT NULL,
    issuer_name TEXT,
    ticker TEXT,
    period_of_report TEXT,
    original_submission_date TEXT,
    published_at TEXT,
    publication_evidence TEXT,
    ingested_at TEXT NOT NULL,
    raw_xml BLOB NOT NULL,
    aff_10b5_1 INTEGER
);
CREATE TABLE IF NOT EXISTS reporting_owners (
    accession TEXT NOT NULL REFERENCES filings(accession),
    owner_number INTEGER NOT NULL,
    cik TEXT NOT NULL,
    name TEXT NOT NULL,
    is_director INTEGER,
    is_officer INTEGER,
    is_ten_percent_owner INTEGER,
    is_other INTEGER,
    officer_title TEXT,
    other_text TEXT,
    PRIMARY KEY (accession, owner_number)
);
CREATE TABLE IF NOT EXISTS transactions (
    accession TEXT NOT NULL REFERENCES filings(accession),
    row_number INTEGER NOT NULL,
    security_kind TEXT NOT NULL,
    security_title TEXT,
    transaction_date TEXT,
    deemed_execution_date TEXT,
    transaction_code TEXT,
    acquired_or_disposed TEXT,
    shares TEXT,
    price_per_share TEXT,
    underlying_security_title TEXT,
    footnote_ids TEXT NOT NULL,
    shares_owned_following TEXT,
    direct_or_indirect TEXT,
    nature_of_ownership TEXT,
    PRIMARY KEY (accession, row_number)
);
"""

ARCHIVE_PATH = re.compile(r"/Archives/edgar/data/\d+/(\d{10})(\d{2})(\d{6})/[^/]+")
TRANSACTION_FIELDS = (
    "securityTitle/value",
    "transactionDate/value",
    "deemedExecutionDate/value",
    "transactionCoding/transactionCode",
    "transactionAmounts/transactionAcquiredDisposedCode/value",
    "transactionAmounts/transactionShares/value",
    "transactionAmounts/transactionPricePerShare/value",
    "underlyingSecurity/underlyingSecurityTitle/value",
)


HOLDING_FIELDS = (
    "postTransactionAmounts/sharesOwnedFollowingTransaction/value",
    "ownershipNature/directOrIndirectOwnership/value",
    "ownershipNature/natureOfOwnership/value",
)
# Columns added after the first release. NULL means the filing has not been
# read for them yet (run `backfill-form4`) or the SEC form did not carry the item.
ADDED_COLUMNS = (
    ("filings", "aff_10b5_1", "INTEGER"),
    ("reporting_owners", "is_director", "INTEGER"),
    ("reporting_owners", "is_officer", "INTEGER"),
    ("reporting_owners", "is_ten_percent_owner", "INTEGER"),
    ("reporting_owners", "is_other", "INTEGER"),
    ("reporting_owners", "officer_title", "TEXT"),
    ("reporting_owners", "other_text", "TEXT"),
    ("transactions", "shares_owned_following", "TEXT"),
    ("transactions", "direct_or_indirect", "TEXT"),
    ("transactions", "nature_of_ownership", "TEXT"),
)


def initialize_desk(connection, extra_schema=""):
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='historical_filings'").fetchone():
        raise sqlite3.OperationalError("Use a separate database for the Form 4 desk and quarterly archives.")
    connection.executescript(SCHEMA + extra_schema)
    add_missing_columns(connection)


def add_missing_columns(connection):
    """Bring a desk created by an earlier version up to the current columns without touching its rows."""
    with connection:
        for table, column, kind in ADDED_COLUMNS:
            if column not in {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def filing_accession(source_url: str) -> str:
    url = urlsplit(source_url)
    match = ARCHIVE_PATH.fullmatch(url.path)
    if url.scheme != "https" or url.netloc.lower() != "www.sec.gov" or not match:
        raise ValueError("provide an HTTPS SEC EDGAR archive URL with an accession directory")
    return "-".join(match.groups())


def utc_timestamp(value: str) -> str:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("publication time needs an explicit UTC offset or Z")
    return timestamp.astimezone(UTC).isoformat(timespec="microseconds")


def field(element: ET.Element, path: str) -> str | None:
    return (element.findtext(path) or "").strip() or None


def flag(element: ET.Element, path: str) -> int | None:
    """SEC checkboxes are written 1/0 or true/false. Absent means the form did not carry the item."""
    value = (field(element, path) or "").lower()
    if value in {"1", "true"}:
        return 1
    if value in {"0", "false"}:
        return 0
    return None


def required_field(element: ET.Element, path: str) -> str:
    value = field(element, path)
    if value is None:
        raise ValueError(f"missing Form 4 field {path}")
    return value


def parse_filing(raw_xml: bytes):
    root = ET.fromstring(raw_xml)
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]

    form_type = field(root, "documentType")
    if root.tag != "ownershipDocument" or form_type not in {"4", "4/A"}:
        raise ValueError("expected Form 4 or Form 4/A ownership XML")

    filing = (
        form_type,
        required_field(root, "issuer/issuerCik"),
        field(root, "issuer/issuerName"),
        field(root, "issuer/issuerTradingSymbol"),
        field(root, "periodOfReport"),
        field(root, "dateOfOriginalSubmission"),
    )
    owners = [
        (required_field(owner, "reportingOwnerId/rptOwnerCik"),
         required_field(owner, "reportingOwnerId/rptOwnerName"),
         flag(owner, "reportingOwnerRelationship/isDirector"),
         flag(owner, "reportingOwnerRelationship/isOfficer"),
         flag(owner, "reportingOwnerRelationship/isTenPercentOwner"),
         flag(owner, "reportingOwnerRelationship/isOther"),
         field(owner, "reportingOwnerRelationship/officerTitle"),
         field(owner, "reportingOwnerRelationship/otherText"))
        for owner in root.findall("reportingOwner")
    ]
    if not owners:
        raise ValueError("Form 4 has no reporting owner")

    transactions = []
    for kind in ("nonDerivative", "derivative"):
        for row in root.findall(f"{kind}Table/{kind}Transaction"):
            values = tuple(field(row, path) for path in TRANSACTION_FIELDS)
            references = [note.get("id", "").strip() for note in row.iter("footnoteId")]
            if not all(references):
                raise ValueError("Form 4 footnote reference has no id")
            footnote_ids = " ".join(dict.fromkeys(references))
            holdings = tuple(field(row, path) for path in HOLDING_FIELDS)
            transactions.append((kind, *values, footnote_ids, *holdings))
    return filing, owners, transactions, flag(root, "aff10b5One")


def ingest_form4(
    database: Path,
    xml_file: Path,
    source_url: str,
    published_at: str | None = None,
    publication_evidence: str | None = None,
) -> tuple[str, bool, int]:
    accession = filing_accession(source_url)
    publication_evidence = (publication_evidence or "").strip() or None
    if (published_at is None) != (publication_evidence is None):
        raise ValueError("publication time and its evidence must be provided together")
    if published_at is not None:
        published_at = utc_timestamp(published_at)

    raw_xml = xml_file.read_bytes()
    filing, owners, transactions, plan_10b5_1 = parse_filing(raw_xml)
    ingested_at = datetime.now(UTC).isoformat(timespec="microseconds")
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        initialize_desk(connection)
        with connection:
            inserted = connection.execute(
                """
                INSERT INTO filings (
                    accession, source_url, form_type, issuer_cik, issuer_name, ticker,
                    period_of_report, original_submission_date, published_at,
                    publication_evidence, ingested_at, raw_xml, aff_10b5_1
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(accession) DO NOTHING
                """,
                (accession, source_url, *filing, published_at, publication_evidence, ingested_at, raw_xml, plan_10b5_1),
            ).rowcount == 1
            if not inserted:
                existing_xml, existing_time = connection.execute(
                    "SELECT raw_xml, published_at FROM filings WHERE accession = ?", (accession,)
                ).fetchone()
                if raw_xml != existing_xml:
                    raise ValueError(f"accession {accession} already has different XML")
                if published_at is not None and existing_time is None:
                    connection.execute(
                        "UPDATE filings SET published_at = ?, publication_evidence = ? WHERE accession = ?",
                        (published_at, publication_evidence, accession),
                    )
                elif published_at is not None and published_at != existing_time:
                    raise ValueError(f"accession {accession} already has a different publication time")
            else:
                connection.executemany(
                    """
                    INSERT INTO reporting_owners (
                        accession, owner_number, cik, name, is_director, is_officer,
                        is_ten_percent_owner, is_other, officer_title, other_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ((accession, number, *owner) for number, owner in enumerate(owners, start=1)),
                )
                connection.executemany(
                    """
                    INSERT INTO transactions (
                        accession, row_number, security_kind, security_title, transaction_date,
                        deemed_execution_date, transaction_code, acquired_or_disposed, shares,
                        price_per_share, underlying_security_title, footnote_ids,
                        shares_owned_following, direct_or_indirect, nature_of_ownership
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ((accession, number, *row) for number, row in enumerate(transactions, start=1)),
                )
    return accession, inserted, len(transactions)


def backfill_details(database: Path) -> tuple[int, int]:
    """Fill the later columns from each stored raw XML. Safe to repeat. Returns (filings, rows changed)."""
    changed = 0
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        initialize_desk(connection)
        filings = connection.execute("SELECT accession, raw_xml FROM filings ORDER BY accession").fetchall()
        with connection:
            for accession, raw_xml in filings:
                _, owners, transactions, plan_10b5_1 = parse_filing(raw_xml)
                stored = (
                    connection.execute("SELECT COUNT(*) FROM reporting_owners WHERE accession = ?", (accession,)).fetchone()[0],
                    connection.execute("SELECT COUNT(*) FROM transactions WHERE accession = ?", (accession,)).fetchone()[0],
                )
                if stored != (len(owners), len(transactions)):
                    raise ValueError(f"accession {accession} no longer matches its stored XML")
                changed += connection.execute(
                    "UPDATE filings SET aff_10b5_1 = ? WHERE accession = ? AND aff_10b5_1 IS NOT ?",
                    (plan_10b5_1, accession, plan_10b5_1),
                ).rowcount
                for number, owner in enumerate(owners, start=1):
                    changed += connection.execute(
                        """UPDATE reporting_owners SET is_director = ?, is_officer = ?, is_ten_percent_owner = ?,
                               is_other = ?, officer_title = ?, other_text = ?
                           WHERE accession = ? AND owner_number = ? AND (
                               is_director IS NOT ? OR is_officer IS NOT ? OR is_ten_percent_owner IS NOT ?
                               OR is_other IS NOT ? OR officer_title IS NOT ? OR other_text IS NOT ?)""",
                        (*owner[2:], accession, number, *owner[2:]),
                    ).rowcount
                for number, row in enumerate(transactions, start=1):
                    holdings = row[-3:]
                    changed += connection.execute(
                        """UPDATE transactions SET shares_owned_following = ?, direct_or_indirect = ?,
                               nature_of_ownership = ?
                           WHERE accession = ? AND row_number = ? AND (
                               shares_owned_following IS NOT ? OR direct_or_indirect IS NOT ?
                               OR nature_of_ownership IS NOT ?)""",
                        (*holdings, accession, number, *holdings),
                    ).rowcount
    return len(filings), changed
