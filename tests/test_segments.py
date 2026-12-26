import hashlib
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fis.backtest import Result
from fis.form4 import ingest_form4
from fis.history import add_quarter_details, import_quarter
from fis.segments import (
    MIN_ISSUERS, PLANS, ROLES, UNKNOWN, Segment, format_split, load_segments, plan_group, relationship_flags,
    role_group, summarise_groups,
)
from fis.study import split_study, study, write_rows
from fis.study_report import report, split_section

ROLES_FIXTURE = Path(__file__).parent / "fixtures" / "form4_roles.xml"
SUBMISSIONS = """ACCESSION_NUMBER\tDOCUMENT_TYPE\tFILING_DATE\tISSUERCIK\tISSUERNAME\tISSUERTRADINGSYMBOL\tAFF10B5ONE
0000000001-26-000001\t4\t05-JAN-2026\t0000000001\tExample\tEXMP\t1
0000000001-26-000002\t4\t05-JAN-2026\t0000000002\tOther Co\tOTHR\t0
0000000001-26-000003\t4\t05-JAN-2026\t0000000003\tThird Co\tTHRD\t
0000000001-26-000004\t4/A\t05-JAN-2026\t0000000001\tExample\tEXMP\t1
"""
OWNERS = """ACCESSION_NUMBER\tRPTOWNERCIK\tRPTOWNERNAME\tRPTOWNER_RELATIONSHIP\tRPTOWNER_TITLE\tRPTOWNER_TXT
0000000001-26-000001\t11\tA Owner\tDIRECTOR,OFFICER\tChief Executive Officer\t
0000000001-26-000001\t12\tFund\tTENPERCENTOWNER\t\t
0000000001-26-000002\t13\tB Owner\tDirector\t\t
0000000001-26-000003\t14\tC Owner\tOFFICER\tVice President\t
0000000001-26-000004\t15\tD Owner\tOFFICER\tChief Financial Officer\t
"""
PURCHASES = """ACCESSION_NUMBER\tNONDERIV_TRANS_SK\tTRANS_CODE\tTRANS_ACQUIRED_DISP_CD\tTRANS_DATE\tSECURITY_TITLE\tTRANS_SHARES\tTRANS_PRICEPERSHARE
0000000001-26-000001\t1\tP\tA\t02-JAN-2026\tCommon Stock\t100\t10
0000000001-26-000002\t2\tP\tA\t02-JAN-2026\tCommon Stock\t100\t10
0000000001-26-000003\t3\tP\tA\t02-JAN-2026\tCommon Stock\t100\t10
"""


def write_archive(path, submissions=SUBMISSIONS, owners=OWNERS):
    with ZipFile(path, "w") as archive:
        archive.writestr("SUBMISSION.tsv", submissions)
        archive.writestr("NONDERIV_TRANS.tsv", PURCHASES)
        if owners is not None:
            archive.writestr("REPORTINGOWNER.tsv", owners)


