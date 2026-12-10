import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError

from fis.edgar import FEED_URLS, ORIGIN, collect_form4, ownership_xml_url

ACCESSION = "0000000001-26-000001"
ARCHIVE = f"{ORIGIN}/Archives/edgar/data"
INDEX = f"{ARCHIVE}/2/000000000126000001/{ACCESSION}-index.htm"
DUPLICATE = f"{ARCHIVE}/1/000000000126000001/{ACCESSION}-index.htm"
RAW_XML = f"{ARCHIVE}/1/000000000126000001/ownership.xml"
FIXTURE = Path(__file__).parent / "fixtures" / "form4.xml"


def feed(*urls):
    entries = "".join(
        f'<entry><category term="4"/><link href="{url}"/></entry>' for url in urls
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


class EdgarCollectorTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "fis.sqlite3"
        self.responses = {
            FEED_URLS[0]: feed(INDEX, DUPLICATE),
            FEED_URLS[1]: feed(),
            INDEX: (
                f'<a href="{RAW_XML.replace("ownership.xml", "xslF345X06/ownership.xml")}">Rendered</a>'
                f'<a href="{RAW_XML}">XML</a>'
            ).encode(),
            RAW_XML: FIXTURE.read_bytes(),
        }
        self.requests = []

    def fetch(self, url):
        self.requests.append(url)
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response

    def query(self, sql):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(sql).fetchall()

    def test_deduplicates_feed_and_resolves_raw_xml_under_another_cik(self):
        self.assertEqual(collect_form4(self.database, 3, self.fetch), (1, 1, 0))
        self.assertEqual(self.requests, [*FEED_URLS, INDEX, RAW_XML])
        self.assertEqual(
            self.query("SELECT source_url, published_at FROM filings"), [(RAW_XML, None)]
        )
        first_observation = self.query("SELECT index_url, first_seen_at FROM edgar_observations")
        self.assertEqual(first_observation[0][0], INDEX)
        self.assertTrue(first_observation[0][1].endswith("+00:00"))

        self.requests.clear()
        self.assertEqual(collect_form4(self.database, 3, self.fetch), (1, 0, 0))
        self.assertEqual(self.requests, list(FEED_URLS))
        self.assertEqual(
            self.query("SELECT index_url, first_seen_at FROM edgar_observations"), first_observation
        )

    def test_retries_a_pending_filing_after_it_drops_out_of_the_feed(self):
        self.responses[RAW_XML] = HTTPError(RAW_XML, 403, "Forbidden", {}, None)
        with self.assertLogs(level="ERROR"):
            self.assertEqual(collect_form4(self.database, 1, self.fetch), (1, 0, 1))
        first_observation = self.query("SELECT first_seen_at FROM edgar_observations")
        self.responses[FEED_URLS[0]] = feed()
        self.responses[RAW_XML] = FIXTURE.read_bytes()

        self.assertEqual(collect_form4(self.database, 1, self.fetch), (0, 1, 0))
        self.assertEqual(self.query("SELECT first_seen_at FROM edgar_observations"), first_observation)
        self.assertEqual(self.query("SELECT COUNT(*) FROM filings"), [(1,)])

    def test_rejects_a_document_from_another_host_or_accession(self):
        unrelated = RAW_XML.replace("www.sec.gov", "www-sec-gov").replace(
            "000000000126000001", "000000000126000002"
        )
        wrong_host = RAW_XML.replace("www.sec.gov", "www-sec-gov")
        wrong_accession = RAW_XML.replace("000000000126000001", "000000000126000002")
        for url in (unrelated, wrong_host, wrong_accession):
            with self.subTest(url=url):
                with self.assertRaisesRegex(ValueError, "0 raw XML candidates"):
                    ownership_xml_url(f'<a href="{url}">XML</a>'.encode(), INDEX, ACCESSION)


if __name__ == "__main__":
    unittest.main()
