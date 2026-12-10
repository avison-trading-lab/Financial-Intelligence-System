"""FIS command line."""

import argparse
import logging
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

from .form4 import ingest_form4


def main() -> int:
    parser = argparse.ArgumentParser(description="Financial Intelligence System")
    commands = parser.add_subparsers(dest="command", required=True)
    form4 = commands.add_parser("ingest-form4", help="import a downloaded EDGAR ownership XML file")
    form4.add_argument("xml", type=Path)
    form4.add_argument("--source-url", required=True, help="EDGAR filing or document URL")
    form4.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    form4.add_argument("--published-at", help="verified public availability in ISO 8601 with offset")
    form4.add_argument("--publication-evidence", help="reference for the public availability time")
    args = parser.parse_args()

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
