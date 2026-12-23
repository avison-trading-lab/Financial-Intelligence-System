"""The journal is a browser-only page served by the local desk."""
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

from fis.dashboard import DashboardServer


class JournalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = DashboardServer(Path(folder.name) / "test.sqlite", 0)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def fetch(self, path, headers=None):
        conn = HTTPConnection(self.server.host, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.headers, response.read()

    def test_separate_page(self):
        status, headers, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn(b'href="/journal"', body)
        self.assertNotIn("script-src", headers["Content-Security-Policy"])
        for path, mime in [("/journal", "text/html"), ("/journal.js", "text/javascript"),
                           ("/journal.css", "text/css")]:
            status, headers, content = self.fetch(path)
            self.assertEqual(status, 200)
            self.assertTrue(content)
            self.assertEqual(headers.get_content_type(), mime)
            self.assertIn("connect-src 'none'", headers["Content-Security-Policy"])

    def test_allowlist(self):
        self.assertEqual(self.fetch("/journal", {"Host": "example.org"})[0], 403)
        self.assertEqual(self.fetch("/journal/../dashboard.py")[0], 404)
