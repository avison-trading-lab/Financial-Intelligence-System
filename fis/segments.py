"""Group Form 4 purchase events by insider role and Rule 10b5-1 plan, and summarise returns per group.

Each filing falls in exactly one role group so that no filing is counted twice. A filing with several
reporting owners takes the highest group among them, in this order: CEO or CFO, other officer, director,
10% owner, other or unknown. The titles "CEO or CFO" cover Chief Executive/Financial Officer and the
Principal Executive/Financial Officer wording. A bare "President" or "COO" counts as another officer.
"""

import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from statistics import mean, median, stdev

ROLES = ("CEO or CFO", "Other officer", "Director", "10% owner", "Other or unknown")
PLANS = ("10b5-1 plan", "No plan", "Not reported")
MIN_ISSUERS = 10  # below this a group is shown but flagged as too small to read
TOP_EXECUTIVE = re.compile(
    r"\b(ceo|cfo|chief\s+executive|chief\s+financial|principal\s+executive|principal\s+financial)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Segment:
    role: str
    plan: str


UNKNOWN = Segment(ROLES[-1], PLANS[-1])


def relationship_flags(text):
    """Read the SEC archive's relationship text without depending on its separator or letter case.

    Returns (director, officer, ten_percent_owner, other) as booleans, all False for empty text.
    """
    squashed = re.sub(r"[^a-z]", "", (text or "").lower())
    return ("director" in squashed, "officer" in squashed, "tenpercentowner" in squashed, "other" in squashed)


def role_group(owners):
    """owners: (is_director, is_officer, is_ten_percent_owner, is_other, officer_title) tuples.

    A flag may be None (the filing did not say). Titles are only searched for CEO and CFO wording.
    """
    best = len(ROLES) - 1
    for director, officer, ten_percent, other, title in owners:
        if TOP_EXECUTIVE.search(title or "") and officer is not False:
            rank = 0
        elif officer:
            rank = 1
        elif director:
            rank = 2
        elif ten_percent:
            rank = 3
        else:
            rank = len(ROLES) - 1
        best = min(best, rank)
    return ROLES[best]


def plan_group(value):
    """value: 1/0/None from the desk or the SEC's raw checkbox text. Anything unrecognised is not reported."""
    text = str(value).strip().lower() if value is not None else ""
    if text in {"1", "true", "y", "yes"}:
        return PLANS[0]
    if text in {"0", "false", "n", "no"}:
        return PLANS[1]
    return PLANS[2]


def table_columns(connection, table):
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def load_segments(database):
    """Map accession to Segment for a desk or historical database, read-only. Unknown filings are absent."""
    reader = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(reader, uri=True)) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        owners = defaultdict(list)
        plans = {}
        if "historical_filings" in tables:
            if "aff_10b5_1" in table_columns(connection, "historical_filings"):
                plans = dict(connection.execute("SELECT accession, aff_10b5_1 FROM historical_filings"))
            if "historical_owners" in tables:
                for accession, relationship, title in connection.execute(
                        "SELECT accession, relationship, title FROM historical_owners ORDER BY accession, owner_cik"):
                    owners[accession].append((*relationship_flags(relationship), title))
            accessions = {row[0] for row in connection.execute("SELECT accession FROM historical_filings")}
        elif "filings" in tables:
            if "aff_10b5_1" in table_columns(connection, "filings"):
                plans = dict(connection.execute("SELECT accession, aff_10b5_1 FROM filings"))
            if "is_officer" in table_columns(connection, "reporting_owners"):
                for row in connection.execute(
                        """SELECT accession, is_director, is_officer, is_ten_percent_owner, is_other, officer_title
                           FROM reporting_owners ORDER BY accession, owner_number"""):
                    owners[row[0]].append(tuple(row[1:]))
            accessions = {row[0] for row in connection.execute("SELECT accession FROM filings")}
        else:
            return {}
    return {accession: Segment(role_group(owners.get(accession, ())), plan_group(plans.get(accession)))
            for accession in accessions}


@dataclass(frozen=True)
class GroupSummary:
    dimension: str
    group: str
    hold: int
    delay: int
    filings: int
    issuers: int
    mean_excess: Decimal | None
    issuer_mean_excess: Decimal | None
    issuer_se: Decimal | None
    median_excess: Decimal | None
    beat_spy: Decimal | None

    @property
    def readable(self):
        return self.issuers >= MIN_ISSUERS


DIMENSIONS = (
    ("Insider role", lambda segment: segment.role),
    ("Rule 10b5-1 plan", lambda segment: segment.plan),
    ("Role and plan", lambda segment: f"{segment.role} · {segment.plan}"),
)


def summarise_groups(trades, segments, issuer_of, hold, delay):
    """One summary per group and dimension. trades: Result objects, already paired across the scenarios compared.

    The standard error treats each issuer as one observation (issuer means), because several filings from one
    issuer are not independent. It is None with fewer than two issuers.
    """
    summaries = []
    for dimension, label in DIMENSIONS:
        groups = defaultdict(list)
        for trade in trades:
            groups[label(segments.get(trade.accession, UNKNOWN))].append(trade)
        for group, members in sorted(groups.items()):
            excess = [t.stock_return - t.benchmark_return for t in members]
            by_issuer = defaultdict(list)
            for trade, value in zip(members, excess, strict=True):
                by_issuer[issuer_of(trade)].append(value)
            issuer_means = [mean(values) for values in by_issuer.values()]
            error = stdev(issuer_means) / Decimal(len(issuer_means)).sqrt() if len(issuer_means) > 1 else None
            summaries.append(GroupSummary(
                dimension, group, hold, delay, len(members), len(by_issuer), mean(excess), mean(issuer_means),
                error, median(excess), Decimal(sum(value > 0 for value in excess)) / len(excess)))
    return summaries


def format_split(summaries):
    """Plain-text table for the command line: role and plan groups, one row each."""
    lines = []
    for dimension in ("Insider role", "Rule 10b5-1 plan"):
        lines.append(f"{dimension}:")
        for group in ordered(summaries, dimension):
            row = next(r for r in summaries if r.dimension == dimension and r.group == group)
            error = f" ± {row.issuer_se * 100:.2f}" if row.issuer_se is not None else ""
            note = "" if row.readable else f"  (fewer than {MIN_ISSUERS} issuers: too few to read)"
            lines.append(f"  {group:<18} {row.filings:>4} filings {row.issuers:>4} issuers | issuer-weighted excess "
                         f"{row.issuer_mean_excess * 100:+.2f}{error} pp | median {row.median_excess * 100:+.2f} pp "
                         f"| beat benchmark {row.beat_spy:.0%}{note}")
    return "\n".join(lines)


def ordered(summaries, dimension):
    """Groups of one dimension in a fixed, readable order."""
    rank = {name: i for i, name in enumerate((*ROLES, *PLANS))}
    names = sorted({row.group for row in summaries if row.dimension == dimension},
                   key=lambda name: (rank.get(name.split(" · ")[0], 99), rank.get(name.split(" · ")[-1], 99), name))
    return names
