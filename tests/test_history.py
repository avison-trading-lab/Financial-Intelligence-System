import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fis.backtest import assess, events
from fis.history import import_quarter
from fis.research import initialize


SUBMISSIONS = """ACCESSION_NUMBER\tDOCUMENT_TYPE\tFILING_DATE\tISSUERCIK\tISSUERNAME\tISSUERTRADINGSYMBOL
0000000001-26-000001\t4\t05-JAN-2026\t0000000001\tExample\tEXMP
0000000001-26-000002\t4/A\t06-JAN-2026\t0000000001\tExample\tEXMP
0000000001-26-000003\t4\t06-JAN-2026\t0000000001\tExample\tEXMP
"""
PURCHASES = """ACCESSION_NUMBER\tNONDERIV_TRANS_SK\tTRANS_CODE\tTRANS_ACQUIRED_DISP_CD\tTRANS_DATE\tSECURITY_TITLE\tTRANS_SHARES\tTRANS_PRICEPERSHARE
0000000001-26-000001\t1\tP\tA\t02-JAN-2026\tStock\t123.45\t12.3400
0000000001-26-000001\t2\tP\tA\t05-JAN-2026\tStock\t23\t12
0000000001-26-000002\t3\tP\tA\t02-JAN-2026\tStock\t124\t12
0000000001-26-000003\t4\tP\tD\t02-JAN-2026\tStock\t124\t12
0000000001-26-000003\t5\tA\tA\t02-JAN-2026\tStock\t124\t12
"""
HEADER = "accession,published_at,publication_evidence\n"
KEY = "0000000001-26-000001"


class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.db = root / "history.sqlite3"
        self.path = root / "quarter.zip"
        self.evidence = root / "evidence.csv"
        self.prices = root / "prices.csv"
        self.archive(PURCHASES)

    def archive(self, rows):
        with ZipFile(self.path, "w") as archive:
            archive.writestr("SUBMISSION.tsv", SUBMISSIONS)
            archive.writestr("NONDERIV_TRANS.tsv", rows)

    def test_repeatable_archive_and_no_inferred_publication(self):
        self.assertEqual(import_quarter(self.db, self.path), (2, 2))
        self.assertIsNone(import_quarter(self.db, self.path))
        self.assertEqual(list(events(self.db)), [(KEY, "EXMP", None)])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT price_per_share FROM historical_purchases WHERE transaction_id='1'")
                             .fetchone(), ("12.3400",))
        with self.assertRaisesRegex(sqlite3.OperationalError, "separate"):
            initialize(self.db)
        desk = self.db.with_name("desk.sqlite3")
        initialize(desk)
        with self.assertRaisesRegex(ValueError, "separate"):
            import_quarter(desk, self.path)

    def test_invalid_batch_rolls_back(self):
        self.archive(PURCHASES.replace("02-JAN", "32-JAN"))
        with self.assertRaises(ValueError):
            import_quarter(self.db, self.path)
        with closing(sqlite3.connect(self.db)) as db:
            for table in ("archives", "historical_filings", "historical_purchases"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.archive(PURCHASES)
        self.assertEqual(import_quarter(self.db, self.path), (2, 2))

    def test_evidence_and_calendar_bounds(self):
        import_quarter(self.db, self.path)
        self.evidence.write_text(HEADER + KEY + ",2026-01-05T23:30:00-05:00,fixture log\n")
        header = "date,ticker,adjusted_close\n"
        prices = "2026-01-07,SPY,100\n2026-01-08,SPY,102\n2026-01-07,EXMP,10\n"
        self.prices.write_text(header + prices + "2026-01-08,EXMP,11\n")
        args = self.db, self.prices, "SPY", 1
        trades, audit = assess(*args)
        self.assertEqual((trades, audit.unknown_publication, audit.ticker_matches), ([], 1, 1))
        trades, audit = assess(*args, self.evidence)
        self.assertEqual((trades, audit.outside_calendar), ([], 1))
        prices = header + "2026-01-06,SPY,99\n" + prices
        self.prices.write_text(prices)
        trades, audit = assess(*args, self.evidence)
        self.assertEqual((trades, audit.missing_close), ([], 1))
        self.prices.write_text(prices + "2026-01-08,EXMP,11\n")
        trades, audit = assess(*args, self.evidence)
        self.assertEqual(len(trades), 1)
        self.assertEqual(str(trades[0].entry), "2026-01-07")
        self.assertEqual(list(events(self.db)), [(KEY, "EXMP", None)])

    def test_reject_bad_evidence(self):
        import_quarter(self.db, self.path)
        valid = KEY + ",2026-01-06T01:00:00Z,fixture\n"
        for data in (valid * 2, valid.replace(KEY, "other"), valid.replace("fixture", " "),
                     valid.replace("Z", ""), valid.replace("01-06", "01-04")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.evidence.write_text(HEADER + data)
                list(events(self.db, self.evidence))