class ClassificationTests(unittest.TestCase):
    def test_relationship_text_is_read_whatever_the_separator_or_case(self):
        for text, expected in {
            "DIRECTOR,OFFICER": (True, True, False, False), "Officer, Director": (True, True, False, False),
            "TenPercentOwner": (False, False, True, False), "TENPERCENTOWNER;OTHER": (False, False, True, True),
            "OFFICER": (False, True, False, False), "": (False, False, False, False), None: (False, False, False, False),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(relationship_flags(text), expected)

    def test_role_hierarchy_puts_each_filing_in_one_group(self):
        director, officer, ten, other = (True, False, False, False), (False, True, False, False), \
            (False, False, True, False), (False, False, False, True)
        self.assertEqual(role_group([(*officer, "Chief Executive Officer")]), "CEO or CFO")
        self.assertEqual(role_group([(*officer, "Principal Financial Officer")]), "CEO or CFO")
        self.assertEqual(role_group([(*officer, "Co-CEO and President")]), "CEO or CFO")
        self.assertEqual(role_group([(*officer, "President")]), "Other officer")
        self.assertEqual(role_group([(*officer, "Chief Operating Officer")]), "Other officer")
        self.assertEqual(role_group([(*director, None)]), "Director")
        self.assertEqual(role_group([(*ten, None)]), "10% owner")
        self.assertEqual(role_group([(*other, "Trustee")]), "Other or unknown")
        self.assertEqual(role_group([]), "Other or unknown")
        # Joint filing: the fund is a 10% owner but the CEO is on the same filing, so the filing is CEO or CFO.
        self.assertEqual(role_group([(*ten, None), (*officer, "CEO")]), "CEO or CFO")
        # A CEO title on an owner explicitly not an officer is not trusted; unknown flags are.
        self.assertEqual(role_group([(True, False, False, False, "CEO of Fund Manager")]), "Director")
        self.assertEqual(role_group([(None, None, None, None, "CEO")]), "CEO or CFO")

    def test_plan_values_from_the_desk_and_the_sec_archive(self):
        for value, expected in {1: PLANS[0], "1": PLANS[0], "true": PLANS[0], "Y": PLANS[0], 0: PLANS[1], "0": PLANS[1],
                                "false": PLANS[1], None: PLANS[2], "": PLANS[2], "maybe": PLANS[2]}.items():
            with self.subTest(value=value):
                self.assertEqual(plan_group(value), expected)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "history.sqlite3"
        self.zip = self.root / "quarter.zip"

    def query(self, sql):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(sql).fetchall()

    def test_import_keeps_the_sec_text_and_only_original_form_4_filings(self):
        write_archive(self.zip)
        self.assertEqual(import_quarter(self.db, self.zip), (3, 3))
        self.assertEqual(self.query("SELECT accession, aff_10b5_1 FROM historical_filings ORDER BY accession"),
                         [("0000000001-26-000001", "1"), ("0000000001-26-000002", "0"), ("0000000001-26-000003", None)])
        self.assertEqual(self.query("SELECT relationship, title FROM historical_owners ORDER BY owner_cik")[:2],
                         [("DIRECTOR,OFFICER", "Chief Executive Officer"), ("TENPERCENTOWNER", "")])
        self.assertEqual(self.query("SELECT COUNT(*) FROM historical_owners"), [(4,)])  # the 4/A filing's owner is not kept
        self.assertEqual(load_segments(self.db), {
            "0000000001-26-000001": Segment("CEO or CFO", "10b5-1 plan"),
            "0000000001-26-000002": Segment("Director", "No plan"),
            "0000000001-26-000003": Segment("Other officer", "Not reported"),
        })

    def test_archive_without_the_optional_files_imports_and_reads_as_unknown(self):
        legacy_submissions = "\n".join(line.rsplit("\t", 1)[0] for line in SUBMISSIONS.splitlines()) + "\n"
        write_archive(self.zip, legacy_submissions, owners=None)
        self.assertEqual(import_quarter(self.db, self.zip), (3, 3))
        self.assertEqual(set(load_segments(self.db).values()), {UNKNOWN})

    def test_archive_imported_before_these_columns_existed_is_migrated_and_filled_once(self):
        write_archive(self.zip)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.executescript("""
                CREATE TABLE archives (digest TEXT PRIMARY KEY, filename TEXT NOT NULL, imported_at TEXT NOT NULL);
                CREATE TABLE historical_filings (accession TEXT PRIMARY KEY, archive TEXT NOT NULL, filing_date TEXT NOT NULL,
                    issuer_cik TEXT NOT NULL, issuer_name TEXT, ticker TEXT);
            """)
            digest = hashlib.file_digest(self.zip.open("rb"), "sha256").hexdigest()
            connection.execute("INSERT INTO archives VALUES (?, 'quarter.zip', '2026-10-01')", (digest,))
            for n in (1, 2, 3):
                connection.execute("INSERT INTO historical_filings VALUES (?, ?, '2026-01-05', ?, 'X', 'T')",
                                   (f"0000000001-26-{n:06d}", digest, f"{n:010d}"))
        self.assertEqual(add_quarter_details(self.db, self.zip), (2, 4))
        self.assertEqual(load_segments(self.db)["0000000001-26-000001"], Segment("CEO or CFO", "10b5-1 plan"))
        self.assertIsNone(add_quarter_details(self.db, self.zip))  # repeating loads nothing
        with self.assertRaisesRegex(ValueError, "Import this archive"):
            other = self.root / "other.zip"
            write_archive(other, SUBMISSIONS.replace("EXMP", "ZZZZ"))
            add_quarter_details(self.db, other)

    def test_import_command_fills_details_for_an_archive_imported_earlier(self):
        write_archive(self.zip)
        import_quarter(self.db, self.zip)
        with closing(sqlite3.connect(self.db)) as connection, connection:  # as if imported by the previous version
            connection.execute("UPDATE archives SET details_at = NULL")
            connection.execute("DELETE FROM historical_owners")
            connection.execute("UPDATE historical_filings SET aff_10b5_1 = NULL")
        run = lambda: subprocess.run([sys.executable, "-m", "fis", "import-quarter", str(self.zip), "--db", str(self.db)],
                                     capture_output=True, text=True, cwd=Path(__file__).parent.parent)
        first = run()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, "Archive already imported. Added insider details: 2 filings with a Rule 10b5-1 value, "
                                       "4 reporting owners.\n")
        self.assertEqual(run().stdout, "Archive already imported.\n")

    def test_desk_database_segments_come_from_the_stored_owner_roles(self):
        desk = self.root / "desk.sqlite3"
        ingest_form4(desk, ROLES_FIXTURE, "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/form4.xml")
        self.assertEqual(load_segments(desk),
                         {"0000000001-26-000001": Segment("CEO or CFO", "10b5-1 plan")})

    def test_unreadable_or_empty_database_gives_no_segments(self):
        empty = self.root / "empty.sqlite3"
        sqlite3.connect(empty).close()
        self.assertEqual(load_segments(empty), {})


