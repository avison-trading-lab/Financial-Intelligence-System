import http.client
import sqlite3
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from fis.__main__ import positive_int
from fis.dashboard import DashboardServer
from fis.edgar import FEED_URLS, MAX_CONSECUTIVE_NETWORK_FAILURES, collect_form4
from fis.research import run_collection

from test_edgar import ARCHIVE, FIXTURE, feed

COUNT = 8


def accession(n):
    return f"0000000001-26-{n:06d}"


def index_url(n):
    return f"{ARCHIVE}/1/{accession(n).replace('-', '')}/{accession(n)}-index.htm"


def xml_url(n):
    return f"{ARCHIVE}/1/{accession(n).replace('-', '')}/ownership.xml"


class QueueTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / "fis.sqlite3"
        self.responses = {FEED_URLS[0]: feed(*(index_url(n) for n in range(1, COUNT + 1))), FEED_URLS[1]: feed()}
        for n in range(1, COUNT + 1):
            self.responses[index_url(n)] = f'<a href="{xml_url(n)}">XML</a>'.encode()
            self.responses[xml_url(n)] = FIXTURE.read_bytes()
        self.requests = []

    def fetch(self, url):
        self.requests.append(url)
        response = self.responses[url]
        if isinstance(response, BaseException):
            raise response
        return response

    def imported(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return [row[0] for row in connection.execute("SELECT accession FROM filings ORDER BY accession")]

    def test_no_limit_drains_every_pending_filing_oldest_first(self):
        self.assertEqual(collect_form4(self.database, None, self.fetch), (COUNT, COUNT, 0))
        self.assertEqual(self.imported(), [accession(n) for n in range(1, COUNT + 1)])
        self.assertEqual(collect_form4(self.database, None, self.fetch), (COUNT, 0, 0))  # nothing left

    def test_an_explicit_limit_still_bounds_the_run_and_the_rest_waits(self):
        self.assertEqual(collect_form4(self.database, 3, self.fetch), (COUNT, 3, 0))
        self.assertEqual(self.imported(), [accession(n) for n in (1, 2, 3)])
        self.assertEqual(collect_form4(self.database, None, self.fetch), (COUNT, COUNT - 3, 0))

    def test_stop_request_ends_the_run_between_filings_and_the_next_run_resumes(self):
        stop = lambda: len(self.imported()) >= 2
        self.assertEqual(collect_form4(self.database, None, self.fetch, stop), (COUNT, 2, 0))
        self.assertEqual(collect_form4(self.database, None, self.fetch), (COUNT, COUNT - 2, 0))

    def test_repeated_network_failures_end_the_run_instead_of_timing_out_on_every_filing(self):
        for n in range(1, COUNT + 1):
            self.responses[xml_url(n)] = URLError("offline")
        with self.assertLogs(level="ERROR"):
            result = collect_form4(self.database, None, self.fetch)
        self.assertEqual(result, (COUNT, 0, MAX_CONSECUTIVE_NETWORK_FAILURES))
        self.assertEqual(len([url for url in self.requests if url.endswith("ownership.xml")]),
                         MAX_CONSECUTIVE_NETWORK_FAILURES)

    def test_bad_filings_do_not_stop_the_drain_or_block_those_behind_them(self):
        for n in (1, 2, 3, 4, 5, 6):  # more than the network-failure limit, in a row, at the head of the queue
            self.responses[xml_url(n)] = b"<not-a-form-4/>" if n % 2 else HTTPError(xml_url(n), 404, "Not Found", {}, None)
        with self.assertLogs(level="ERROR"):
            self.assertEqual(collect_form4(self.database, None, self.fetch), (COUNT, 2, 6))
        self.assertEqual(self.imported(), [accession(7), accession(8)])

    def test_throttling_still_ends_the_run_immediately(self):
        self.responses[xml_url(2)] = HTTPError(xml_url(2), 429, "Too Many Requests", {}, None)
        with self.assertLogs(level="ERROR"):
            self.assertEqual(collect_form4(self.database, None, self.fetch), (COUNT, 1, 1))

    def test_an_interrupted_run_is_recorded_as_failed_not_left_running(self):
        self.responses[xml_url(2)] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            run_collection(self.database, None, self.fetch)
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT status, error FROM collection_runs").fetchall(),
                             [("failed", "KeyboardInterrupt")])

    def test_feeds_request_the_largest_page(self):
        self.assertTrue(all("count=100&" in url for url in FEED_URLS))

    def test_cli_limit_must_be_a_positive_whole_number(self):
        self.assertEqual(positive_int("25"), 25)
        for bad in ("0", "-1"):
            with self.assertRaises(Exception):
                positive_int(bad)


class DashboardCollectTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "fis.sqlite3"
        (Path(directory.name) / "sec-contact.txt").write_text("research@example.com\n")
        self.responses = {FEED_URLS[0]: feed(*(index_url(n) for n in range(1, COUNT + 1))), FEED_URLS[1]: feed()}
        for n in range(1, COUNT + 1):
            self.responses[index_url(n)] = f'<a href="{xml_url(n)}">XML</a>'.encode()
            self.responses[xml_url(n)] = FIXTURE.read_bytes()
        self.server = DashboardServer(self.database, 0, fetch_factory=lambda contact: self.responses.__getitem__)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, limit):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        body = urlencode({"token": self.server.token, "limit": limit})
        connection.request("POST", "/collect", body, {
            "Content-Type": "application/x-www-form-urlencoded", "Host": self.server.host})
        status = connection.getresponse().status
        connection.close()
        return status

    def wait_until_idle(self):
        deadline = time.monotonic() + 10
        while self.server.collecting.locked() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.server.collecting.locked())

    def count(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute("SELECT COUNT(*) FROM filings").fetchone()[0]

    def test_all_queued_imports_the_whole_queue_and_a_number_stays_a_batch(self):
        self.assertEqual(self.post("2"), 303)
        self.wait_until_idle()
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.post("all"), 303)
        self.wait_until_idle()
        self.assertEqual(self.count(), COUNT)

    def test_rejects_other_batch_sizes(self):
        for bad in ("0", "11", "", "many"):
            with self.subTest(limit=bad):
                self.assertEqual(self.post(bad), 400)
        self.assertFalse(self.server.collecting.locked())


if __name__ == "__main__":
    unittest.main()
