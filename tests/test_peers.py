"""Listed companies beside their industry's nearest in size: which pairs are picked, and which of their pages are offered for the index."""
import os
os.environ['TALLY_AUTOSYNC'] = '0'

import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import db
import main

FIGURES = ("annual revenue", "total assets", "annual net income", "cash and cash equivalents", "stockholders' equity", "shares outstanding")


def company(name, sic, size, figures=FIGURES, revenue=None, cik="0000000001", ending="2025-12-31"):
    """A listed company with a value for each figure: revenue (or the size) for revenue, the size for every other."""
    db.run("INSERT INTO sectors(subject, cik, sic, label) VALUES(?,?,?,?)", (name, cik, sic, "x"))
    for f in figures:
        v = revenue if f == "annual revenue" and revenue is not None else size
        mid, _ = db.run("INSERT INTO metrics(question, title, kind, company, skill, curated, created_at, unit) VALUES(?,?,?,?,?,1,?,?)",
                        (f + "?", f"{name} · {f}", "direct", name, f"free|sec|{cik}|us-gaap:X|a|USD", "2026-01-01T00:00:00Z", "USD"))
        db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
               (mid, v, "2026-11-28T00:00:00Z", "monitor", f"X, period ending {ending}: {v:,.0f} (10-K filed 2026-02-25)", "https://www.sec.gov/x"))


def seed():
    # software, sized by revenue (log10): A 3, B 2.95, C 2.7, D 2, E 1.95, F 1 (F has only three SEC figures)
    for n, size in (("Alpha Soft", 1e12), ("Beta Soft", 9e11), ("Gamma Soft", 5e11), ("Delta Soft", 1e11), ("Eps Soft", 9e10)):
        company(n, "7372", size, ending="2026-01-25" if n == "Beta Soft" else "2025-12-31")
    company("Zeta Soft", "7372", 1e10, FIGURES[:3])
    # banks, sized by total assets, whatever their revenue says
    for n, assets, rev in (("Bank One", 2e12, 1e9), ("Bank Two", 1.9e12, 5e10), ("Bank Three", 1e12, 1.1e9), ("Bank Four", 5e10, 4e10), ("Bank Five", 4e10, 1e8)):
        company(n, "6021", assets, revenue=rev)


def reset():
    for c in (main._ranks, main._sectors_cache, main._pairs_cache, main._alike_cache):
        c.update(rows=type(c["rows"])(), at=0.0)
    main._peers_cache.update(rows={}, at=0.0)
    main._sitemap.update(at=0.0, files={})


class PeerPairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}); p.start(); self.addCleanup(p.stop)
        db.init()
        seed()
        reset()
        self.addCleanup(reset)

    def test_each_large_company_is_paired_with_its_two_nearest_in_size_sharing_six_figures(self):
        got = set(main._peer_pairs0())
        soft = {p for p in got if p[0].endswith("Soft")}
        self.assertEqual(soft, {("Alpha Soft", "Beta Soft"), ("Alpha Soft", "Gamma Soft"), ("Beta Soft", "Gamma Soft"), ("Delta Soft", "Gamma Soft"),
                                ("Delta Soft", "Eps Soft"), ("Eps Soft", "Gamma Soft")})  # Zeta Soft shares three figures: never paired
        for a, b in got:
            self.assertEqual((a, b), tuple(sorted((a, b), key=main.pp.slug)))  # one address per pair, names in alphabetical order

    def test_banks_are_sized_by_total_assets(self):
        banks = {p for p in main._peer_pairs0() if p[0].startswith("Bank")}
        self.assertEqual(banks, {("Bank One", "Bank Two"), ("Bank One", "Bank Three"), ("Bank Three", "Bank Two"),
                                 ("Bank Four", "Bank Three"), ("Bank Five", "Bank Four"), ("Bank Five", "Bank Three")})

    def test_only_the_largest_are_paired(self):
        with patch.object(main, "PEER_TOP", 2):
            soft = {p for p in main._peer_pairs0() if p[0].endswith("Soft")}
        self.assertEqual(soft, {("Alpha Soft", "Beta Soft"), ("Alpha Soft", "Gamma Soft"), ("Beta Soft", "Gamma Soft")})

    def test_each_pair_carries_the_headline_figures_both_have(self):
        self.assertEqual(main._peer_pairs0()[("Alpha Soft", "Beta Soft")], ("annual revenue", "annual net income", "total assets"))

    def test_peer_pairs_are_indexed_and_likeness_pairs_are_not(self):
        keys = main._indexed_pairs()
        self.assertIn(main._pair_key("Alpha Soft", "Beta Soft"), keys)
        self.assertNotIn(main._pair_key("Alpha Soft", "Bank One"), keys)
        c = TestClient(main.app)
        self.assertNotIn("x-robots-tag", c.get("/vs/beta-soft/alpha-soft").headers)
        self.assertIn("noindex", c.get("/vs/alpha-soft/eps-soft").headers.get("x-robots-tag", ""))

    def test_site_map_lists_peer_pairs_and_their_headline_figure_pages(self):
        compare = {u for u, _ in main._sitemap_parts()["compare"]}
        self.assertIn("/vs/alpha-soft/beta-soft", compare)
        for k in ("annual-revenue", "annual-net-income", "total-assets"):
            self.assertIn(f"/vs/alpha-soft/beta-soft/{k}", compare)
        self.assertNotIn("/vs/alpha-soft/beta-soft/cash-and-cash-equivalents", compare)
        self.assertFalse([u for u in compare if "zeta-soft" in u])
        c = TestClient(main.app)
        for u in compare:  # every address offered is a page
            self.assertEqual(c.get(u).status_code, 200, u)

    def test_the_comparison_opens_with_a_sentence_from_the_filed_figures(self):
        html = TestClient(main.app).get("/vs/alpha-soft/beta-soft").text
        self.assertIn("Alpha Soft&#x27;s annual revenue was $1T in 2025, Beta Soft&#x27;s $900B in fiscal 2026; annual net income $1T and $900B; total assets $1T and $900B.", html)
        html = TestClient(main.app).get("/vs/alpha-soft/gamma-soft").text  # the same period is said once
        self.assertIn("Alpha Soft&#x27;s annual revenue was $1T in 2025, Gamma Soft&#x27;s $500B;", html)
        self.assertIn("Bank One&#x27;s annual revenue was $1B in 2025", TestClient(main.app).get("/vs/bank-one/bank-two").text)