def result(accession, ticker, stock, bench="0"):
    return Result(ticker, accession, None, date(2026, 7, 7), date(2026, 7, 8), Decimal(stock), Decimal(bench))


class SummaryTests(unittest.TestCase):
    def test_group_statistics_use_issuer_means_and_flag_small_groups(self):
        segments = {"1": Segment(ROLES[0], PLANS[1]), "2": Segment(ROLES[0], PLANS[1]), "3": Segment(ROLES[0], PLANS[1]),
                    "4": Segment(ROLES[2], PLANS[0])}
        trades = [result("1", "A", "0.10"), result("2", "A", "0.30"), result("3", "B", "0.00"), result("4", "C", "-0.05")]
        rows = summarise_groups(trades, segments, lambda trade: trade.ticker, hold=5, delay=0)
        role = {row.group: row for row in rows if row.dimension == "Insider role"}
        ceo = role["CEO or CFO"]
        self.assertEqual((ceo.filings, ceo.issuers), (3, 2))
        self.assertEqual(ceo.mean_excess, Decimal("0.4") / 3)          # per filing
        self.assertEqual(ceo.issuer_mean_excess, Decimal("0.1"))       # A averages 0.20, B is 0.00
        self.assertEqual(ceo.median_excess, Decimal("0.10"))
        self.assertEqual(ceo.beat_spy, Decimal(2) / 3)
        self.assertAlmostEqual(float(ceo.issuer_se), 0.1, places=9)   # stdev(0.20, 0.00) / sqrt(2)
        self.assertFalse(ceo.readable)
        self.assertIsNone(role["Director"].issuer_se)                  # one issuer: no spread to estimate
        self.assertEqual({row.group for row in rows if row.dimension == "Rule 10b5-1 plan"}, {PLANS[0], PLANS[1]})
        self.assertIn(f"{ROLES[0]} · {PLANS[1]}", {row.group for row in rows if row.dimension == "Role and plan"})
        self.assertGreaterEqual(MIN_ISSUERS, 2)

    def test_filings_with_no_recorded_segment_land_in_the_unknown_groups(self):
        rows = summarise_groups([result("9", "Z", "0.01")], {}, lambda trade: trade.ticker, 5, 0)
        self.assertEqual({row.group for row in rows if row.dimension != "Role and plan"}, {ROLES[-1], PLANS[-1]})

    def test_text_table_lists_role_and_plan_groups(self):
        segments = {"1": Segment(ROLES[1], PLANS[0])}
        text = format_split(summarise_groups([result("1", "A", "0.10")], segments, lambda trade: trade.ticker, 5, 0))
        self.assertIn("Insider role:", text)
        self.assertIn("Other officer", text)
        self.assertIn("10b5-1 plan", text)
        self.assertIn("+10.00", text)
        self.assertIn("too few to read", text)


