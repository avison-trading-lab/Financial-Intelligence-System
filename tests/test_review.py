import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fis.edgar import OBSERVATIONS
from fis.form4 import ingest_form4
from fis.review import recent_transactions

FIXTURE = Path(__file__).parent / "fixtures" / "form4.xml"
SOURCE = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/form4.xml"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "fis.sqlite3"

    def test_reading_missing_database_does_not_create_it(self):
        with self.assertRaises(sqlite3.OperationalError):
            recent_transactions(self.database, 1)
        self.assertFalse(self.database.exists())

    def test_review_supports_importer_only_database_and_limits_rows(self):
        ingest_form4(self.database, FIXTURE, SOURCE)
        rows = recent_transactions(self.database, 1)
        self.assertEqual(len(rows), 1)
        self.assertIn("2026-01-05 | EXMP | Purchase (open-market or private) (P)", rows[0])
        self.assertIn("123.45 shares, 12.3450 per share", rows[0])
        self.assertIn("Imported ", rows[0])
        self.assertIn(SOURCE, rows[0])

    def test_review_shows_first_seen_for_collected_filing(self):
        accession, _, _ = ingest_form4(self.database, FIXTURE, SOURCE)
        with closing(sqlite3.connect(self.database)) as connection:
            connection.executescript(OBSERVATIONS)
            with connection:
                connection.execute(
                    "INSERT INTO edgar_observations VALUES (?, ?, ?)",
                    (accession, SOURCE, "2026-01-06T18:00:00.000000+00:00"),
                )
        rows = recent_transactions(self.database, 2)
        self.assertEqual(len(rows), 2)
        self.assertIn("First seen 2026-01-06T18:00:00.000000+00:00", rows[0])
        self.assertIn("Grant or award (A)", rows[1])
