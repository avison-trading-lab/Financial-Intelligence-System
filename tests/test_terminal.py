import tempfile
import unittest
from pathlib import Path

from fis.form4 import ingest_form4
from fis.research import initialize, save_review
from fis.terminal import render_terminal, snapshot
from test_edgar import ACCESSION, FIXTURE, RAW_XML


class TerminalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / 'test.sqlite'
        initialize(self.db)

    def test_empty(self):
        page = render_terminal(self.db, False)
        self.assertIn('No qualifying purchases', page)
        self.assertIn('No runs recorded', page)
        self.assertNotIn('<progress', page)

    def test_publication_status_and_optional_funnel(self):
        ingest_form4(self.db, FIXTURE, RAW_XML)
        page = render_terminal(self.db, False)
        self.assertLess(page.index('Research queue'), page.index('<details>'))
        self.assertIn('0 / 1', page)
        self.assertIn('Backtest blocked', page)
        self.assertIn('Unknown', page)
        ingest_form4(self.db, FIXTURE, RAW_XML, '2026-01-06T12:00:00Z', 'Fixture log')
        page = render_terminal(self.db, False)
        self.assertIn('1 / 1', page)
        self.assertIn('2026-01-06 12:00 UTC', page)
        self.assertNotIn('Backtest blocked', page)

    def test_funnel_tracks_review_changes(self):
        ingest_form4(self.db, FIXTURE, RAW_XML)
        for status, reviewed, watching in [('watch', 1, 1), ('dismissed', 1, 0), ('pending', 0, 0)]:
            save_review(self.db, ACCESSION, 1, status)
            totals, codes, rows, _ = snapshot(self.db)
            self.assertEqual(totals['transactions'], sum(row['n'] for row in codes))
            self.assertEqual(totals['filings'], 1)
            self.assertEqual(totals['candidates'], 1)
            self.assertEqual(totals['reviewed'], reviewed)
            self.assertEqual(totals['watching'], watching)
            self.assertEqual(rows[0]['status'], status)
            self.assertIn('ticker=EXMP&amp;status=all', render_terminal(self.db, True))
