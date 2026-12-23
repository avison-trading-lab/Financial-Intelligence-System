import csv
import sqlite3
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fis.backtest import assess, events
from fis.daily_index import download_indexes, export_index_audit, index_url
from fis.history import import_quarter
from test_history import KEY, PURCHASES, SUBMISSIONS

HEADER = b"CIK|Company Name|Form Type|Date Filed|File Name\r\n-----\r\n"
LINE = f"1|Example|4|20260105|edgar/data/1/{KEY}.txt\r\n".encode()
MODIFIED = "Tue, 06 Jan 2026 03:01:00 GMT"


class DailyIndexTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.db, self.prices = root / "history.sqlite3", root / "prices.csv"
        archive = root / "quarter.zip"
        with ZipFile(archive, "w") as output:
            output.writestr("SUBMISSION.tsv", SUBMISSIONS)
            output.writestr("NONDERIV_TRANS.tsv", PURCHASES)
        import_quarter(self.db, archive)
        self.prices.write_text("date,ticker,adjusted_close\n" + "".join(
            f"2026-01-0{day},{ticker},100\n" for day in range(5, 9) for ticker in ("SPY", "EXMP")
        ))

    def test_separate_timing_and_replay(self):
        def fetch(url):
            self.assertEqual(url, index_url(date(2026, 1, 5)))
            return HEADER + LINE + LINE, MODIFIED

        self.assertEqual(download_indexes(self.db, "2026Q1", fetch), (1, 1, 1, 1))
        self.assertEqual(download_indexes(self.db, "2026Q1", self.fail), (0, 1, 1, 1))
        args = self.db, self.prices, "SPY", 1
        results, audit = assess(*args, index_proxy=True)
        self.assertEqual(len(results), 1)
        self.assertIsNone(results[0].published_at)
        self.assertEqual(results[0].index_modified_at, "2026-01-06T03:01:00.000000+00:00")
        self.assertEqual(results[0].entry, date(2026, 1, 7))
        self.assertEqual(audit.unmatched_index, 0)
        self.assertEqual(list(events(self.db)), [(KEY, "EXMP", None)])
        self.assertEqual(assess(*args)[1].unknown_publication, 1)
        with self.assertRaises(ValueError):
            assess(*args, self.prices, index_proxy=True)

    def test_requires_matching_issuer_form_date_and_accession(self):
        invalid = (LINE.replace(b"1|Example", b"2|Example") + LINE.replace(b"|4|", b"|4/A|")
                   + LINE.replace(b"20260105", b"20260104") + LINE.replace(b"001.txt", b"002.txt"))
        result = download_indexes(self.db, "2026Q1", lambda url: (HEADER + invalid, MODIFIED))
        self.assertEqual(result, (1, 1, 0, 1))
        results, audit = assess(self.db, self.prices, "SPY", 1, index_proxy=True)
        self.assertEqual((results, audit.unmatched_index), ([], 1))

    def test_rejects_invalid_responses_before_caching(self):
        for body, stamp in [(b"<html>", MODIFIED), (HEADER + LINE, None),
                            (HEADER + LINE, "Sun, 04 Jan 2026 02:00:00 GMT")]:
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                download_indexes(self.db, "2026Q1", lambda url: (body, stamp))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM daily_indexes").fetchone()[0], 0)

    def test_offline_report_and_checksum(self):
        with self.assertRaisesRegex(ValueError, "Missing cached"):
            download_indexes(self.db, "2026Q1")
        download_indexes(self.db, "2026Q1", lambda url: (HEADER + LINE, MODIFIED))
        path = self.db.with_suffix(".csv")
        export_index_audit(self.db, "2026Q1", path)
        with path.open(encoding="utf-8-sig", newline="") as source:
            row, = csv.DictReader(source)
        self.assertEqual(row["accession"], KEY)
        self.assertEqual(row["index_last_modified_utc"], "2026-01-06T03:01:00+00:00")
        self.assertNotIn("published_at", row)
        with self.assertRaises(FileExistsError):
            export_index_audit(self.db, "2026Q1", path)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE daily_indexes SET sha256='wrong'")
        with self.assertRaisesRegex(ValueError, "checksum"):
            download_indexes(self.db, "2026Q1")
