import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fis.dashboard_page import candidate_row
from fis.form4 import backfill_details, ingest_form4
from fis.research import Filters, dashboard_data, initialize
from fis.review import holdings_note, recent_transactions

FIXTURES = Path(__file__).parent / "fixtures"
ROLES = FIXTURES / "form4_roles.xml"
PLAIN = FIXTURES / "form4.xml"
SOURCE = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/form4.xml"

# The desk schema as shipped before roles, 10b5-1 and holdings were stored.
LEGACY_SCHEMA = """
CREATE TABLE filings (
    accession TEXT PRIMARY KEY, source_url TEXT NOT NULL, form_type TEXT NOT NULL, issuer_cik TEXT NOT NULL,
    issuer_name TEXT, ticker TEXT, period_of_report TEXT, original_submission_date TEXT, published_at TEXT,
    publication_evidence TEXT, ingested_at TEXT NOT NULL, raw_xml BLOB NOT NULL);
CREATE TABLE reporting_owners (
    accession TEXT NOT NULL, owner_number INTEGER NOT NULL, cik TEXT NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY (accession, owner_number));
CREATE TABLE transactions (
    accession TEXT NOT NULL, row_number INTEGER NOT NULL, security_kind TEXT NOT NULL, security_title TEXT,
    transaction_date TEXT, deemed_execution_date TEXT, transaction_code TEXT, acquired_or_disposed TEXT,
    shares TEXT, price_per_share TEXT, underlying_security_title TEXT, footnote_ids TEXT NOT NULL,
    PRIMARY KEY (accession, row_number));
"""


class InsiderFieldTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workdir = Path(directory.name)
        self.database = self.workdir / "fis.sqlite3"

    def query(self, sql):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(sql).fetchall()

    def legacy_desk(self):
        """A desk created before the new columns, holding the roles fixture's filing."""
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.executescript(LEGACY_SCHEMA)
            connection.execute(
                "INSERT INTO filings VALUES ('0000000001-26-000001', ?, '4', '0000000001', 'Example Issuer', "
                "'EXMP', '2026-01-05', NULL, NULL, NULL, '2026-01-06T00:00:00+00:00', ?)",
                (SOURCE, ROLES.read_bytes()),
            )
            connection.executemany("INSERT INTO reporting_owners VALUES ('0000000001-26-000001', ?, ?, ?)",
                                   [(1, "0000000002", "Sample Owner"), (2, "0000000003", "Example Fund LP")])
            connection.executemany(
                "INSERT INTO transactions VALUES ('0000000001-26-000001', ?, 'nonDerivative', 'Common Stock', "
                "'2026-01-05', NULL, 'P', 'A', ?, ?, NULL, '')",
                [(1, "123.45", "12.3450"), (2, "100", "12.35")])

    def test_import_stores_roles_plan_flag_and_holdings(self):
        ingest_form4(self.database, ROLES, SOURCE)
        self.assertEqual(
            self.query("""SELECT is_director, is_officer, is_ten_percent_owner, is_other, officer_title, other_text
                          FROM reporting_owners ORDER BY owner_number"""),
            [(1, 1, 0, None, "Chief Executive Officer", None), (0, 0, 1, 0, None, None)],
        )
        self.assertEqual(self.query("SELECT aff_10b5_1 FROM filings"), [(1,)])
        self.assertEqual(
            self.query("SELECT shares_owned_following, direct_or_indirect, nature_of_ownership FROM transactions ORDER BY row_number"),
            [("1123.45", "D", None), ("100", "I", "By Spouse")],
        )

    def test_filings_without_the_new_items_store_nulls(self):
        ingest_form4(self.database, PLAIN, SOURCE)
        self.assertEqual(self.query("SELECT aff_10b5_1 FROM filings"), [(None,)])
        self.assertEqual(self.query("SELECT is_officer, officer_title FROM reporting_owners"), [(None, None)] * 2)
        self.assertEqual(self.query("SELECT shares_owned_following FROM transactions"), [(None,)] * 2)

    def test_existing_desk_is_migrated_in_place_and_backfilled_from_raw_xml(self):
        self.legacy_desk()
        initialize(self.database)  # what the dashboard does on start
        self.assertEqual(self.query("SELECT COUNT(*) FROM transactions"), [(2,)])
        self.assertEqual(self.query("SELECT aff_10b5_1 FROM filings"), [(None,)])

        self.assertEqual(backfill_details(self.database), (1, 5))
        self.assertEqual(self.query("SELECT aff_10b5_1 FROM filings"), [(1,)])
        self.assertEqual(self.query("SELECT is_ten_percent_owner FROM reporting_owners ORDER BY owner_number"), [(0,), (1,)])
        self.assertEqual(self.query("SELECT direct_or_indirect FROM transactions ORDER BY row_number"), [("D",), ("I",)])
        self.assertEqual(backfill_details(self.database), (1, 0))  # repeating changes nothing

    def test_shortlist_cli_works_on_an_unmigrated_desk_without_modifying_it(self):
        self.legacy_desk()
        before = self.database.read_bytes()
        rows = recent_transactions(self.database, 5, purchases_only=True)
        self.assertEqual(len(rows), 2)
        self.assertIn("Reporting owners: Sample Owner, Example Fund LP", rows[0] + rows[1])
        self.assertIn("Rule 10b5-1 plan: not reported", rows[0])
        self.assertNotIn("Position:", rows[0])
        self.assertEqual(self.database.read_bytes(), before)

    def test_shortlist_shows_roles_plan_and_position_change(self):
        ingest_form4(self.database, ROLES, SOURCE)
        text = "\n".join(recent_transactions(self.database, 5, purchases_only=True))
        self.assertIn("Reporting owners: Sample Owner (Chief Executive Officer / Director), Example Fund LP (10% owner)", text)
        self.assertIn("Rule 10b5-1 plan: yes", text)
        self.assertIn("Position: 1123.45 shares held after (direct), adds 12.3% to the prior holding", text)
        self.assertIn("Position: 100 shares held after (indirect, By Spouse), new position", text)

    def test_dashboard_row_shows_the_same_facts_and_escapes_titles(self):
        ingest_form4(self.database, ROLES, SOURCE)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("UPDATE reporting_owners SET officer_title = '<b>CFO</b>' WHERE owner_number = 1")
        initialize(self.database)
        _, _, matches, *_ = dashboard_data(self.database, Filters("EXMP", "all", ""), page_size=20, page=1)
        html = candidate_row(matches[0][0], matches[0][1], "token", "/review")
        self.assertIn("Rule 10b5-1 plan: yes", html)
        self.assertIn("adds 12.3% to the prior holding", html)
        self.assertIn("&lt;b&gt;CFO&lt;/b&gt;", html)
        self.assertNotIn("<b>CFO</b>", html)

    def test_holdings_note_edge_cases(self):
        self.assertIsNone(holdings_note("10", None))
        self.assertIsNone(holdings_note("10", "not a number"))
        # Following holding smaller than the purchase is inconsistent, so no percentage is claimed.
        self.assertEqual(holdings_note("10", "5"), "5 shares held after")
        self.assertEqual(holdings_note("50", "150", "D"), "150 shares held after (direct), adds 50.0% to the prior holding")

    def test_backfill_command_reports_and_rejects_a_missing_database(self):
        ingest_form4(self.database, ROLES, SOURCE)
        run = lambda db: subprocess.run([sys.executable, "-m", "fis", "backfill-form4", "--db", str(db)],
                                        capture_output=True, text=True, cwd=Path(__file__).parent.parent)
        done = run(self.database)
        self.assertEqual((done.returncode, done.stdout), (0, "Read 1 stored filings and updated 0 rows.\n"))
        missing = run(self.workdir / "nope.sqlite3")
        self.assertEqual(missing.returncode, 1)
        self.assertFalse((self.workdir / "nope.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
