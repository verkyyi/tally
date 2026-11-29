"""Search, the catalog, the type hubs and the subject pages describe each subject by its type (taxonomy.py)."""
import os
os.environ['TALLY_AUTOSYNC'] = '0'

import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import db
import main
import taxonomy

H = {"user-agent": "Mozilla/5.0 (Macintosh) Safari/605"}


def add(title, company, skill, value, quote, as_of="2026-11-20T00:00:00Z", template_id=None):
    mid, _ = db.run("INSERT INTO metrics(question, title, kind, company, skill, template_id, curated, created_at) VALUES(?,?,?,?,?,?,1,?)",
                 (title + "?", title, "direct", company, skill, template_id, "2026-01-01T00:00:00Z"))
    db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)", (mid, value, as_of, "monitor", quote, "https://example.org/x"))
    return mid


def seed():
    sec = "free|sec|0000320193|us-gaap:{}|a|USD"
    add("Apple · annual revenue", "Apple", sec.format("Revenues"), 4.1e11, "Revenues, period ending 2026-09-26: 410,000,000,000 (10-K filed 2026-11-03)")
    add("Apple · total assets", "Apple", sec.format("Assets"), 3.6e11, "Assets, period ending 2026-09-26: 360,000,000,000 (10-K filed 2026-11-03)")
    db.run("INSERT INTO aliases(alias, subject, kind) VALUES('aapl','Apple','ticker')")
    db.run("INSERT INTO sectors(subject, cik, sic, label) VALUES('Apple','0000320193','3571','Electronic Computers')")
    for c, iso, gdp, pop in (("Germany", "DEU", 5.0e12, 8.4e7), ("France", "FRA", 3.1e12, 6.8e7), ("Japan", "JPN", 4.2e12, 1.24e8)):
        add(f"{c} · GDP", c, f"free|wb|NY.GDP.MKTP.CD|{iso}", gdp, "World Bank, GDP (current US$), 2025: x", "2025-12-31T00:00:00Z")
        add(f"{c} · population", c, f"free|wb|SP.POP.TOTL|{iso}", pop, "World Bank, Population, total, 2025: x", "2025-12-31T00:00:00Z")
    add("Next.js · GitHub stars", "Next.js", "free|gh|vercel/next.js|stargazers_count", 130000, "130000 stars")
    add("Next.js · npm downloads, weekly", "Next.js", "free|npm|next", 9e6, "9000000 downloads from 2026-11-13 to 2026-11-19")
    add("Qwen/Qwen3-8B · Hugging Face likes", "Qwen", "free|hf|Qwen/Qwen3-8B|likes", 900, "900 likes")
    add("Qwen/Qwen3-8B · Hugging Face downloads, monthly", "Qwen", "free|hf|Qwen/Qwen3-8B|downloads", 2e6, "2,000,000 downloads in the last 30 days")
    add("Cursor · latest valuation", "Cursor", "valuation", 2.9e10, "valued at $29.3 billion", template_id="valuation")
    add("Cursor · GitHub stars", "Cursor", "free|gh|getcursor/cursor|stargazers_count", 31000, "31000 stars")


class TypedPagesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}); p.start(); self.addCleanup(p.stop)
        db.init()
        seed()
        self.c = TestClient(main.app)

    def test_suggestions_carry_type_attributes_and_provenance(self):
        r = self.c.get("/api/suggest", params={"q": "apple"}).json()
        board = r["boards"][0]
        self.assertEqual((board["subject"], board["type"], board["chips"], board["count"]), ("Apple", "listed", ["Listed", "AAPL", "Electronic Computers"], 2))
        self.assertEqual(board["name"], "Apple (AAPL)")  # what scripts and the MCP tool already read
        self.assertEqual({n["from"] for n in r["numbers"]}, {"10-K Sep 2026"})
        self.assertEqual({n["type"] for n in r["numbers"]}, {"listed"})
        g = self.c.get("/api/suggest", params={"q": "germany gdp"}).json()["numbers"][0]
        self.assertEqual((g["type"], g["category"], g["from"]), ("country", "economy", "World Bank 2025"))
        n = self.c.get("/api/suggest", params={"q": "next.js npm"}).json()["numbers"][0]
        self.assertEqual((n["type"], n["category"], n["from"]), ("project", "adoption", "npm weekly"))
        self.assertEqual(self.c.get("/api/suggest", params={"q": "qwen"}).json()["boards"][0]["chips"], ["AI model", "Hugging Face"])

    def test_the_catalog_filters_by_type_and_category(self):
        whole = self.c.get("/numbers").text
        self.assertIn('href="/numbers?type=country"', whole)
        self.assertIn("Countries <span>6</span>", whole)
        self.assertIn("Every subject", whole)  # the first page of the whole catalog still links every subject
        r = self.c.get("/numbers", params={"type": "country", "cat": "economy"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("<title>Economy of countries: 3 numbers with their history and source | Tally</title>", r.text)
        self.assertIn('<link rel="canonical" href="https://tallycatalog.com/numbers?type=country&amp;cat=economy">', r.text)
        self.assertIn("<th>Subject</th><th>Type</th><th>Number</th>", r.text)
        self.assertIn(">France</a>", r.text)
        self.assertNotIn(">population</a>", r.text)
        self.assertNotIn("Every subject", r.text)
        self.assertIn("Population &amp; society <span>3</span>", r.text)  # the other categories of this type, with their counts
        self.assertIn('class="flt on" href="/numbers?type=country&amp;cat=economy"', r.text)
        self.assertIn("Next.js", self.c.get("/numbers", params={"cat": "adoption"}).text)
        self.assertEqual(self.c.get("/numbers", params={"type": "planet"}).status_code, 404)
        self.assertEqual(self.c.get("/numbers", params={"type": "country", "page": 2}).status_code, 404)

    def test_the_catalog_pages(self):
        with patch("main.PER_PAGE", 4):
            first = self.c.get("/numbers", params={"type": "country"}).text
            self.assertIn('href="/numbers?type=country&amp;page=2" rel="next"', first)
            second = self.c.get("/numbers", params={"type": "country", "page": 2}).text
            self.assertIn("Page 2 of 2", second)
            self.assertIn('rel="prev"', second)
            self.assertIn(">Japan</a>", second)

    def test_filtered_views_are_in_the_site_map(self):
        with patch("main.CATALOG_VIEW_MIN", 2):
            pages = {u for u, _ in main._sitemap_parts()["pages"]}
        self.assertIn("/numbers?type=country", pages)
        self.assertIn("/numbers?cat=financials", pages)
        self.assertIn("/numbers?type=project", pages)
        self.assertNotIn("/numbers?type=country&cat=economy", pages)  # the same numbers as /numbers?cat=economy here

    def test_hubs_list_each_kind_sorted_by_any_column(self):
        r = self.c.get("/countries")
        self.assertEqual(r.status_code, 200)
        self.assertIn("<title>Countries by GDP, population and more | Tally</title>", r.text)
        self.assertLess(r.text.index(">Germany</a>"), r.text.index(">Japan</a>"))  # by GDP, the default
        self.assertLess(r.text.index(">Japan</a>"), r.text.index(">France</a>"))
        by_pop = self.c.get("/countries", params={"sort": "population"}).text
        self.assertLess(by_pop.index(">Japan</a>"), by_pop.index(">Germany</a>"))
        self.assertIn('<link rel="canonical" href="https://tallycatalog.com/countries?sort=population">', by_pop)
        self.assertIn("DEU", r.text)
        self.assertIn('href="/c/germany"', r.text)
        companies = self.c.get("/companies").text
        self.assertIn(">Apple</a>", companies)
        self.assertIn("Listed · AAPL · Electronic Computers", companies)
        self.assertIn(">Cursor</a>", companies)  # private companies stand beside listed ones
        self.assertNotIn(">Next.js</a>", companies)
        projects = self.c.get("/projects").text
        self.assertIn(">Next.js</a>", projects)
        self.assertIn("vercel/next.js", projects)
        self.assertIn(">Qwen</a>", self.c.get("/models").text)
        self.assertEqual(self.c.get("/countries", params={"sort": "height"}).status_code, 404)
        self.assertEqual(self.c.get("/countries", params={"page": 2}).status_code, 404)

    def test_hubs_are_in_the_nav_and_the_site_map(self):
        self.assertIn('<a href="/countries" style="text-decoration:none">Countries</a>', self.c.get("/numbers").text)
        pages = {u for u, _ in main._sitemap_parts()["pages"]}
        self.assertTrue({"/companies", "/countries", "/projects", "/models"} <= pages)

    def test_subject_pages_say_what_the_subject_is(self):
        apple = self.c.get("/c/apple").text
        self.assertIn('<a href="/companies" style="text-decoration:none"><span class="tbadge tb-listed">Listed company</span></a>', apple)
        self.assertIn("Ticker <b>AAPL</b>", apple)
        self.assertIn("Electronic Computers", apple)
        self.assertIn("Files annual reports on Form 10-K with the SEC", apple)
        germany = self.c.get("/c/germany").text
        self.assertIn(">Country</span>", germany)
        self.assertIn("Europe &amp; Central Asia", germany)
        self.assertIn("ISO DEU", germany)
        nxt = self.c.get("/c/next-js").text
        self.assertIn('<a href="https://github.com/vercel/next.js" rel="noopener">vercel/next.js</a> on GitHub', nxt)
        self.assertIn("also npm", nxt)
        self.assertIn('<a href="https://huggingface.co/Qwen" rel="noopener">Qwen</a> on Hugging Face', self.c.get("/c/qwen").text)
        self.assertIn(">Private company</span>", self.c.get("/c/cursor").text)
