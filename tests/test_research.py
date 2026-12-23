import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from fis.charts import purchase_charts
from fis.form4 import ingest_form4
from fis.research import Filters, dashboard_data, run_collection, save_review

from test_edgar import ACCESSION, FEED_URLS, FIXTURE, INDEX, RAW_XML, feed


class ResearchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "fis.sqlite3"
        self.responses = {
            FEED_URLS[0]: feed(INDEX),
            FEED_URLS[1]: feed(),
            INDEX: f'<a href="{RAW_XML}">XML</a>'.encode(),
            RAW_XML: FIXTURE.read_bytes(),
        }

    def dashboard(self, filters=Filters()):
        return dashboard_data(self.database, filters, page_size=20, page=1)

    def test_collection_runs_survive_restarts_and_record_failures(self):
        self.assertEqual(run_collection(self.database, 3, self.responses.__getitem__), (1, 1, 0))
        self.assertEqual(run_collection(self.database, 3, self.responses.__getitem__), (1, 0, 0))

        def offline(_):
            raise OSError("Fixture unavailable")

        with self.assertRaises(OSError):
            run_collection(self.database, 3, offline)

        counts, runs, *_ = self.dashboard()
        self.assertEqual((counts["imported"], counts["queued"], counts["pending"]), (1, 0, 1))
        self.assertEqual([row["status"] for row in runs], ["failed", "complete", "complete"])
        self.assertEqual(runs[0]["error"], "Fixture unavailable")
        self.assertEqual([row["imported"] for row in runs[1:]], [0, 1])

    def test_review_persists_and_filters_exact_value(self):
        run_collection(self.database, 3, self.responses.__getitem__)
        with self.assertRaises(ValueError):
            save_review(self.database, ACCESSION, 2, "watch")
        save_review(self.database, ACCESSION, 1, "watch")
        self.assertEqual(self.dashboard()[3], 0)
        data = self.dashboard(Filters("EXMP", "watch", "1523.99025"))
        self.assertEqual(data[3], 1)
        self.assertEqual(data[2][0][0]["source_url"], INDEX)
        self.assertEqual(self.dashboard(Filters("EXMP", "watch", "1523.99026"))[3], 0)
        self.assertEqual(self.dashboard(Filters("OTHER", "all"))[3], 0)
        save_review(self.database, ACCESSION, 1, "pending")
        self.assertEqual(self.dashboard()[3], 1)

    def test_charts_use_filtered_rows_from_every_page(self):
        run_collection(self.database, 3, self.responses.__getitem__)
        source = RAW_XML.replace("000000000126000001", "000000000126000002")
        second, _, _ = ingest_form4(self.database, FIXTURE, source)
        data = dashboard_data(self.database, Filters(), page_size=1, page=1)
        self.assertEqual(len(data[2]), 1)
        self.assertEqual(data[-1].activity[-1], (date(2026, 1, 5), 2))
        self.assertEqual(data[-1].issuers, [("EXMP", "Example Issuer", 2)])
        save_review(self.database, second, 1, "dismissed")
        self.assertEqual(self.dashboard()[-1].activity[-1][1], 1)

    def test_chart_series_counts_rows_filings_and_observed_dates_separately(self):
        row = {
            "issuer_cik": "1", "accession": ACCESSION, "ticker": "EXMP", "issuer_name": "Example Issuer",
            "transaction_date": "2026-01-01", "first_seen_at": "2026-01-01T23:30:00-01:00",
        }
        rows = [
            row,
            {**row, "first_seen_at": "2026-01-01T10:00:00+00:00"},
            {**row, "transaction_date": "2026-01-04", "first_seen_at": None},
            {**row, "transaction_date": "2026-01-04", "first_seen_at": "2026-01-03T10:00:00+00:00"},
            {**row, "issuer_cik": "2", "ticker": None, "issuer_name": "Second Issuer",
             "accession": "second", "transaction_date": "unknown"},
        ]
        charts = purchase_charts(rows)
        self.assertEqual(charts.activity[-4:], [
            (date(2026, 1, 1), 2), (date(2026, 1, 2), 0), (date(2026, 1, 3), 0), (date(2026, 1, 4), 2),
        ])
        self.assertEqual(charts.issuers, [("", "Second Issuer", 1), ("EXMP", "Example Issuer", 1)])
        self.assertEqual(charts.lag_counts, (1, 1, 0, 0))
