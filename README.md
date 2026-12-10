# Financial Intelligence System

FIS is a research tool for testing signals from public financial disclosures after they become available. FIS imports SEC Form 4 and 4/A ownership filings into SQLite from a local file or a recent EDGAR feed. [Project documentation](https://app.notion.com/p/43034ebfa16981999f52e9280ee21821)

## Run the importer

Use Python 3.12 or newer from the project directory. There are no third-party Python dependencies.

Start with the synthetic test filing using this PowerShell command.

```powershell
python -m fis ingest-form4 tests/fixtures/form4.xml --source-url "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/form4.xml" --db data/demo.sqlite3
```

For real data, pass the downloaded ownership XML and its EDGAR archive URL. Use the raw XML document from the SEC archive. The CLI uses the accession directory in that URL as the filing identifier. The SQLite database defaults to `data/fis.sqlite3`.

The database stores the original XML bytes, source URL, accession, issuer, reporting owners, and transaction rows. Share counts and prices retain the exact displayed decimal values. A repeat import leaves the initial ingestion timestamp and rows intact. Amendments are stored under their own accessions and can carry the original submission date when reported.

### Timestamp and transaction semantics

- Transaction dates come from individual transaction rows. The ingestion timestamp records when the importer first stored the filing in UTC.
- Public availability remains unknown unless you supply both `--published-at` with a timezone offset and `--publication-evidence` with an observation reference. Keep records with unknown availability out of point-in-time evaluation. EDGAR acceptance can precede public availability. [SEC timestamp guidance](https://www.sec.gov/about/webmaster-frequently-asked-questions#filingtimestamps)
- Transaction code `P` covers both open-market and private purchases. The importer preserves the reported code and footnote references for later review. [SEC ownership form codes](https://www.sec.gov/edgar/searchedgar/ownershipformcodes.html)

## Collect a small batch from EDGAR

Set a monitored contact address in your local PowerShell session, then run the collector once.

~~~powershell
$env:FIS_SEC_CONTACT = 'your-project-contact@example.com'
python -m fis collect-form4 --limit 3
~~~

The SEC receives the contact address in the request's User-Agent header. The collector records the first time it saw each accession in an EDGAR feed, then downloads up to the requested number of pending filings. Failed filings stay pending for the next run. The feeds show recent entries, so they do not provide a complete historical archive.

The first observation is recorded as edgar_observations.first_seen_at in UTC. For prospective research it shows when FIS first knew of the filing. Historical publication time remains a separate field. [SEC developer resources](https://www.sec.gov/about/developer-resources)

## Review imported transactions

~~~powershell
python -m fis recent-form4 --limit 10
~~~

Each entry shows the reported transaction date, company, transaction type and SEC link. FIS displays when it first saw the filing, or the local import time for manually loaded filings. Use the SEC link to review the details and footnotes.

## Run the tests

```powershell
python -m unittest discover -s tests -v
```

The tests run offline. Scheduling, screening and backtesting are later milestones.
