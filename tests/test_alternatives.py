"""The alternatives pages (/c/<subject>/alternatives): who is listed, on which figures, and which pages are offered for the index."""
import os
os.environ['TALLY_AUTOSYNC'] = '0'

import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import db
import main

SEC = ("annual revenue", "annual net income", "total assets", "cash and cash equivalents")


def number(name, what, value, skill, unit="USD"):
    mid, _ = db.run("INSERT INTO metrics(question, title, kind, company, skill, curated, created_at, unit) VALUES(?,?,?,?,?,1,?,?)",
                    (what + "?", f"{name} · {what}", "direct", name, skill, "2026-01-01T00:00:00Z", unit))
    db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
           (mid, value, "2026-11-28T00:00:00Z", "monitor", f"{what}: {value:,.0f}", "https://example.com/x"))
    return mid


def private(name, valuation, funding=True, round_=True):
    number(name, "latest valuation", valuation, "valuation")
    if funding:
        number(name, "total funding raised", valuation / 10, "funding")
    if round_:
        number(name, "latest round size", valuation / 20, "funding_round")


def listed(name, sic, revenue, cik, market=None):
    db.run("INSERT INTO sectors(subject, cik, sic, label, office) VALUES(?,?,?,?,?)", (name, cik, sic, "x", "06 Technology" if sic.startswith("73") else "07 Trade & Services"))
    for f in SEC:
        number(name, f, revenue, f"free|sec|{cik}|us-gaap:X|a|USD")
    if market:
        number(name, "market capitalization", market, "market_cap")


def seed():
    private("Databricks", 1.9e11)
    for i, v in enumerate((1.6e11, 2.5e11, 6e10, 5.2e10, 4.8e10, 4.4e10)):  # six near in size, nearest first: 1.6e11, 2.5e11, 6e10...
        private(f"Private {i}", v)
    private("Tiny Co", 1e8)  # a thousand times smaller: not Databricks' alternative
    listed("Snowflake", "7372", 4.7e9, "0000000001", market=9.5e10)  # named against Databricks (CLASSIC)
    for i, rev in enumerate((4.8e9, 4.9e9, 4.5e9, 5e9, 3.4e9, 5.3e9)):
        listed(f"Soft {i}", "7372", rev, f"00000001{i:02d}")
    listed("Drug Wholesaler", "5122", 4.7e9, "0000000200")  # Snowflake's size, another business
    number("Lonely Lib", "github stars", 1000, "free|gh|x/lonely|stars", "stars")
    number("Other Lib", "github stars", 1200, "free|gh|x/other|stars", "stars")


def reset():
    for c in (main._ranks, main._sectors_cache, main._pairs_cache, main._alike_cache, main._catalog_cache, main._alt_cache):
        c.update(rows=type(c["rows"])(), at=0.0)
    main._peers_cache.update(rows={}, at=0.0)
    main._sitemap.update(at=0.0, files={})


class AlternativesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}); p.start(); self.addCleanup(p.stop)
        db.init()
        seed()
        reset()
        self.addCleanup(reset)
        self.c = TestClient(main.app)

    def test_a_private_company_has_the_nearest_in_size_and_its_named_rival_on_shared_figures(self):
        got = main._alternatives0()["Databricks"]
        self.assertEqual(got["alts"][:2], ["Private 0", "Private 1"])  # nearest first, on valuation
        self.assertIn("Snowflake", got["alts"])  # a listed rival people name, valued by the market
        self.assertNotIn("Tiny Co", got["alts"])
        self.assertEqual(got["by"]["Snowflake"], "value")
        self.assertEqual(got["cells"]["Snowflake"]["value"][1], 9.5e10)  # its market capitalization stands as its valuation
        self.assertEqual(got["cols"], ["value", "funding", "round"])
        self.assertTrue(got["ok"])

    def test_a_listed_company_has_its_industrys_companies_not_anothers_of_its_size(self):
        got = main._alternatives0()["Snowflake"]
        self.assertTrue({f"Soft {i}" for i in range(6)} <= set(got["alts"]))
        self.assertNotIn("Drug Wholesaler", got["alts"])
        self.assertEqual(got["alts"][0], "Soft 0")  # 4.8e9 against 4.7e9: the nearest
        self.assertEqual(got["cols"][:3], ["revenue", "income", "assets"])
        self.assertTrue(got["ok"])

    def test_too_few_alternatives_or_shared_figures_are_not_offered(self):
        got = main._alternatives0()
        self.assertFalse(got["Lonely Lib"]["ok"])  # one alternative, one figure
        self.assertNotIn("Tiny Co", got)  # none near its size: no page at all
        self.assertEqual(self.c.get("/c/tiny-co/alternatives").status_code, 404)

    def test_the_page_answers_and_links_each_value_and_comparison(self):
        r = self.c.get("/c/databricks/alternatives")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("x-robots-tag", r.headers)
        h = r.text
        n = len(main._alternatives()["Databricks"]["alts"])
        self.assertIn(f"<title>Databricks alternatives: {n} companies like Databricks, compared | Tally</title>", h)
        self.assertIn("The closest alternatives to Databricks by size are Private 0 ($160B valuation), Private 1 ($250B valuation) and", h)
        self.assertIn('href="/c/databricks/latest-valuation"', h)
        self.assertIn('href="/c/snowflake/market-capitalization"', h)
        self.assertIn('href="/vs/databricks/snowflake"', h)
        self.assertIn('<link rel="canonical" href="https://tallycatalog.com/c/databricks/alternatives">', h)

    def test_subject_page_and_site_map_carry_only_pages_that_qualify(self):
        self.assertIn('href="/c/databricks/alternatives"', self.c.get("/c/databricks").text)
        self.assertNotIn('href="/c/lonely-lib/alternatives"', self.c.get("/c/lonely-lib").text)
        alts = {u for u, _ in main._sitemap_parts()["alternatives"]}
        self.assertIn("/c/databricks/alternatives", alts)
        self.assertIn("/c/snowflake/alternatives", alts)
        self.assertNotIn("/c/lonely-lib/alternatives", alts)
        r = self.c.get("/c/lonely-lib/alternatives")
        self.assertEqual((r.status_code, r.headers.get("x-robots-tag")), (200, "noindex, follow"))
        self.assertIn("projects like Lonely Lib", r.text)

    def test_unknown_subject_is_not_found(self):
        self.assertEqual(self.c.get("/c/nobody/alternatives").status_code, 404)

    def test_prebuilt_lists_are_read_without_working_them_out(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"TALLY_PREBUILT_DIR": d}):
            import pickle
            with open(os.path.join(d, "alternatives.pkl"), "wb") as f:
                pickle.dump({"Databricks": {"type": "private", "alts": ["Private 3"], "by": {}, "cols": [], "cells": {}, "ok": False}}, f)
            with patch.object(main, "_alternatives0", side_effect=AssertionError("worked out in the web process")):
                self.assertEqual(main._alternatives()["Databricks"]["alts"], ["Private 3"])


if __name__ == "__main__":
    unittest.main()