class StudyAndCommandTests(unittest.TestCase):
    def test_study_split_pairs_filings_across_delays(self):
        sessions = [date(2026, 7, 6) + timedelta(days=i) for i in range(5)]
        prices = {t: dict(zip(sessions, map(Decimal, closes))) for t, closes in
                  {"SPY": [100] * 5, "A": [100, 100, 130, 130, 120], "B": [100, 100, 90, 90, 100]}.items()}
        selected = {"1": (1, "A", ""), "2": (2, "B", "")}
        events = [(key, ticker, "2026-07-06T01:00:00Z") for key, (_, ticker, _) in selected.items()]
        segments = {"1": Segment(ROLES[0], PLANS[0]), "2": Segment(ROLES[3], PLANS[1])}
        rows = split_study(events, selected, prices, segments, holds=(1,), delays=(0, 1))
        by = {(r.dimension, r.group, r.delay): r for r in rows}
        self.assertEqual(by["Insider role", ROLES[0], 0].issuer_mean_excess, Decimal("0.3"))
        self.assertEqual(by["Insider role", ROLES[3], 0].issuer_mean_excess, Decimal("-0.1"))
        self.assertEqual(by["Insider role", ROLES[0], 1].issuer_mean_excess, 0)  # delayed entry at 130 exits at 130
        self.assertEqual(by["Rule 10b5-1 plan", PLANS[1], 0].filings, 1)

        # The full report and the CSV writer accept these rows.
        coverage = [{"accession": k, "issuer_cik": v[0], "ticker": v[1], "index_proxy_utc": "x", "status": "candidate"}
                    for k, v in selected.items()]
        summaries, _ = study(events, selected, prices, holds=(1,))
        html = report(selected, coverage, summaries, sessions[-1], rows, segments)
        self.assertIn("Split by insider role and Rule 10b5-1 plan", html)
        self.assertIn('href="split.csv"', html)
        self.assertNotIn("Split by insider role", report(selected, coverage, summaries, sessions[-1]))
        with TemporaryDirectory() as directory:
            target = Path(directory) / "split.csv"
            write_rows(target, [dict(asdict(row), readable=row.readable) for row in rows])
            self.assertTrue(target.read_text().startswith("dimension,group,hold,delay,filings,issuers,"))

    def test_report_section_renders_groups_dagger_and_escapes_names(self):
        segments = {"1": Segment(ROLES[0], PLANS[0])}
        rows = summarise_groups([result("1", "A", "0.10")], segments, lambda trade: trade.ticker, 5, 0)
        coverage = [{"accession": "1", "status": "candidate"}, {"accession": "2", "status": "no prices"}]
        html = split_section(rows, segments, coverage)
        self.assertIn("Split by insider role and Rule 10b5-1 plan", html)
        self.assertIn("CEO or CFO", html)
        self.assertIn("+10.00", html)
        self.assertIn("†", html)
        self.assertIn("CEO or CFO 1", html)          # filing mix counts only candidates
        self.assertEqual(split_section([], segments, coverage), "")

    def test_backtest_command_prints_the_split_and_rejects_audit_only(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            db, archive, evidence, prices = (root / n for n in ("h.sqlite3", "q.zip", "e.csv", "p.csv"))
            write_archive(archive)
            import_quarter(db, archive)
            evidence.write_text("accession,published_at,publication_evidence\n"
                                "0000000001-26-000001,2026-01-05T23:30:00-05:00,fixture log\n")
            prices.write_text("date,ticker,adjusted_close\n2026-01-06,SPY,99\n2026-01-07,SPY,100\n2026-01-08,SPY,102\n"
                              "2026-01-06,EXMP,10\n2026-01-07,EXMP,10\n2026-01-08,EXMP,11\n")
            base = [sys.executable, "-m", "fis", "backtest-form4", "--db", str(db), "--prices", str(prices),
                    "--evidence", str(evidence), "--hold", "1"]
            cwd = Path(__file__).parent.parent
            run = subprocess.run([*base, "--split"], capture_output=True, text=True, cwd=cwd)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Insider role:", run.stdout)
            self.assertIn("CEO or CFO", run.stdout)
            self.assertIn("10b5-1 plan", run.stdout)
            self.assertIn("+8.00", run.stdout)  # 10% stock return minus 2% SPY
            plain = subprocess.run(base, capture_output=True, text=True, cwd=cwd)
            self.assertNotIn("Insider role:", plain.stdout)
            clash = subprocess.run([*base, "--split", "--audit-only"], capture_output=True, text=True, cwd=cwd)
            self.assertEqual(clash.returncode, 2)


if __name__ == "__main__":
    unittest.main()
