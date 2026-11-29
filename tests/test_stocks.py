import os
os.environ['TALLY_AUTOSYNC'] = '0'

import tempfile
import unittest
from unittest.mock import patch

import core
import db
import free_sources as fs


class StockTests(unittest.TestCase):
    def test_everyday_names_from_the_register(self):
        for raw, want in (("ATMOS ENERGY CORP", "Atmos Energy"), ("Meta Platforms, Inc.", "Meta Platforms"), ("DTE ENERGY CO", "DTE Energy"),
                          ("SHINHAN FINANCIAL GROUP CO LTD", "Shinhan Financial Group"), ("ELI LILLY & Co", "Eli Lilly"),
                          ("BANK OF AMERICA CORP /DE/", "Bank of America"), ("COCA-COLA CO", "Coca-Cola"), ("Veralto Corp", "Veralto"),
                          ("BANK OF MONTREAL /CAN/", "Bank of Montreal"), ("HDFC BANK LTD", "HDFC Bank"), ("MARSH & MCLENNAN COMPANIES, INC.", "Marsh & McLennan Companies"),
                          ("KEURIG DR PEPPER INC", "Keurig Dr Pepper"), ("3M CO", "3M"), ("AT&T INC.", "AT&T"), ("PEPSICO INC", "PepsiCo"), ("MCDONALDS CORP", "McDonald's"), ("SCHWAB CHARLES CORP", "Charles Schwab"), ("HORTON D R INC /DE/", "D.R. Horton")):
            self.assertEqual(fs.clean_name(raw), want)

    def test_universe_keeps_the_hand_named_and_one_entry_per_company(self):
        reg = {"0": {"cik_str": 1652044, "ticker": "GOOGL", "title": "Alphabet Inc."}, "1": {"cik_str": 1652044, "ticker": "GOOG", "title": "Alphabet Inc."},
               "2": {"cik_str": 900075, "ticker": "CPRT", "title": "COPART INC"}, "3": {"cik_str": 20286, "ticker": "CINF", "title": "CINCINNATI FINANCIAL CORP"}}
        with patch("free_sources._get", lambda url, ttl=0: reg):
            self.assertEqual(fs.universe(2), [("GOOGL", "Alphabet", 1652044), ("CPRT", "Copart", 900075)])
            self.assertEqual(fs.universe(5, skip=2), [("CINF", "Cincinnati Financial", 20286)])

    def test_one_definition_per_figure(self):
        labels = {what: concepts for what, _, concepts, *_ in fs.STOCK_NUMBERS}
        self.assertNotIn("ProfitLoss", labels["annual net income"])
        self.assertEqual(labels["cash and cash equivalents"], ("CashAndCashEquivalentsAtCarryingValue",))


class MacroTests(unittest.TestCase):
    def test_fred_reads_its_csv_and_skips_missing_values(self):
        rows = [["observation_date", "UNRATE"], ["2026-08-01", "4.3"], ["2026-09-01", "."], ["2026-10-01", "4.1"]]
        with patch("free_sources._get_csv", lambda url, ttl=0: rows):
            self.assertEqual([p[:2] for p in fs.history("free|fred|UNRATE")], [("2026-08-01", 4.3), ("2026-10-01", 4.1)])
            self.assertEqual(fs.read("free|fred|UNRATE")["value"], 4.1)
            self.assertEqual(fs.read("free|fred|UNRATE")["as_of"], "2026-10-01T00:00:00Z")  # the period, not the day it was read

    def test_world_bank_years_and_everyday_country_names(self):
        d = [{"page": 1}, [{"date": "2025", "value": 5.0e12, "country": {"id": "DE"}, "indicator": {"value": "GDP (current US$)"}},
                           {"date": "2024", "value": None, "country": {"id": "DE"}, "indicator": {"value": "GDP (current US$)"}},
                           {"date": "2023", "value": 4.5e12, "country": {"id": "DE"}, "indicator": {"value": "GDP (current US$)"}}]]
        with patch("free_sources._get", lambda url, ttl=0: d):
            self.assertEqual([p[:2] for p in fs.history("free|wb|NY.GDP.MKTP.CD|DEU")], [("2023-12-31", 4.5e12), ("2025-12-31", 5.0e12)])
            self.assertIn("5,000,000,000,000", fs.read("free|wb|NY.GDP.MKTP.CD|DEU")["quote"])
        reg = [{"page": 1}, [{"id": "KOR", "name": "Korea, Rep.", "region": {"value": "East Asia & Pacific"}}, {"id": "WLD", "name": "World", "region": {"value": "Aggregates"}}]]
        with patch("free_sources._get", lambda url, ttl=0: reg):
            self.assertEqual(fs.countries(), [("KOR", "South Korea")])


