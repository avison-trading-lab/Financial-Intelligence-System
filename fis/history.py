"""Isolated research store for SEC quarterly insider transactions archives."""

import csv
import hashlib
import io
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from zipfile import ZipFile

SCHEMA = """
CREATE TABLE IF NOT EXISTS archives (
    digest TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    details_at TEXT
);
CREATE TABLE IF NOT EXISTS historical_filings (
    accession TEXT PRIMARY KEY,
    archive TEXT NOT NULL REFERENCES archives(digest),
    filing_date TEXT NOT NULL,
    issuer_cik TEXT NOT NULL,
    issuer_name TEXT,
    ticker TEXT,
    aff_10b5_1 TEXT
);
CREATE TABLE IF NOT EXISTS historical_purchases (
    accession TEXT NOT NULL REFERENCES historical_filings(accession),
    transaction_id TEXT NOT NULL,
    transaction_date TEXT NOT NULL,
    security_title TEXT,
    shares TEXT,
    price_per_share TEXT,
    PRIMARY KEY (accession, transaction_id)
);
CREATE TABLE IF NOT EXISTS historical_owners (
    accession TEXT NOT NULL REFERENCES historical_filings(accession),
    owner_cik TEXT NOT NULL,
    owner_name TEXT,
    relationship TEXT,
    title TEXT,
    other_text TEXT,
    PRIMARY KEY (accession, owner_cik)
);
"""
# Added after the first release. Values are stored exactly as the SEC wrote them and read in fis/segments.py,
# so an unexpected format cannot abort an import or be silently misread here.
ADDED_COLUMNS = (("archives", "details_at", "TEXT"), ("historical_filings", "aff_10b5_1", "TEXT"))


def sec_date(value):
    # Month names in the SEC files are English, regardless of system locale.
    day, month, year = value.split("-")
    months = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
    return date(int(year), months.index(month.upper()) + 1, int(day)).isoformat()


def records(archive, name, fields):
    if archive.namelist().count(name) != 1:
        raise ValueError(f"Expected one {name} in the SEC archive.")
    with archive.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, delimiter="\t", quoting=csv.QUOTE_NONE)
        headers = rows.fieldnames or []
        if len(set(headers)) != len(headers) or not set(fields.split()).issubset(headers):
            raise ValueError(f"Unexpected columns in {name}.")
        for row in rows:
            if None in row or None in row.values() or not re.fullmatch(
                r"[0-9]{10}-[0-9]{2}-[0-9]{6}", row["ACCESSION_NUMBER"]
            ):
                raise ValueError(f"Malformed {name} row {rows.line_num}.")
            yield row


def migrate(db):
    """Bring a history database created by an earlier version up to the current columns."""
    for table, column, kind in ADDED_COLUMNS:
        if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def load_details(db, archive, digest):
    """Read the owner relationships and Rule 10b5-1 checkbox for one archive's original Form 4 filings.

    Both are optional in the SEC files: REPORTINGOWNER.tsv may be absent and SUBMISSION.tsv only carries
    AFF10B5ONE in recent data sets. Returns (filings with a checkbox value, owner rows stored).
    """
    known = {row[0] for row in db.execute("SELECT accession FROM historical_filings WHERE archive = ?", (digest,))}
    plans = 0
    for row in records(archive, "SUBMISSION.tsv", "ACCESSION_NUMBER"):
        value = (row.get("AFF10B5ONE") or "").strip()
        if value and row["ACCESSION_NUMBER"] in known:
            db.execute("UPDATE historical_filings SET aff_10b5_1 = ? WHERE accession = ?",
                       (value, row["ACCESSION_NUMBER"]))
            plans += 1
    owners = 0
    if "REPORTINGOWNER.tsv" in archive.namelist():
        for row in records(archive, "REPORTINGOWNER.tsv", "ACCESSION_NUMBER RPTOWNERCIK RPTOWNER_RELATIONSHIP"):
            if row["ACCESSION_NUMBER"] in known:
                owners += db.execute(
                    "INSERT INTO historical_owners VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING", (
                        row["ACCESSION_NUMBER"], row["RPTOWNERCIK"], row.get("RPTOWNERNAME"),
                        row["RPTOWNER_RELATIONSHIP"], row.get("RPTOWNER_TITLE"), row.get("RPTOWNER_TXT"),
                    )).rowcount
    db.execute("UPDATE archives SET details_at = ? WHERE digest = ?", (datetime.now(UTC).isoformat(), digest))
    return plans, owners


