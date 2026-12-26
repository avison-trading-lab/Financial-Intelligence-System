import json
import sqlite3
import unittest
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from fis.backtest import evaluate_window
from fis.history import SCHEMA
from fis.prices import START, STOP, NoSeries, parse_chart, sample, universe
from fis.study import HOLIDAYS, study, validate_calendar
from fis.study_report import report


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.sessions = [date(2026, 7, 6) + timedelta(days=i) for i in range(5)]
        self.prices = {
            ticker: dict(zip(self.sessions, map(Decimal, closes)))
            for ticker, closes in {
                "SPY": [100, 100, 100, 100, 100],
                "A": [100, 100, 130, 130, 120],
                "B": [100, 100, 90, 90, 100],
                "C": [100, 100, 95],
            }.items()
        }
        self.selected = {"1": (1, "A", ""), "2": (1, "A", ""), "3": (2, "B", ""), "4": (3, "C", "")}
        self.events = [(key, ticker, "2026-07-06T01:00:00Z") for key, (_, ticker, _) in self.selected.items()]

    def test_paired_by_accession_and_issuer_weight(self):
        rows, details = study(self.events, self.selected, self.prices, holds=(1,), delays=(0, 1))
        first, late = rows
        self.assertEqual((first.available, late.available, first.paired, late.paired), (4, 3, 3, 3))
        self.assertEqual(first.issuers, 2)
        self.assertEqual(first.mean_excess, Decimal("0.5") / 3)
        self.assertEqual(first.issuer_mean_excess, Decimal("0.1"))
        self.assertEqual(first.beat_spy, Decimal(2) / 3)
        self.assertEqual(first.distinct_entries, 2)
        self.assertEqual(first.distinct_mean_excess, Decimal("0.1"))
        self.assertEqual(first.distinct_beat_spy, Decimal("0.5"))
        self.assertEqual(late.mean_excess, 0)
        self.assertEqual(late.beat_spy, 0)
        self.assertEqual([d["paired"] for d in details if d["accession"] == "4"], [False])
        self.assertEqual(details[0]["entry"], self.sessions[1])
        self.assertEqual(details[-1]["entry"], self.sessions[2])

    def test_incomplete_horizon_is_not_zero(self):
        rows, details = study(self.events, self.selected, self.prices, holds=(3,))
        self.assertEqual(rows[0].available, 3)
        self.assertIsNone(rows[0].issuer_mean_excess)
        self.assertTrue(all(not d["paired"] for d in details))
        self.assertIn("—", report(self.selected, [], rows, self.sessions[-1]))

    def test_delay_cannot_repair_missing_start(self):
        old = [("1", "A", "2026-06-01T00:00:00Z")]
        trades, audit = evaluate_window(old, self.prices, "SPY", 1, index_proxy=True, delay=2)
        self.assertEqual((trades, audit.outside_calendar), ([], 1))

    def test_missing_benchmark_session(self):
        days = {START + timedelta(days=i) for i in range((STOP - START).days)}
        market = {day: 1 for day in days - HOLIDAYS if day.weekday() < 5}
        validate_calendar(market)
        del market[date(2026, 8, 3)]
        with self.assertRaisesRegex(ValueError, "calendar"):
            validate_calendar(market)

    def test_selection_order_and_repeat_filings(self):
        pool = {str(i): (i, "X", "") for i in range(200)}
        chosen = sample(pool)
        self.assertEqual(len(chosen), 120)
        self.assertEqual(chosen, sample(dict(reversed(list(pool.items())))))
        pool["repeat"] = next(iter(chosen.values()))
        self.assertIn("repeat", sample(pool))

    def test_universe_checks_cik_and_every_security_in_filing(self):
        with TemporaryDirectory() as temp:
            db, directory = Path(temp) / "test.db", Path(temp) / "directory.json"
            directory.write_text(json.dumps({"fields": ["cik", "name", "ticker", "exchange"],
                                             "data": [[1, "Example", "X", "NYSE"]]}))
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(SCHEMA)
                for key, cik in [("ok", "0001"), ("other", "2"), ("mixed", "1")]:
                    conn.execute("INSERT INTO historical_filings (accession, archive, filing_date, issuer_cik, issuer_name, ticker) VALUES (?, 'test', '2026-08-01', ?, 'Example', 'X')",
                                 (key, cik))
                    conn.execute("INSERT INTO historical_purchases VALUES (?, 'a', '2026-07-30', 'Common Stock', 1, 1)",
                                 (key,))
                conn.execute("INSERT INTO historical_purchases VALUES ('mixed','b','2026-07-30','Preferred',1,1)")
            self.assertEqual(universe(db, directory), {"ok": (1, "X", "Example")})

    def test_adjusted_closes_only(self):
        series = dict(meta=dict(symbol="A", currency="USD", exchangeTimezoneName="America/New_York"),
                      timestamp=[1780272000], indicators={"adjclose": [{}], "quote": [{"close": [1]}]})
        def parse():
            return parse_chart(json.dumps({"chart": {"result": [series]}}), "A")
        with self.assertRaises(NoSeries):
            parse()
        series["indicators"]["adjclose"][0]["adjclose"] = [2.1]
        self.assertEqual(parse()[0], {START: Decimal("2.1")})
        series["meta"]["currency"] = "GBP"
        with self.assertRaises(NoSeries):
            parse()