class FilingWordsTests(unittest.TestCase):
    def test_the_form_a_point_was_read_from(self):
        import public_pages as pp
        self.assertEqual(pp.filing("Revenues, period ending 2026-08-30: 303,154,000,000 (10-K filed 2026-10-07)"), "10-K")
        self.assertEqual(pp.filing("fiscal year minus its first three quarters (10-K filed 2025-10-31)"), "10-K")
        self.assertEqual(pp.filing("20-F filed 2026-04-01"), "20-F")
        self.assertIsNone(pp.filing("valued at $1.5 billion"))
        self.assertIsNone(pp.filing(None))


class SecRoundTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        for i, skill in enumerate(("free|sec|0000000001|us-gaap:Assets|i|USD", "free|gh|a/b|stargazers_count")):
            db.run("INSERT INTO metrics(question,title,kind,unit,skill,created_at,last_checked_at) VALUES('q',?,'direct','x',?,?,?)",
                   (f"N{i}", skill, db.now(), "2026-01-01T00:00:00Z"))

    def test_daily_round_leaves_sec_figures_to_their_weekly_round(self):
        read = []
        with patch("core.free_sources.read", lambda spec: read.append(spec)):
            core.refresh_free()
            self.assertEqual([s.split("|")[1] for s in read], ["gh"])
            core.refresh_sec()
            self.assertEqual([s.split("|")[1] for s in read], ["gh", "sec"])


class DeltaTests(unittest.TestCase):
    """A run done on a copy of the database comes back as a file, and goes in without disturbing what the live one holds."""

    def test_export_then_import_is_idempotent_and_keeps_live_readings(self):
        import sys
        import setup_demo
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        src, dst, f = tmp.name + "/src.db", tmp.name + "/dst.db", tmp.name + "/d.json"
        def number(path, live):
            with patch("db.DB_PATH", path):
                db.init()
                mid, _ = db.run("INSERT INTO metrics(question,title,kind,unit,skill,company,created_at) VALUES('q','Acme · total assets','direct','USD',"
                                "'free|sec|0000000009|us-gaap:Assets|i|USD','Acme','2026-11-29T00:00:00Z')")
                db.run("INSERT INTO observations(metric_id,value,as_of,origin,seeded) VALUES(?,?,?,?,0)", (mid, 1.0, "2024-12-31T00:00:00Z", "source_history"))
                if live:
                    db.run("INSERT INTO observations(metric_id,value,as_of,origin,seeded) VALUES(?,?,?,?,0)", (mid, 3.0, "2026-11-29T00:00:00Z", "monitor"))
                db.run("INSERT INTO aliases(alias,subject,kind) VALUES('acme','Acme','ticker')")
        number(src, live=False)
        with patch("db.DB_PATH", src):
            db.run("INSERT INTO observations(metric_id,value,as_of,origin,seeded) VALUES(1,2.0,'2025-12-31T00:00:00Z','source_history',0)")
            with patch.object(sys, "argv", ["x", "export_free", "2026-11-28", f]):
                setup_demo.export_free()
        with patch("db.DB_PATH", dst):
            db.init()
            for _ in range(2):
                with patch.object(sys, "argv", ["x", "import_free", f, "--write"]):
                    setup_demo.import_free()
            self.assertEqual(db.one("SELECT COUNT(*) n FROM metrics")["n"], 1)
            self.assertEqual([r["value"] for r in db.q("SELECT value FROM observations ORDER BY as_of")], [1.0, 2.0])
            self.assertEqual(db.one("SELECT subject FROM aliases WHERE alias='acme'")["subject"], "Acme")
        number(tmp.name + "/live.db", live=True)  # already on the live site, with a reading of its own
        with patch("db.DB_PATH", tmp.name + "/live.db"):
            with patch.object(sys, "argv", ["x", "import_free", f, "--write"]):
                setup_demo.import_free()
            self.assertEqual([(r["value"], r["origin"]) for r in db.q("SELECT value, origin FROM observations ORDER BY as_of")],
                             [(1.0, "source_history"), (2.0, "source_history"), (3.0, "monitor")])


if __name__ == "__main__":
    unittest.main()
