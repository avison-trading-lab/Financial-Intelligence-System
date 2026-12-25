import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fis.form4 import ingest_form4

FIXTURE = Path(__file__).parent / "fixtures" / "form4.xml"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/1"
ORIGINAL = f"{ARCHIVE}/000000000126000001/form4.xml"
AMENDMENT = f"{ARCHIVE}/000000000126000002/form4a.xml"


class Form4ImportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workdir = Path(directory.name)
        self.database = self.workdir / "fis.sqlite3"

    def query(self, sql):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(sql).fetchall()

    def test_stores_original_xml_source_owners_and_transaction_fields(self):
        self.assertEqual(
            ingest_form4(self.database, FIXTURE, ORIGINAL),
            ("0000000001-26-000001", True, 2),
        )
        self.assertEqual(
            self.query("SELECT source_url, issuer_cik, ticker, raw_xml, published_at FROM filings"),
            [(ORIGINAL, "0000000001", "EXMP", FIXTURE.read_bytes(), None)],
        )
        self.assertEqual(
            self.query("SELECT cik, name FROM reporting_owners ORDER BY owner_number"),
            [("0000000002", "Sample Owner"), ("0000000003", "Joint Reporting Owner")],
        )
        self.assertEqual(
            self.query("""
                SELECT security_kind, transaction_date, transaction_code, acquired_or_disposed,
                    shares, price_per_share, underlying_security_title, footnote_ids
                FROM transactions ORDER BY row_number
            """),
            [
                ("nonDerivative", "2026-01-05", "P", "A", "123.45", "12.3450", None, "F1"),
                ("derivative", "2026-01-05", "A", "A", "10", None, "Common Stock", ""),
            ],
        )

    def test_footnote_reference_without_id_is_rejected_as_a_value_error(self):
        # The collector only catches ValueError, so a KeyError here would abort a whole batch.
        broken = self.workdir / "broken.xml"
        broken.write_bytes(FIXTURE.read_bytes().replace(b'<footnoteId id="F1"/>', b"<footnoteId/>"))
        with self.assertRaisesRegex(ValueError, "footnote reference has no id"):
            ingest_form4(self.database, broken, ORIGINAL)
        self.assertFalse(self.database.exists() and self.query("SELECT 1 FROM filings"))

    def test_reimport_does_not_duplicate_rows_or_change_ingestion_time(self):
        ingest_form4(self.database, FIXTURE, ORIGINAL)
        first_import = self.query("SELECT ingested_at FROM filings")
        self.assertEqual(
            ingest_form4(self.database, FIXTURE, ORIGINAL),
            ("0000000001-26-000001", False, 2),
        )
        self.assertEqual(self.query("SELECT ingested_at FROM filings"), first_import)
        self.assertEqual(self.query("SELECT COUNT(*) FROM reporting_owners"), [(2,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM transactions"), [(2,)])

    def test_preserves_the_original_when_importing_an_amendment(self):
        ingest_form4(self.database, FIXTURE, ORIGINAL)
        amendment = self.workdir / "amendment.xml"
        amendment.write_text(
            FIXTURE.read_text(encoding="utf-8").replace(
                "<documentType>4</documentType>",
                "<documentType>4/A</documentType>"
                "<dateOfOriginalSubmission>2026-01-06</dateOfOriginalSubmission>",
            ).replace("123.45", "124.45"),
            encoding="utf-8",
        )
        ingest_form4(self.database, amendment, AMENDMENT)
        self.assertEqual(
            self.query("""
                SELECT form_type, original_submission_date, shares
                FROM filings JOIN transactions USING (accession)
                WHERE row_number = 1 ORDER BY accession
            """),
            [("4", None, "123.45"), ("4/A", "2026-01-06", "124.45")],
        )

    def test_rejects_changed_xml_for_an_existing_accession(self):
        ingest_form4(self.database, FIXTURE, ORIGINAL)
        changed = self.workdir / "changed.xml"
        changed.write_bytes(FIXTURE.read_bytes().replace(b"123.45", b"124.45"))
        with self.assertRaisesRegex(ValueError, "different XML"):
            ingest_form4(self.database, changed, ORIGINAL)
        self.assertEqual(self.query("SELECT raw_xml FROM filings"), [(FIXTURE.read_bytes(),)])

    def test_accepts_verified_publication_time_later_and_converts_to_utc(self):
        ingest_form4(self.database, FIXTURE, ORIGINAL)
        ingest_form4(self.database, FIXTURE, ORIGINAL, "2026-01-06T15:00:00-05:00", "Fixture observation")
        self.assertEqual(
            self.query("SELECT published_at, publication_evidence FROM filings"),
            [("2026-01-06T20:00:00.000000+00:00", "Fixture observation")],
        )
        with self.assertRaisesRegex(ValueError, "different publication time"):
            ingest_form4(self.database, FIXTURE, ORIGINAL, "2026-01-06T20:01:00Z", "Other observation")

    def test_requires_publication_evidence_and_timezone(self):
        with self.assertRaisesRegex(ValueError, "provided together"):
            ingest_form4(self.database, FIXTURE, ORIGINAL, "2026-01-06T15:00:00Z")
        with self.assertRaisesRegex(ValueError, "explicit UTC offset"):
            ingest_form4(self.database, FIXTURE, ORIGINAL, "2026-01-06T15:00:00", "Fixture observation")
        self.assertFalse(self.database.exists())

    def test_cli_reports_failed_import_and_leaves_storage_untouched(self):
        invalid = self.workdir / "invalid.xml"
        invalid.write_text("<broken", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "fis", "ingest-form4", str(invalid), "--source-url", ORIGINAL,
             "--db", str(self.database)],
            cwd=FIXTURE.parents[2],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Form 4 import failed", result.stderr)
        self.assertFalse(self.database.exists())


if __name__ == "__main__":
    unittest.main()
