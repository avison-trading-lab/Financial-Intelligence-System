"""FIS command line."""

import argparse
import logging
import os
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

from .edgar import collect_form4, edgar_fetch
from .form4 import ingest_form4
from .review import recent_transactions


def main() -> int:
    parser = argparse.ArgumentParser(description="Financial Intelligence System")
    commands = parser.add_subparsers(dest="command", required=True)
    form4 = commands.add_parser("ingest-form4", help="import a downloaded EDGAR ownership XML file")
    form4.add_argument("xml", type=Path)
    form4.add_argument("--source-url", required=True, help="EDGAR filing or document URL")
    form4.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    form4.add_argument("--published-at", help="verified public availability in ISO 8601 with offset")
    form4.add_argument("--publication-evidence", help="reference for the public availability time")
    collector = commands.add_parser("collect-form4", help="fetch and import a small EDGAR batch")
    collector.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    collector.add_argument("--limit", type=int, choices=range(1, 11), default=3, metavar="1-10")
    review = commands.add_parser("recent-form4", help="show recently imported Form 4 transactions")
    review.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    review.add_argument("--limit", type=int, choices=range(1, 101), default=10, metavar="1-100")
    args = parser.parse_args()

    if args.command == "recent-form4":
        try:
            summaries = recent_transactions(args.db, args.limit)
        except sqlite3.Error as error:
            logging.error("Could not read %s: %s. Import or collect filings first.", args.db, error)
            return 1
        print("\n\n".join(summaries) if summaries else "No imported Form 4 transactions yet.")
        return 0

    if args.command == "collect-form4":
        try:
            fetch = edgar_fetch(os.environ.get("FIS_SEC_CONTACT", "").strip())
            observed, imported, failures = collect_form4(args.db, args.limit, fetch)
        except (OSError, ValueError, ET.ParseError, sqlite3.Error) as error:
            logging.error("EDGAR collection failed: %s", error)
            return 1

        print(f"Observed {observed} unique filings, imported {imported}, failed {failures}")
        return int(failures > 0)

    try:
        accession, inserted, count = ingest_form4(
            args.db, args.xml, args.source_url, args.published_at, args.publication_evidence
        )
    except (OSError, ValueError, ET.ParseError, sqlite3.Error) as error:
        logging.error("Form 4 import failed for %s: %s", args.xml, error)
        return 1

    status = "Imported" if inserted else "Already imported"
    print(f"{status} {accession} ({count} transaction rows) into {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