def add_quarter_details(database, path):
    """Add owners and the 10b5-1 checkbox to an archive imported before they were stored.

    Returns None when the archive's details are already loaded, else (filings with a checkbox, owner rows).
    """
    with path.open("rb") as source, closing(sqlite3.connect(database)) as db:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        migrate(db)
        row = db.execute("SELECT details_at FROM archives WHERE digest = ?", (digest,)).fetchone()
        if row is None:
            raise ValueError("Import this archive before adding its details.")
        if row[0] is not None:
            return None
        with ZipFile(source) as archive, db:
            return load_details(db, archive, digest)


def import_quarter(database, path):
    """Keep original Form 4 submissions and their non-derivative purchase rows."""
    database.parent.mkdir(parents=True, exist_ok=True)
    with path.open("rb") as source, closing(sqlite3.connect(database)) as db:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='filings'").fetchone():
            raise ValueError("Use a separate database for quarterly archives.")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        migrate(db)
        with ZipFile(source) as archive, db:
            inserted = db.execute(
                "INSERT INTO archives (digest, filename, imported_at) VALUES (?,?,?) ON CONFLICT(digest) DO NOTHING",
                (digest, path.name, datetime.now(UTC).isoformat()),
            )
            if not inserted.rowcount:
                return None
            forms = {}
            submissions = records(archive, "SUBMISSION.tsv",
                "ACCESSION_NUMBER DOCUMENT_TYPE FILING_DATE ISSUERCIK ISSUERNAME ISSUERTRADINGSYMBOL")
            for row in submissions:
                accession = row["ACCESSION_NUMBER"]
                if accession in forms:
                    raise ValueError(f"Duplicate submission {accession}.")
                forms[accession] = row["DOCUMENT_TYPE"]
                if forms[accession] == "4":
                    db.execute("INSERT INTO historical_filings (accession, archive, filing_date, issuer_cik, issuer_name, ticker)"
                               " VALUES (?,?,?,?,?,?)", (
                        accession, digest, sec_date(row["FILING_DATE"]), row["ISSUERCIK"],
                        row["ISSUERNAME"], row["ISSUERTRADINGSYMBOL"].strip().upper(),
                    ))
            transactions = records(archive, "NONDERIV_TRANS.tsv",
                "ACCESSION_NUMBER NONDERIV_TRANS_SK TRANS_CODE TRANS_ACQUIRED_DISP_CD "
                "TRANS_DATE SECURITY_TITLE TRANS_SHARES TRANS_PRICEPERSHARE")
            purchases = 0
            for row in transactions:
                accession = row["ACCESSION_NUMBER"]
                if accession not in forms:
                    raise ValueError(f"Missing submission for {accession}.")
                if (forms[accession], row["TRANS_CODE"], row["TRANS_ACQUIRED_DISP_CD"]) != ("4", "P", "A"):
                    continue
                db.execute("INSERT INTO historical_purchases VALUES (?,?,?,?,?,?)", (
                    accession, row["NONDERIV_TRANS_SK"], sec_date(row["TRANS_DATE"]),
                    row["SECURITY_TITLE"], row["TRANS_SHARES"], row["TRANS_PRICEPERSHARE"],
                ))
                purchases += 1
            if not forms:
                raise ValueError("Empty SEC submission file.")
            load_details(db, archive, digest)
            return sum(form == "4" for form in forms.values()), purchases
