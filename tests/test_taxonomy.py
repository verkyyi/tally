import os
os.environ['TALLY_AUTOSYNC'] = '0'

import tempfile
import unittest
from unittest.mock import patch

import db
import taxonomy as tx


def add(title, company, skill=None, template_id=None):
    return db.run("INSERT INTO metrics(question, title, kind, company, skill, template_id, created_at) VALUES(?,?,?,?,?,?,?)",
                  (title + "?", title, "direct", company, skill, template_id, db.now()))


class TypeTests(unittest.TestCase):
    """A subject's type comes from the sources of its numbers, never from a label."""

    def test_filings_and_statistics_decide(self):
        self.assertEqual(tx.subject_type([("free|sec|0000320193|us-gaap:Revenues|a|USD", "stock:annual revenue", "Apple · annual revenue"),
                                          ("free|gh|apple/swift|stargazers_count", "github_stars", "Apple · GitHub stars")]), "listed")
        self.assertEqual(tx.subject_type([("free|wb|NY.GDP.MKTP.CD|DEU", "", "Germany · GDP")]), "country")
        self.assertEqual(tx.subject_type([("free|fred|CPIAUCSL", "", "United States · consumer price index (CPI-U)")]), "country")

    def test_packs(self):
        self.assertEqual(tx.subject_type([("", "acc_batch", "Techstars · companies in the current batch")]), "accelerator")
        self.assertEqual(tx.subject_type([("free|yc|tags|ai", "yc_tag:ai", "YC · AI companies")]), "accelerator")
        self.assertEqual(tx.subject_type([("funding_rounds", "sector_rounds", "AI agents · funding rounds this month")]), "sector")
        self.assertEqual(tx.subject_type([("", "inv_fund", "a16z · latest fund size")]), "investor")

    def test_research_makes_a_company_registries_a_project_or_model(self):
        stars = ("free|gh|getcursor/cursor|stargazers_count", "github_stars", "Cursor · GitHub stars")
        self.assertEqual(tx.subject_type([stars, ("valuation", "valuation", "Cursor · latest valuation")]), "private")
        self.assertEqual(tx.subject_type([stars]), "project")
        self.assertEqual(tx.subject_type([("", "", "DocuSeal · GitHub stars")]), "project")  # researched stars are still stars
        self.assertEqual(tx.subject_type([("free|crates|syn", "", "syn · crates.io downloads, weekly")]), "project")
        hf = [("free|hf|Qwen/Qwen3-8B|downloads", "", "Qwen · Hugging Face downloads, monthly"), ("free|hf|Qwen/Qwen3-8B|likes", "", "Qwen · Hugging Face likes")]
        self.assertEqual(tx.subject_type(hf), "model")
        self.assertEqual(tx.subject_type(hf + [("free|gh|qdrant/qdrant|stargazers_count", "", "Qdrant · GitHub stars")]), "project")  # a repository makes it a project
        self.assertEqual(tx.subject_type([("", "", "Acme · customers")]), "private")


class CategoryTests(unittest.TestCase):
    def test_what_a_number_measures(self):
        cases = {"Apple · annual revenue": "financials", "Apple · quarterly operating income (loss)": "financials", "Apple · annual diluted earnings per share": "financials",
                 "Apple · shares outstanding": "financials", "Apple · total assets": "financials", "Apple · market capitalization": "financials",
                 "OpenAI · latest valuation": "funding", "Cursor · latest round size": "funding", "a16z · latest fund size": "funding",
                 "Anduril · open roles, all teams": "hiring", "Airtable · headcount": "hiring", "Acme · employee count": "hiring",
                 "Cursor · entry plan price": "pricing", "Tavily · App Store rating": "pricing", "Cursor · launches this quarter": "pricing",
                 "vLLM · GitHub stars": "adoption", "syn · crates.io downloads, weekly": "adoption", "Qwen · Hugging Face likes": "adoption",
                 "nginx · Docker Hub pulls": "adoption", "YC · AI companies": "other", "YC · Productivity companies": "other"}
        for title, cat in cases.items():
            self.assertEqual(tx.category(title), cat, title)

    def test_a_countrys_numbers_are_economy_or_society(self):
        for title, cat in {"Germany · GDP": "economy", "Germany · inflation rate": "economy", "United States · 10-year Treasury yield": "economy",
                           "United States · federal reserve total assets": "economy", "United States · job openings": "economy",
                           "United States · median home sale price": "economy", "Germany · population": "society", "Germany · life expectancy": "society",
                           "Germany · fertility rate": "society", "Germany · internet users": "society", "Germany · urban population share": "society"}.items():
            self.assertEqual(tx.category(title, country=True), cat, title)


class BuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        tx._cache.update(key=None, v=None, checked=0.0)

    def test_subjects_attributes_and_counts(self):
        add("Apple · annual revenue", "Apple", "free|sec|0000320193|us-gaap:Revenues|a|USD", "stock:annual revenue")
        db.run("INSERT INTO aliases(alias, subject, kind) VALUES('aapl','Apple','ticker')")
        db.run("INSERT INTO sectors(subject, cik, sic, label) VALUES('Apple','0000320193','3571','Electronic Computers')")
        add("Germany · GDP", "Germany", "free|wb|NY.GDP.MKTP.CD|DEU")
        add("Germany · population", "Germany", "free|wb|SP.POP.TOTL|DEU")
        add("Next.js · GitHub stars", "Next.js", "free|gh|vercel/next.js|stargazers_count")
        add("Next.js · npm downloads, weekly", "Next.js", "free|npm|next")
        add("Qwen · Hugging Face likes", "Qwen", "free|hf|Qwen/Qwen3-8B|likes")
        v = tx.get()
        self.assertEqual(tx.of("Apple"), {"type": "listed", "n": 1, "ticker": "AAPL", "industry": "Electronic Computers"})
        self.assertEqual(tx.chips(tx.of("Apple")), ["Listed", "AAPL", "Electronic Computers"])
        self.assertEqual(tx.of("Germany")["iso"], "DEU")
        self.assertEqual((tx.of("Next.js")["registry"], tx.of("Next.js")["repo"], tx.of("Next.js")["also"]), ("GitHub", "vercel/next.js", ["npm"]))
        self.assertEqual((tx.type_of("Qwen"), tx.of("Qwen")["repo"]), ("model", "Qwen"))
        self.assertEqual(v["counts"][("country", "economy")], 1)
        self.assertEqual(v["counts"][("country", "society")], 1)
        self.assertEqual(v["counts"][("project", "adoption")], 2)
        self.assertIsNone(tx.of("Nobody"))

    def test_kept_until_the_numbers_change(self):
        add("Germany · GDP", "Germany", "free|wb|NY.GDP.MKTP.CD|DEU")
        self.assertEqual(len(tx.get()["cats"]), 1)
        built = []
        real = tx.build
        with patch("taxonomy.build", lambda: built.append(1) or real()):
            tx.get()
            self.assertEqual(built, [])  # nothing changed, within five seconds: the copy in hand
            add("France · GDP", "France", "free|wb|NY.GDP.MKTP.CD|FRA")
            tx._cache["checked"] = 0.0
            self.assertEqual(tx.type_of("France"), "country")
            self.assertEqual(built, [1])


class ProvenanceTests(unittest.TestCase):
    """A search row says where and when its value comes from."""

    def test_each_source(self):
        self.assertEqual(tx.provenance("free|sec|0000320193|us-gaap:Revenues|a|USD", "Revenues, period ending 2026-09-26: 478,834,000,000 (10-K filed 2026-11-03)"), "10-K Sep 2026")
        self.assertEqual(tx.provenance("free|sec|0000320193|us-gaap:Revenues|q|USD", "(10-Q filed 2026-08-01)", "2026-06-28T00:00:00Z"), "10-Q Jun 2026")
        self.assertEqual(tx.provenance("free|wb|NY.GDP.MKTP.CD|DEU", "World Bank, GDP (current US$), 2025: 5,050,922,925,047"), "World Bank 2025")
        self.assertEqual(tx.provenance("free|fred|CPIAUCSL", "FRED series CPIAUCSL, period beginning 2026-10-01: 337.476"), "FRED Oct 2026")
        self.assertEqual(tx.provenance("free|npm|next", "3767910 downloads"), "npm weekly")
        self.assertEqual(tx.provenance("free|hf|Qwen/Qwen3-8B|downloads"), "Hugging Face 30 days")
        self.assertEqual(tx.provenance("free|hf|Qwen/Qwen3-8B|likes"), "Hugging Face total")
        self.assertEqual(tx.provenance("valuation", None, "2026-11-02T10:00:00Z", "https://www.techcrunch.com/x"), "techcrunch.com Nov 2026")
        self.assertIsNone(tx.provenance("", None, None, None))


class RegionTests(unittest.TestCase):
    def test_regions_by_iso_code(self):
        self.assertEqual(tx.REGIONS["DEU"], "Europe & Central Asia")
        self.assertEqual(tx.REGIONS["USA"], "North America")
        self.assertEqual(tx.REGIONS["IND"], "South Asia")
        self.assertEqual(tx.REGIONS["EGY"], "Middle East & North Africa")
        self.assertEqual(len(tx.REGIONS), 217)
