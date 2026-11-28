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
                          ("KEURIG DR PEPPER INC", "Keurig Dr Pepper"), ("3M CO", "3M"), ("SCHWAB CHARLES CORP", "Charles Schwab"), ("HORTON D R INC /DE/", "D.R. Horton")):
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


if __name__ == "__main__":
    unittest.main()
