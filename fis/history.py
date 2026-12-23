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
    imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS historical_filings (
    accession TEXT PRIMARY KEY,
    archive TEXT NOT NULL REFERENCES archives(digest),
    filing_date TEXT NOT NULL,
    issuer_cik TEXT NOT NULL,
    issuer_name TEXT,
    ticker TEXT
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
"""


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
        with ZipFile(source) as archive, db:
            inserted = db.execute(
                "INSERT INTO archives VALUES (?,?,?) ON CONFLICT(digest) DO NOTHING",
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
                    db.execute("INSERT INTO historical_filings VALUES (?,?,?,?,?,?)", (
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
            return sum(form == "4" for form in forms.values()), purchases
