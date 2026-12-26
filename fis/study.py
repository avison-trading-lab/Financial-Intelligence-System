"""Paired entry-delay sensitivity study for the Q3 2026 SEC sample."""

import argparse
import csv
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import mean, median

from .backtest import adjusted_closes, evaluate_window, events
from .prices import START, STOP, sample, universe
from .segments import load_segments, summarise_groups
from .study_report import report

HOLDS = (5, 10, 20, 60, 90)
DELAYS = (0, 1, 5)
# Common-stock labels where US quote vs underlying share identity needs manual review.
REVIEW = {"TM", "LGHL", "RDGT"}
HOLIDAYS = {date.fromisoformat(d) for d in ("2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26")}


def validate_calendar(market):
    if not market or min(market) != START or not date(2026, 12, 1) <= max(market) < STOP:
        raise ValueError("Expected SPY coverage from June 1 through December 2026 within the study window.")
    expected = {d for i in range((max(market) - START).days + 1)
                if (d := START + timedelta(days=i)).weekday() < 5 and d not in HOLIDAYS}
    if set(market) != expected:
        raise ValueError("SPY calendar has missing or unexpected sessions.")


@dataclass(frozen=True)
class Summary:
    hold: int
    delay: int
    available: int
    paired: int
    issuers: int
    mean_stock: Decimal | None
    mean_spy: Decimal | None
    mean_excess: Decimal | None
    issuer_mean_excess: Decimal | None
    median_excess: Decimal | None
    beat_spy: Decimal | None
    distinct_entries: int
    distinct_mean_excess: Decimal | None
    distinct_beat_spy: Decimal | None


def summarise(hold, delay, trades, common, selected):
    if not common:
        return Summary(hold, delay, len(trades), 0, 0, None, None, None, None, None, None, 0, None, None)
    by_issuer = defaultdict(list)
    entries = {}
    matched = [trades[key] for key in sorted(common)]
    for trade in matched:
        cik = selected[trade.accession][0]
        by_issuer[cik].append(trade.stock_return - trade.benchmark_return)
        entries[cik, trade.entry] = trade.stock_return - trade.benchmark_return
    excess = [value for values in by_issuer.values() for value in values]
    return Summary(
        hold, delay, len(trades), len(matched), len(by_issuer),
        mean(t.stock_return for t in matched), mean(t.benchmark_return for t in matched),
        mean(excess), mean(mean(values) for values in by_issuer.values()), median(excess),
        Decimal(sum(value > 0 for value in excess)) / len(excess),
        len(entries), mean(entries.values()),
        Decimal(sum(value > 0 for value in entries.values())) / len(entries),
    )


def paired_scenarios(candidates, prices, hold, delays):
    """Trades per entry delay for one horizon, and the accessions that have every delayed price."""
    scenarios = {}
    for delay in delays:
        trades, _ = evaluate_window(candidates, prices, "SPY", hold, index_proxy=True, delay=delay)
        scenarios[delay] = {trade.accession: trade for trade in trades}
    return scenarios, set.intersection(*(set(trades) for trades in scenarios.values()))


def study(candidates, selected, prices, holds=HOLDS, delays=DELAYS):
    """For each horizon, require each included accession to have all delayed prices."""
    summaries, details = [], []
    for hold in holds:
        scenarios, common = paired_scenarios(candidates, prices, hold, delays)
        for delay, trades in scenarios.items():
            summaries.append(summarise(hold, delay, trades, common, selected))
            for key, trade in trades.items():
                details.append(dict(
                    hold=hold, delay=delay, paired=key in common, accession=key,
                    issuer_cik=selected[key][0], ticker=trade.ticker, index_proxy_utc=trade.index_modified_at,
                    entry=trade.entry, exit=trade.exit, stock_return=trade.stock_return,
                    spy_return=trade.benchmark_return, excess=trade.stock_return - trade.benchmark_return,
                ))
    return summaries, details


def split_study(candidates, selected, prices, segments, holds=HOLDS, delays=DELAYS):
    """Excess return by insider role and Rule 10b5-1 plan, on the same paired filings as the main study."""
    rows = []
    for hold in holds:
        scenarios, common = paired_scenarios(candidates, prices, hold, delays)
        for delay, trades in scenarios.items():
            paired = [trades[key] for key in sorted(common)]
            rows.extend(summarise_groups(paired, segments, lambda trade: selected[trade.accession][0], hold, delay))
    return rows


def write_rows(path, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/history.sqlite3"))
    parser.add_argument("--directory", type=Path, default=Path("data/2026-12-23-sec-exchanges.json"))
    parser.add_argument("--prices", type=Path, default=Path("data/q3-closes.csv"))
    parser.add_argument("--output", type=Path, default=Path("data/q3-report"))
    args = parser.parse_args()
    eligible = universe(args.db, args.directory)
    selected = sample(eligible)
    prices = adjusted_closes(args.prices)
    validate_calendar(prices.get("SPY"))
    candidates = []
    coverage = []
    for key, ticker, anchor in events(args.db, index_proxy=True):
        if key not in selected:
            continue
        cik, symbol, _ = selected[key]
        if ticker != symbol:
            raise ValueError(f"Ticker mismatch for {key}.")
        reason = ("security review" if ticker in REVIEW else "no index match" if not anchor else
                  "no prices" if ticker not in prices else "candidate")
        coverage.append(dict(accession=key, issuer_cik=cik, ticker=ticker, index_proxy_utc=anchor, status=reason))
        if reason == "candidate":
            candidates.append((key, ticker, anchor))
    if len(coverage) != len(selected):
        raise ValueError("Sample and filing counts disagree.")
    summaries, details = study(candidates, selected, prices)
    if not details:
        parser.error("No eligible event windows.")
    segments = load_segments(args.db)
    splits = split_study(candidates, selected, prices, segments)
    split_rows = [dict(asdict(row), readable=row.readable) for row in splits]
    html = report(eligible, coverage, summaries, max(prices["SPY"]), splits, segments)
    args.output.mkdir(parents=True, exist_ok=False)
    write_rows(args.output / "summary.csv", [asdict(row) for row in summaries])
    write_rows(args.output / "windows.csv", details)
    write_rows(args.output / "coverage.csv", coverage)
    if split_rows:
        write_rows(args.output / "split.csv", split_rows)
    (args.output / "index.html").write_text(html, encoding="utf-8")
    print(f"SEC daily index proxy only | {len(eligible)} eligible filings | {len(selected)} sampled | "
          f"{len(candidates)} candidates | SPY through {max(prices['SPY'])}")
    for row in summaries:
        score = f"{row.issuer_mean_excess:+.2%}" if row.paired else "n/a"
        print(f"{row.hold:2} sessions +{row.delay} | {row.paired} paired filings | {row.issuers} issuers | "
              f"issuer-weighted excess {score}")
    print(args.output / "index.html")


if __name__ == "__main__":
    main()
