# Financial Intelligence System

FIS is a research tool for testing signals from public financial disclosures after they become available. FIS imports SEC Form 4 and 4/A ownership filings into SQLite from a local file or a recent EDGAR feed. [Project documentation](https://app.notion.com/p/43034ebfa16981999f52e9280ee21821)

## Open the local dashboard

**Using a Mac?** Follow the [macOS setup and Windows migration guide](macOS.md) to launch FIS and transfer your local data.

On Windows, open your checkout folder in File Explorer and double-click `Open FIS.cmd`. Keep the console open while you use the browser. Press Ctrl+C in the console to stop FIS. The default address is `http://127.0.0.1:8765`.

The launcher opens the [intelligence terminal](http://127.0.0.1:8765/terminal). Select **Refresh** to reload the local snapshot. The funnel counts transaction rows across all imports, including amendments. The middle ring counts non-derivative code P acquisitions. The final ring counts candidates marked Watch or Dismissed. Ring sizes are fixed and dots are capped at 120 per stage. The numeric totals are exact.

The research queue puts unreviewed purchases first. Compare each trade date with when FIS saw the feed entry or imported the XML. Publication appears as **Unknown** until the filing has a timestamp and supporting reference. The evidence panel counts original purchase filings in the local desk only. Expand **Transaction funnel** to see the optional chart.

Select a ticker for all its purchase candidates or open the [Form 4 desk](http://127.0.0.1:8765/) to manage collection and review.

- Use **Collect filings** to fetch a bounded batch and **Refresh** under Collection history to see the result. New dashboard and CLI collection runs appear in the history.
- Filter the purchase shortlist by ticker, review status or reported value. Change a row to **Watch** or **Dismissed** and select **Save** to record the review. Select **For review** to return it to the queue.
- Select **View charts** in the shortlist to see daily purchase rows, distinct filings by issuer, and the calendar-day gap from the reported trade to when FIS first saw it. Charts use every matching row across all shortlist pages. The lag chart uses the FIS observation timestamp only.
- **Collection settings** keeps an SEC contact in the ignored `data/sec-contact.txt` file and can repeat a three-filing batch every 15 minutes, hour or four hours while FIS is running. Repetition starts off. The `FIS_SEC_CONTACT` environment variable takes precedence over the saved address.

From any platform running Python 3.12 or newer, run `python -m fis dashboard --open` from the checkout folder to open the same view. Set `--port` to use a different local port, or use `--db` to open a different database.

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

## Review the research shortlist

```powershell
python -m fis shortlist-form4 --limit 10
```

The shortlist shows non-derivative acquisitions reported with transaction code `P`, newest by FIS first-seen time or local import time. It includes reporting owners, reported shares and price when available, and the SEC filing link. Amendments appear as separate entries. Code `P` covers both open-market and private purchases. Review the source and any referenced footnotes before classifying a purchase. [SEC ownership form codes](https://www.sec.gov/edgar/searchedgar/ownershipformcodes.html)

### Insider role, Rule 10b5-1 plan and position size

Each reporting owner's relationship to the issuer is stored (officer with title, director, 10% owner, other), so the shortlist reads like "Jane Doe (Chief Executive Officer / Director)". The filing-level Rule 10b5-1 checkbox is stored as yes or no. Filings made before that checkbox existed show **not reported**, which is not the same as no. Each transaction row also keeps the shares held after the transaction, whether they are held directly or indirectly, and the nature of any indirect ownership. For purchases FIS states what the filing implies about the position, for example "adds 12.3% to the prior holding" or "new position". These are reported values, not a recommendation.

A database created by an earlier version gains the new columns automatically the next time FIS opens it. Existing rows stay empty until you read them back from the stored XML. Run this once per database. It changes no existing values and is safe to repeat.

```powershell
python -m fis backfill-form4
```

To try the shortlist offline, run the synthetic fixture import above, then run `python -m fis shortlist-form4 --db data/demo.sqlite3` or `python -m fis dashboard --db data/demo.sqlite3 --open`.

## Build and audit a historical sample

Download a quarterly ZIP from the [SEC Insider Transactions Data Sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets). Leave it compressed. The examples below use the [2026 Q3 ZIP](https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/2026q3_form345.zip) and a local price sample. Files under `data/` are excluded from Git.

```powershell
python -m fis import-quarter data/2026q3_form345.zip
python -m fis backtest-form4 --db data/history.sqlite3 --prices data/2026q3-sample.csv --audit-only
```

The archive importer stores original Form 4 submissions and their non-derivative code P acquisition rows in `data/history.sqlite3`. This keeps the flattened quarterly records separate from the XML and feed observations in the desk. The importer records the archive filename, SHA-256 and import time. Repeating the identical ZIP has no effect. An overlapping accession in a revised archive aborts the batch. Use a fresh database for a revised dataset.

The local Q3 sample contains 33,521 original filings and 5,032 qualifying rows across 3,113 filings. The price sample uses Yahoo Finance daily adjusted closes for SPY, TSM, RCG, TPL, DLHC, BBD and GF from June through November 2026. Each row includes the retrieval date and source URL. This is a small test of data coverage. Matching symbols alone cannot establish security identity, share class, currency or complete coverage. Verify those before interpreting returns.

The audit counts ticker matches independently, then checks publication evidence, benchmark range and entry/exit closes in order. Each excluded event counts against its first failed check. Missing publication evidence prevents testing the later checks. A filing date alone cannot establish an intraday timestamp.

## Check historical dissemination dates

The [SEC timestamp guidance](https://www.sec.gov/about/webmaster-frequently-asked-questions) explains why acceptance cannot establish the exact moment a filing first appeared on SEC.gov. For daily research, FIS can independently check the [daily dissemination indexes](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) and run a separate sensitivity test.

```powershell
python -m fis index-quarter 2026Q3
python -m fis index-quarter 2026Q3 --offline --report data/q3-timing.csv
python -m fis backtest-form4 --db data/history.sqlite3 --prices data/2026q3-sample.csv --index-proxy --audit-only
```

The first command uses the configured SEC contact and downloads one daily master index per purchase filing day. It matches accession, issuer CIK, original Form 4 and filing date. The database retains each compressed index, URL, SHA-256, retrieval time and HTTP Last-Modified time. Reruns resume from the cache. Offline mode verifies each cached file without contacting the SEC. The optional report requires a new CSV path and includes unmatched filings with empty index fields.

The optional `--index-proxy` run assumes a filing could be used by the end of the daily index's Last-Modified date in UTC. Entry is the first benchmark close strictly after that date. For example, the July 1, 2026 master index was last modified on July 2 UTC. Later revisions can move this date forward. A modification header cannot prove when an investor could retrieve the filing or whether the quarterly extract reflects the original content. Unmatched filings are skipped. This mode cannot be combined with `--evidence` and never populates `published_at`. The default backtest continues to require documented publication.

## Split results by insider role and Rule 10b5-1 plan

The quarterly archive importer also stores each filing's reporting owners (relationship and title) and, when the archive has it, the Rule 10b5-1 checkbox. Both are kept exactly as the SEC wrote them and read when a split is run. An archive without a `REPORTINGOWNER.tsv` or an `AFF10B5ONE` column still imports and its filings fall in the unknown groups.

If you imported a quarter before this feature existed, load the extra columns from the same ZIP once. This changes none of the existing rows and does nothing if they are already loaded.

```powershell
python -m fis import-quarter data/2026q3_form345.zip
```

Each filing goes in exactly one role group so that no filing is counted twice: **CEO or CFO**, **Other officer**, **Director**, **10% owner** or **Other or unknown**. A filing with several reporting owners takes the highest group among them, in that order. CEO and CFO are recognised from the officer title (Chief Executive or Financial Officer, Principal Executive or Financial Officer, CEO, CFO). A bare President or COO counts as another officer. The plan groups are **10b5-1 plan**, **No plan** and **Not reported**. Filings made before the SEC form carried the checkbox are not reported, which is not the same as no.

```powershell
python -m fis backtest-form4 --db data/history.sqlite3 --prices data/q3-closes.csv --index-proxy --hold 20 --split
```

`--split` adds a table of issuer-weighted excess return, its standard error across issuers, the median and the share of filings that beat the benchmark for each group. The timing study (`python -m fis.study`) adds a section to its HTML report and a `split.csv` with every group, role-and-plan combination, horizon and entry delay, on the same paired filings as the main study.

How to read it:

- Several filings from one issuer are not independent, so the standard error treats each issuer as one observation. Groups with fewer than 10 issuers are marked as too few to read.
- Every table, group and horizon is a separate comparison. With this many, some differences will look meaningful by chance. A pattern from one quarter and a sample of about 120 issuers is a question for more data, not a finding.
- The split inherits every limitation of the study it splits, including the daily-index timing proxy, the survivorship bias of today's ticker list, and no costs.

## Run a point-in-time backtest

```powershell
python -m fis backtest-form4 --prices data/adjusted-closes.csv --benchmark SPY --hold 5
python -m fis backtest-form4 --db data/history.sqlite3 --prices data/adjusted-closes.csv --evidence data/publication.csv --hold 5
```

The first command uses the local XML desk. The second reads a separate publication evidence file for the historical dataset. The optional evidence file works for either database and leaves stored records unchanged. Use the following exact header and one row per documented original purchase filing. This example is synthetic.

```csv
accession,published_at,publication_evidence
0000000001-26-000001,2026-01-06T15:00:00Z,Fixture public archive observation 42
```

Supply a traceable reference for each timestamp. FIS validates the format, offset and accession and checks for conflicts with stored times. It cannot independently authenticate a reference. Do not substitute acceptance, trade, filing or local ingestion dates. Omit unsupported events.

Start the benchmark calendar with at least one session on or before the earliest publication day. FIS skips earlier events to prevent a truncated calendar from shifting entry forward. It cannot detect missing sessions within a supplied benchmark series.

Supply adjusted closes with `date,ticker,adjusted_close` columns and an ISO date for each trading session. Include the benchmark's complete session calendar over the evaluation period and the same-price-basis series for the securities under study. FIS evaluates one event per original qualifying filing with documented publication time. Entry uses the first benchmark session strictly after the UTC publication date, and exit uses the benchmark session `--hold` sessions later. A missing price at either session skips the event.

This first pass reports gross event returns and benchmark-relative differences. Fees, slippage, FX, portfolio sizing and other strategy-validation assumptions belong to a later evaluation. The unit test uses synthetic prices and publication evidence.

## Repeat the Q3 2026 timing study

This exploratory study uses the daily index proxy exclusively. The results are in [the local report](data/q3-report/index.html) after generation with default paths. It does not change the default backtest. Run the quarterly import and index steps first.

The original inputs include the [SEC exchange directory](https://www.sec.gov/files/company_tickers_exchange.json) saved on 23 December 2026 as `data/2026-12-23-sec-exchanges.json` and chart responses cached in `data/q3-charts/`. Both are ignored by Git. Use the frozen files for replication. A newer directory or revised prices can change the result.

```powershell
python -m fis.prices --output data/replay.csv
python -m fis.study --prices data/replay.csv --output data/q3-replay
```

Choose unused output paths. With `--download`, the first command contacts Yahoo Finance for missing adjusted daily series and caches each response. Without that flag it works offline. The chart endpoint can change. The date window is fixed at 1 June through 22 December 2026, subject to the final available SPY close. The study checks the benchmark against [NYSE holidays](https://www.nyse.com/trade/hours-calendars).

1. Require every qualifying purchase in a filing to have the trimmed, case-insensitive title `Common Stock`. Match a unique issuer CIK to a one-to-five-letter Nasdaq or NYSE symbol. The December directory introduces survivorship bias.
2. Rank issuers by SHA-256 of `FIS-2026Q3-` followed by the unpadded CIK and select the first 120. Retain all qualifying filings per selected issuer. TM, LGHL and RDGT are set aside for instrument review. Missing adjusted prices are never replaced with raw closes.
3. Enter on the first SPY close after the index modification date in UTC, or wait another one or five benchmark sessions. Exit 5, 10, 20, 60 or 90 sessions after entry. Skip incomplete windows. Each horizon uses only filings available at all three delays for its paired comparisons.
4. Read `coverage.csv` for the sample screen and `windows.csv` for individual completed windows. Filter to `paired=True` to reproduce `summary.csv`. Returns in CSV files are decimal fractions. Issuer-weighted excess averages the stock return minus SPY within each CIK before averaging across CIKs. The filing-weighted measures give each accession one vote. Longer horizons have different cohorts. Overlapping windows are dependent.

The distinct-entry check counts each CIK and entry session once per scenario. Compare its win rate with the filing-level rate to detect repeated signals. These are gross event comparisons, without simulated capital allocation.

## Run the tests

```powershell
python -m unittest discover -s tests -v
```

The tests run offline and cover collection, shortlist and review state, and backtest timing.
