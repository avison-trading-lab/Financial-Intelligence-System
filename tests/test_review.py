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

    def test_shortlist_filters_before_limit_and_links_to_filing_index(self):
        accession, _, _ = ingest_form4(self.database, FIXTURE, SOURCE)
        excluded_source = SOURCE.replace("000000000126000001", "000000000126000002")
        excluded, _, _ = ingest_form4(self.database, FIXTURE, excluded_source)
        index_url = SOURCE.replace("form4.xml", f"{accession}-index.htm")
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.executescript(OBSERVATIONS)
            connection.execute(
                "INSERT INTO edgar_observations VALUES (?, ?, ?)",
                (accession, index_url, "2026-01-06T18:00:00.000000+00:00"),
            )
            connection.execute(
                "UPDATE filings SET ingested_at = ? WHERE accession = ?",
                ("2026-01-07T18:00:00.000000+00:00", excluded),
            )
            connection.execute(
                "UPDATE transactions SET acquired_or_disposed = 'D' WHERE accession = ? AND row_number = 1",
                (excluded,),
            )
            connection.execute(
                "UPDATE transactions SET transaction_code = 'P' WHERE accession = ? AND row_number = 2",
                (excluded,),
            )

        self.assertIn(excluded, recent_transactions(self.database, 1)[0])
        rows = recent_transactions(self.database, 10, purchases_only=True)
        self.assertEqual(rows, recent_transactions(self.database, 1, purchases_only=True))
        self.assertEqual(len(rows), 1)
        self.assertIn("2026-01-05 | EXMP | Purchase (open-market or private) (P)", rows[0])
        self.assertIn("First seen 2026-01-06T18:00:00.000000+00:00", rows[0])
        self.assertIn("Reporting owners: Sample Owner, Joint Reporting Owner", rows[0])
        self.assertIn("Filing footnotes: F1", rows[0])
        self.assertIn(index_url, rows[0])
