"""Read recent Form 4 transaction rows for manual review."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .amounts import number

TRANSACTION_LABELS = {
    "A": "Grant or award",
    "G": "Gift",
    "P": "Purchase (open-market or private)",
    "S": "Sale (open-market or private)",
}
PURCHASE_FILTER = """t.security_kind = 'nonDerivative' AND t.transaction_code = 'P'
                     AND t.acquired_or_disposed = 'A'"""
LEGACY_OWNERS = """(SELECT GROUP_CONCAT(name, ', ') FROM (
                         SELECT name FROM reporting_owners
                         WHERE accession = f.accession ORDER BY owner_number
                     ))"""
# "Jane Doe (Chief Executive Officer / Director), Fund LP (10% owner)". Owners with no recorded role keep just the name.
REPORTING_OWNERS = """(SELECT GROUP_CONCAT(
                         name || CASE WHEN roles = '' THEN '' ELSE ' (' || roles || ')' END, ', ') FROM (
                         SELECT name, TRIM(
                             CASE WHEN is_officer = 1 THEN COALESCE(NULLIF(TRIM(officer_title), ''), 'Officer') || ' / ' ELSE '' END
                             || CASE WHEN is_director = 1 THEN 'Director / ' ELSE '' END
                             || CASE WHEN is_ten_percent_owner = 1 THEN '10% owner / ' ELSE '' END
                             || CASE WHEN is_other = 1 THEN COALESCE(NULLIF(TRIM(other_text), ''), 'Other') || ' / ' ELSE '' END,
                             ' /') AS roles
                         FROM reporting_owners
                         WHERE accession = f.accession ORDER BY owner_number
                     ))"""
PLAN_LABELS = {1: "yes", 0: "no", None: "not reported"}


def holdings_note(shares, following, ownership=None, nature=None):
    """How a purchase changed the reported position, as the filing states it."""
    after = number(following)
    if after is None:
        return None
    kind = {"D": "direct", "I": "indirect"}.get(ownership or "")
    detail = ", ".join(part for part in (kind, nature) if part)
    text = f"{following} shares held after" + (f" ({detail})" if detail else "")
    bought = number(shares)
    if bought is not None and 0 < bought <= after:
        before = after - bought
        text += ", new position" if before == 0 else f", adds {bought / before:.1%} to the prior holding"
    return text


def recent_transactions(database: Path, limit: int, *, purchases_only: bool = False) -> list[str]:
    connection_string = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(connection_string, uri=True)) as connection:
        has_observations = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'edgar_observations'"
        ).fetchone()
        observation_time = "o.first_seen_at" if has_observations else "NULL"
        observation_index = "o.index_url" if has_observations else "NULL"
        observation_join = "LEFT JOIN edgar_observations o USING (accession)" if has_observations else ""
        # A desk saved by an earlier version has none of the later columns and this connection is read-only.
        columns = {row[1] for row in connection.execute("PRAGMA table_info(transactions)")}
        current = "shares_owned_following" in columns
        plan = "f.aff_10b5_1" if current else "NULL"
        holdings = ("t.shares_owned_following, t.direct_or_indirect, t.nature_of_ownership"
                    if current else "NULL, NULL, NULL")
        owners_sql = REPORTING_OWNERS if current else LEGACY_OWNERS
        entries = connection.execute(
            f"""
            SELECT f.accession, f.ticker, f.issuer_name, f.form_type, f.source_url, f.ingested_at,
                   t.transaction_date, t.transaction_code, t.security_title, t.shares,
                   t.price_per_share, {observation_time} AS first_seen_at,
                   {observation_index} AS index_url, t.footnote_ids,
                   {owners_sql} AS owners, {plan} AS plan, {holdings}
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
            first_seen, index_url, footnotes, owners, plan, following, ownership, nature,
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
            note = holdings_note(shares, following, ownership, nature)
            if note:
                summary += f"  Position: {note}\n"
            summary += f"  Rule 10b5-1 plan: {PLAN_LABELS[plan]}\n"
            if footnotes:
                summary += f"  Filing footnotes: {footnotes}\n"
            url = index_url or url
        summaries.append(f"{summary}  {url}")
    return summaries
