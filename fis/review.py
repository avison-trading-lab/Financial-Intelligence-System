"""Read recent Form 4 transaction rows for manual review."""

import sqlite3
from contextlib import closing
from pathlib import Path

TRANSACTION_LABELS = {
    "A": "Grant or award",
    "G": "Gift",
    "P": "Purchase (open-market or private)",
    "S": "Sale (open-market or private)",
}
PURCHASE_FILTER = """t.security_kind = 'nonDerivative' AND t.transaction_code = 'P'
                     AND t.acquired_or_disposed = 'A'"""
REPORTING_OWNERS = """(SELECT GROUP_CONCAT(name, ', ') FROM (
                         SELECT name FROM reporting_owners
                         WHERE accession = f.accession ORDER BY owner_number
                     ))"""


def recent_transactions(database: Path, limit: int, *, purchases_only: bool = False) -> list[str]:
    connection_string = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(connection_string, uri=True)) as connection:
        has_observations = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'edgar_observations'"
        ).fetchone()
        observation_time = "o.first_seen_at" if has_observations else "NULL"
        observation_index = "o.index_url" if has_observations else "NULL"
        observation_join = "LEFT JOIN edgar_observations o USING (accession)" if has_observations else ""
        entries = connection.execute(
            f"""
            SELECT f.accession, f.ticker, f.issuer_name, f.form_type, f.source_url, f.ingested_at,
                   t.transaction_date, t.transaction_code, t.security_title, t.shares,
                   t.price_per_share, {observation_time} AS first_seen_at,
                   {observation_index} AS index_url, t.footnote_ids,
                   {REPORTING_OWNERS} AS owners
            FROM transactions t
            JOIN filings f USING (accession)
            {observation_join}
            WHERE NOT ? OR ({PURCHASE_FILTER})
            ORDER BY COALESCE(first_seen_at, f.ingested_at) DESC, f.accession, t.row_number
            LIMIT ?
            """,
            (purchases_only, limit),
        ).fetchall()

    summaries = []
    for entry in entries:
        (
            accession, ticker, issuer, form, url, imported, date, code, title, shares, price,
            first_seen, index_url, footnotes, owners,
        ) = entry
        company = ticker or issuer or "Unknown issuer"
        label = TRANSACTION_LABELS.get(code, "Other transaction")
        details = [title or "Security unavailable"]
        if shares is not None:
            details.append(f"{shares} shares")
        if price is not None:
            details.append(f"{price} per share (as reported)")

        timing = f"First seen {first_seen}" if first_seen else f"Imported {imported}"
        code_label = f" ({code})" if code else ""
        summary = (
            f"{date or 'Date unavailable'} | {company} | {label}{code_label}\n"
            f"  {', '.join(details)}\n"
            f"  {timing} | Form {form} | {accession}\n"
        )
        if purchases_only:
            summary += f"  Reporting owners: {owners or 'Unavailable'}\n"
            if footnotes:
                summary += f"  Filing footnotes: {footnotes}\n"
            url = index_url or url
        summaries.append(f"{summary}  {url}")
    return summaries
