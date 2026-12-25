"""Discover SEC Form 4 filings and import a bounded batch."""

import logging
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .form4 import filing_accession, ingest_form4, initialize_desk

ORIGIN = "https://www.sec.gov"
# 100 is the largest page the current-filings feed offers. Ten per poll missed most filings in busy periods.
FEED_URLS = tuple(
    f"{ORIGIN}/cgi-bin/browse-edgar?action=getcurrent&count=100&output=atom"
    f"&owner=include&start=0&type={form}"
    for form in ("4", "4%2FA")
)
ATOM = "{http://www.w3.org/2005/Atom}"
INDEX_SUFFIX = re.compile(r"-index\.html?$", re.IGNORECASE)
HREF = re.compile(r"""\bhref\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
OBSERVATIONS = """
CREATE TABLE IF NOT EXISTS edgar_observations (
    accession TEXT PRIMARY KEY,
    index_url TEXT NOT NULL,
    first_seen_at TEXT NOT NULL
);
"""


# Consecutive network failures (timeouts, refused connections, HTTP 5xx) that end a run. Draining a long
# queue while offline would otherwise spend a full timeout on every pending filing.
MAX_CONSECUTIVE_NETWORK_FAILURES = 5


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def edgar_resource(contact: str) -> Callable[[str], tuple[bytes, str | None]]:
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", contact):
        raise ValueError("set FIS_SEC_CONTACT to the email address for SEC requests")

    opener = build_opener(RejectRedirects())

    def fetch(url: str) -> tuple[bytes, str | None]:
        sleep(0.25)
        request = Request(url, headers={"User-Agent": f"Avison Trading Lab FIS {contact}"})
        with opener.open(request, timeout=15) as response:
            return response.read(), response.headers.get("Last-Modified")

    return fetch


def edgar_fetch(contact: str) -> Callable[[str], bytes]:
    resource = edgar_resource(contact)
    return lambda url: resource(url)[0]


def feed_entries(content: bytes):
    root = ET.fromstring(content)
    if root.tag != f"{ATOM}feed":
        raise ValueError("expected an EDGAR Atom feed")
    for entry in root.findall(f"{ATOM}entry"):
        form = entry.find(f"{ATOM}category")
        if form is None or form.get("term") not in {"4", "4/A"}:
            continue
        link = entry.find(f"{ATOM}link")
        index_url = link.get("href", "") if link is not None else ""
        accession = filing_accession(index_url)
        if not INDEX_SUFFIX.search(index_url):
            raise ValueError(f"EDGAR feed entry {accession} has no filing index URL")
        yield accession, index_url


def ownership_xml_url(content: bytes, index_url: str, accession: str) -> str:
    expected_path = re.compile(
        rf"{re.escape(ORIGIN)}/Archives/edgar/data/[0-9]+/{accession.replace('-', '')}/[A-Za-z0-9_.-]+\.xml",
        re.IGNORECASE,
    )
    links = {urljoin(index_url, href) for href in HREF.findall(content.decode("utf-8", errors="replace"))}
    candidates = {link for link in links if expected_path.fullmatch(link)}
    if len(candidates) != 1:
        raise ValueError(f"filing index {accession} has {len(candidates)} raw XML candidates")
    return candidates.pop()


def collect_form4(
    database: Path,
    limit: int | None,
    fetch: Callable[[str], bytes],
    should_stop: Callable[[], bool] = lambda: False,
) -> tuple[int, int, int]:
    """Observe the feeds, then import pending filings oldest first.

    A limit of None drains the whole queue. Unimported filings stay queued, so a run that stops
    early (should_stop, SEC throttling, repeated network failures) resumes where it left off.
    """
    database.parent.mkdir(parents=True, exist_ok=True)
    observed = {}
    with closing(sqlite3.connect(database)) as connection:
        initialize_desk(connection, OBSERVATIONS)
        for feed_url in FEED_URLS:
            content = fetch(feed_url)
            seen_at = datetime.now(UTC).isoformat(timespec="microseconds")
            for accession, index_url in feed_entries(content):
                observed.setdefault(accession, (index_url, seen_at))
            with connection:
                connection.executemany(
                    """
                    INSERT INTO edgar_observations (accession, index_url, first_seen_at)
                    VALUES (?, ?, ?) ON CONFLICT(accession) DO NOTHING
                    """,
                    ((accession, *observation) for accession, observation in observed.items()),
                )

        pending = connection.execute(
            """
            SELECT o.accession, o.index_url
            FROM edgar_observations AS o
            LEFT JOIN filings AS f USING (accession)
            WHERE f.accession IS NULL
            ORDER BY o.first_seen_at, o.accession
            LIMIT ?
            """,
            (-1 if limit is None else limit,),  # SQLite treats a negative LIMIT as no limit
        ).fetchall()

    imported = failures = network_failures = 0
    with TemporaryDirectory() as directory:
        xml_file = Path(directory) / "ownership.xml"
        for accession, index_url in pending:
            if should_stop():
                break
            try:
                source_url = ownership_xml_url(fetch(index_url), index_url, accession)
                xml_file.write_bytes(fetch(source_url))
                _, inserted, _ = ingest_form4(database, xml_file, source_url)
                imported += inserted
                network_failures = 0
            except (OSError, ValueError, ET.ParseError, sqlite3.Error) as error:
                logging.error("EDGAR filing %s remains pending: %s", accession, error)
                failures += 1
                if isinstance(error, HTTPError) and error.code in {403, 429}:
                    break
                # A missing or malformed filing says nothing about the connection, so it does not count.
                if isinstance(error, OSError) and not (isinstance(error, HTTPError) and error.code < 500):
                    network_failures += 1
                    if network_failures >= MAX_CONSECUTIVE_NETWORK_FAILURES:
                        logging.error("Stopping after %d consecutive network failures", network_failures)
                        break
                else:
                    network_failures = 0
    return len(observed), imported, failures
