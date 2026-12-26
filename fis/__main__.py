"""FIS command line."""

import argparse
import logging
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import BadZipFile

from .backtest import assess
from .daily_index import download_indexes, export_index_audit
from .dashboard import serve_dashboard
from .edgar import edgar_fetch, edgar_resource
from .form4 import backfill_details, ingest_form4
from .history import add_quarter_details, import_quarter
from .research import collection_contact, run_collection
from .review import recent_transactions
from .segments import format_split, load_segments, summarise_groups


def main() -> int:
    parser = argparse.ArgumentParser(description="Financial Intelligence System")
    commands = parser.add_subparsers(dest="command", required=True)
    form4 = commands.add_parser("ingest-form4", help="import a downloaded EDGAR ownership XML file")
    form4.add_argument("xml", type=Path)
    form4.add_argument("--source-url", required=True, help="EDGAR filing or document URL")
    form4.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    form4.add_argument("--published-at", help="verified public availability in ISO 8601 with offset")
    form4.add_argument("--publication-evidence", help="reference for the public availability time")
    backfill = commands.add_parser(
        "backfill-form4", help="fill insider role, 10b5-1 and holdings columns from stored XML")
    backfill.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    collector = commands.add_parser("collect-form4", help="fetch and import a small EDGAR batch")
    collector.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    collector.add_argument("--limit", type=int, choices=range(1, 11), default=3, metavar="1-10")
    review = commands.add_parser("recent-form4", help="show recently imported Form 4 transactions")
    shortlist = commands.add_parser("shortlist-form4", help="show reported insider purchase candidates")
    for command in (review, shortlist):
        command.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
        command.add_argument("--limit", type=int, choices=range(1, 101), default=10, metavar="1-100")
    dashboard = commands.add_parser("dashboard", help="open the local Form 4 review dashboard")
    dashboard.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.add_argument("--open", action="store_true", help="open this dashboard in the default browser")
    archive = commands.add_parser("import-quarter", help="load the SEC quarterly insider transactions ZIP")
    archive.add_argument("archive", type=Path)
    archive.add_argument("--db", type=Path, default=Path("data/history.sqlite3"))
    indexes = commands.add_parser("index-quarter", help="cache SEC daily indexes for an imported quarter")
    indexes.add_argument("quarter", help="calendar quarter, e.g. 2026Q3")
    indexes.add_argument("--db", type=Path, default=Path("data/history.sqlite3"))
    indexes.add_argument("--offline", action="store_true", help="require cached indexes and verify their checksums")
    indexes.add_argument("--report", type=Path, help="write a new CSV of daily index matches")
    backtest = commands.add_parser("backtest-form4", help="evaluate Form 4 events against daily closes")
    backtest.add_argument("--db", type=Path, default=Path("data/fis.sqlite3"))
    backtest.add_argument("--prices", type=Path, required=True, help="CSV with date, ticker and adjusted_close")
    backtest.add_argument("--benchmark", default="SPY")
    backtest.add_argument("--hold", type=int, default=5, help="benchmark sessions between entry and exit")
    timing = backtest.add_mutually_exclusive_group()
    timing.add_argument("--evidence", type=Path, help="publication evidence CSV keyed by accession")
    timing.add_argument("--index-proxy", action="store_true", help="use daily index modification dates for sensitivity testing")
    backtest.add_argument("--audit-only", action="store_true", help="show data coverage without event returns")
    backtest.add_argument("--split", action="store_true",
                          help="also summarise excess return by insider role and Rule 10b5-1 plan")
    args = parser.parse_args()

    if args.command == "index-quarter":
        try:
            fetch = None if args.offline else edgar_resource(collection_contact(args.db))
            new, days, matched, total = download_indexes(args.db, args.quarter, fetch)
            if args.report:
                export_index_audit(args.db, args.quarter, args.report)
        except (OSError, ValueError, sqlite3.Error) as error:
            logging.error("SEC daily index import stopped: %s", error)
            return 1
        print(f"{new} new indexes across {days} days. Matched {matched:,} of {total:,} purchase filings.")
        return 0

    if args.command == "import-quarter":
        try:
            result = import_quarter(args.db, args.archive)
            added = add_quarter_details(args.db, args.archive) if result is None else None
        except (OSError, ValueError, BadZipFile, sqlite3.Error) as error:
            logging.error("SEC quarter import failed: %s", error)
            return 1
        if result is None and added is None:
            print("Archive already imported.")
        elif result is None:
            print(f"Archive already imported. Added insider details: {added[0]:,} filings with a Rule 10b5-1 value, "
                  f"{added[1]:,} reporting owners.")
        else:
            print(f"Imported {result[0]:,} original Form 4 filings and {result[1]:,} purchase rows into {args.db}.")
        return 0

    if args.command == "dashboard":
        if not 0 <= args.port <= 65535:
            parser.error("--port must be between 0 and 65535")
        try:
            serve_dashboard(args.db, args.port, args.open)
        except (OSError, sqlite3.Error) as error:
            logging.error("Could not open the FIS dashboard: %s", error)
            return 1
        return 0

    if args.command == "backtest-form4":
        if args.hold < 1:
            parser.error("--hold must be at least one session")
        if args.split and args.audit_only:
            parser.error("--split needs event returns, so it cannot be combined with --audit-only")
        try:
            trades, audit = assess(args.db, args.prices, args.benchmark.strip().upper(), args.hold,
                                   args.evidence, index_proxy=args.index_proxy)
        except (OSError, ValueError, sqlite3.Error) as error:
            logging.error("Form 4 backtest could not run: %s", error)
            return 1
        if args.index_proxy:
            print("SENSITIVITY TEST | SEC daily index Last-Modified (UTC) proxy. Publication times remain unknown.")
            excluded = f"{audit.unmatched_index:,} without matched daily index"
        else:
            print("Timing basis: documented publication only.")
            excluded = f"{audit.unknown_publication:,} without publication evidence"
        print(f"Original purchase filings: {audit.filings:,}. Ticker present in price file: {audit.ticker_matches:,}.")
        print(f"Excluded: {excluded}, "
              f"{audit.outside_calendar:,} outside benchmark coverage, "
              f"{audit.missing_close:,} missing entry or exit close.")
        print(f"Eligible events: {len(trades):,}.")
        if args.audit_only:
            return 0
        for trade in trades:
            excess = trade.stock_return - trade.benchmark_return
            basis = f"index proxy {trade.index_modified_at}" if args.index_proxy else f"published {trade.published_at}"
            print(f"{trade.ticker} {trade.accession} | {basis} | {trade.entry} to {trade.exit} | "
                  f"stock {trade.stock_return:+.2%} | benchmark {trade.benchmark_return:+.2%} | excess {excess:+.2%}")
        if args.split:
            try:
                segments = load_segments(args.db)
            except sqlite3.Error as error:
                logging.error("Could not read insider details: %s", error)
                return 1
            if not trades:
                print("No eligible events to split.")
            else:
                print(f"\nSplit by insider role and Rule 10b5-1 plan, {args.hold}-session hold. Each ticker counts as one issuer. "
                      "Small groups are noise.")
                print(format_split(summarise_groups(trades, segments, lambda trade: trade.ticker, args.hold, 0)))
        return 0

    if args.command in {"recent-form4", "shortlist-form4"}:
        purchases_only = args.command == "shortlist-form4"
        try:
            summaries = recent_transactions(args.db, args.limit, purchases_only=purchases_only)
        except sqlite3.Error as error:
            logging.error("Could not read %s: %s. Import or collect filings first.", args.db, error)
            return 1
        empty_message = (
            "No Form 4 purchase candidates in this database."
            if purchases_only else "No imported Form 4 transactions yet."
        )
        print("\n\n".join(summaries) if summaries else empty_message)
        return 0

    if args.command == "backfill-form4":
        if not args.db.exists():
            logging.error("No database at %s.", args.db)
            return 1
        try:
            filings, changed = backfill_details(args.db)
        except (OSError, ValueError, ET.ParseError, sqlite3.Error) as error:
            logging.error("Form 4 backfill stopped: %s", error)
            return 1
        print(f"Read {filings:,} stored filings and updated {changed:,} rows.")
        return 0

    if args.command == "collect-form4":
        try:
            fetch = edgar_fetch(collection_contact(args.db))
            observed, imported, failures = run_collection(args.db, args.limit, fetch)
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
