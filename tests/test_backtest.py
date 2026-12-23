import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from fis.backtest import assess, evaluate
from fis.form4 import ingest_form4
from test_edgar import FIXTURE, RAW_XML


class BacktestTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.database, self.prices = root / "fis.sqlite3", root / "prices.csv"
        self.prices.write_text(
            "date,ticker,adjusted_close\n"
            "2026-01-05,EXMP,40\n2026-01-05,SPY,100\n"
            "2026-01-06,EXMP,100\n2026-01-06,SPY,100\n"
            "2026-01-07,EXMP,110\n2026-01-07,SPY,105\n",
            encoding="utf-8",
        )

    def test_backtest_uses_prices_strictly_after_verified_publication(self):
        ingest_form4(self.database, FIXTURE, RAW_XML, "2026-01-05T13:00:00+00:00", "Fixture observation")
        ingest_form4(self.database, FIXTURE, RAW_XML.replace("000000000126000001", "000000000126000002"))
        trades, unknown, missing = evaluate(self.database, self.prices, "SPY", 1)
        self.assertEqual((len(trades), unknown, missing), (1, 1, 0))
        self.assertEqual((trades[0].entry, trades[0].exit), (date(2026, 1, 6), date(2026, 1, 7)))
        self.assertEqual(trades[0].stock_return - trades[0].benchmark_return, Decimal("0.05"))
        self.assertEqual(evaluate(self.database, self.prices, "SPY", 2), ([], 1, 1))

    def test_external_evidence_cannot_override_existing_time(self):
        key, *_ = ingest_form4(self.database, FIXTURE, RAW_XML, "2026-01-05T13:00:00Z", "Original")
        evidence = self.prices.with_name("evidence.csv")
        evidence.write_text("accession,published_at,publication_evidence\n"
                            f"{key},2026-01-05T14:00:00Z,Conflicting record\n")
        with self.assertRaisesRegex(ValueError, "Conflicting publication"):
            assess(self.database, self.prices, "SPY", 1, evidence)
        self.assertEqual(len(evaluate(self.database, self.prices, "SPY", 1)[0]), 1)
