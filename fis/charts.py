"""Summaries of the filtered Form 4 purchase rows shown in the dashboard."""

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime


LAG_LABELS = ("Same day", "1–2 days", "3–7 days", "8+ days")


@dataclass(frozen=True)
class PurchaseCharts:
    activity: list[tuple[date, int]]
    issuers: list[tuple[str, str, int]]
    lag_counts: tuple[int, ...]


def transaction_day(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def observed_day(value):
    try:
        timestamp = datetime.fromisoformat(value) if value else None
        return timestamp.astimezone(UTC).date() if timestamp and timestamp.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def purchase_charts(rows):
    activity = Counter()
    issuer_filings = defaultdict(set)
    issuer_labels = {}
    lag_counts = [0] * len(LAG_LABELS)
    for row in rows:
        issuer = row["issuer_cik"]
        issuer_filings[issuer].add(row["accession"])
        issuer_labels.setdefault(issuer, (row["ticker"] or "", row["issuer_name"] or f"CIK {issuer}"))

        trade_day = transaction_day(row["transaction_date"])
        if trade_day is None:
            continue
        activity[trade_day.toordinal()] += 1
        first_seen = observed_day(row["first_seen_at"])
        if first_seen is not None and first_seen >= trade_day:
            days = (first_seen - trade_day).days
            lag_counts[bisect_left((0, 2, 7), days)] += 1

    latest = max(activity, default=0)
    days = [(date.fromordinal(day), activity[day]) for day in range(max(1, latest - 13), latest + 1)]
    ranked = sorted(issuer_filings, key=lambda issuer: (-len(issuer_filings[issuer]), issuer_labels[issuer], issuer))
    issuers = [(*issuer_labels[issuer], len(issuer_filings[issuer])) for issuer in ranked[:5]]
    return PurchaseCharts(days, issuers, tuple(lag_counts))
