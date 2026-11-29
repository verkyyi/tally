"""The US-states lane: each state's series (free_sources.STATE_SERIES, read from its agency: STATE_AGENCY), the "US state"
type, its hub and its rankings."""
import os
os.environ['TALLY_AUTOSYNC'] = '0'

import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import core
import db
import free_sources as fs
import main
import taxonomy as tx


class Resp:
    def __init__(self, status, text=""):
        self.status_code, self.text, self.headers = status, text, {}


def csv(sid, rows):
    return "observation_date," + sid + "\n" + "\n".join(f"{d},{v}" for d, v in rows) + "\n"


def fake_fred(series):
    """httpx.get for FRED downloads: {series id: [(date, value)]}; anything else is not found."""
    asked = []

    def get(url, **kw):
        sid = url.split("id=")[-1]
        asked.append(sid)
        return Resp(200, csv(sid, series[sid])) if sid in series else Resp(404, "<html>not found</html>")
    get.asked = asked
    return get


def fresh_caches():
    fs._cache.clear()
    main._ranks.update(rows=[], at=0.0)
    main._sectors_cache.update(rows=[], at=0.0)
    main._catalog_cache.update(rows={}, at=0.0)
    main._hub_ix["of"] = None
    main._rank_index["of"] = None
    tx._cache.update(key=None, v=None, checked=0.0)


class StateSourceTests(unittest.TestCase):
    def test_fifty_states_and_dc_each_with_every_series(self):
        self.assertEqual(len(fs.STATES), 51)
        self.assertEqual(len({c for _, c in fs.STATES}), 51)
        self.assertEqual(fs.STATE_NAME["DC"], "District of Columbia")
        self.assertEqual(len(fs.STATE_OF), 51 * len(fs.STATE_SERIES))
        self.assertEqual(fs.STATE_OF["MEHOINUSCAA672N"], "CA")

    def test_which_state_a_number_is_about(self):
        self.assertEqual(fs.state_of("free|fred|CAUR"), "CA")
        self.assertEqual(fs.state_of("free|fred|TXSTHPI"), "TX")
        self.assertIsNone(fs.state_of("free|fred|UNRATE"))  # the national series
        self.assertIsNone(fs.state_of("free|fred|GDP"))
        self.assertIsNone(fs.state_of("free|wb|SP.POP.TOTL|USA"))
        self.assertIsNone(fs.state_of("valuation"))

    def test_a_state_never_shares_a_name_with_a_country(self):
        reg = [{"page": 1}, [{"id": "GEO", "name": "Georgia", "region": {"value": "Europe & Central Asia"}}]]
        with patch("free_sources._get", lambda url, ttl=0: reg):
            countries = {n for _, n in fs.countries()}
        self.assertFalse(countries & {n for n, _ in fs.STATES})

    def test_fred_reads_a_state_series_to_compare(self):
        fs._cache.clear()
        get = fake_fred({"CAUR": [("2026-09-01", "5.1"), ("2026-10-01", "5.0")]})
        with patch("free_sources.httpx.get", get), patch("free_sources.FRED_GAP", 0):
            self.assertEqual([p[:2] for p in fs.fred_points("CAUR")], [("2026-09-01", 5.1), ("2026-10-01", 5.0)])
            self.assertEqual(fs.fred_points("CAUR")[0][2], "https://fred.stlouisfed.org/series/CAUR")
        self.assertEqual(get.asked, ["CAUR"])  # read once, then kept

    def test_fred_turning_a_burst_away_is_waited_out(self):
        fs._cache.clear()
        answers = [Resp(403, "<HTML>Access Denied</HTML>"), Resp(200, csv("TXUR", [("2026-10-01", "4.4")]))]
        waits = []
        with patch("free_sources.httpx.get", lambda url, **kw: answers.pop(0)), patch("free_sources.time.sleep", waits.append):
            self.assertEqual(fs.fred_points("TXUR")[0][:2], ("2026-10-01", 4.4))
        self.assertIn(20, waits)


class StateTypeTests(unittest.TestCase):
    def test_a_states_series_make_it_a_state(self):
        self.assertEqual(tx.subject_type([("free|fred|CAUR", "fred:STUR", "California · unemployment rate")]), "state")
        self.assertEqual(tx.subject_type([("free|fred|UNRATE", "fred:UNRATE", "United States · unemployment rate"),
                                          ("free|wb|SP.POP.TOTL|USA", "wb:SP.POP.TOTL", "United States · population")]), "country")

    def test_attributes_chips_and_categories(self):
        numbers = [("free|fred|CAUR", "", "California · unemployment rate"), ("free|fred|CAPCPI", "", "California · per capita personal income")]
        self.assertEqual(tx._attributes("state", numbers), {"code": "CA"})
        self.assertEqual(tx.chips({"type": "state", "code": "CA"}), ["US state", "CA"])
        self.assertEqual(tx.TYPE_LABEL["state"], "US state")
        self.assertEqual(tx.category("California · per capita personal income", country=True), "economy")  # a state's income is not a balance sheet
        self.assertEqual(tx.category("California · population", country=True), "society")


def add(title, company, skill, value, unit="percent", as_of="2026-10-01T00:00:00Z"):
    mid, _ = db.run("INSERT INTO metrics(question, title, kind, unit, company, skill, curated, created_at) VALUES(?,?,?,?,?,?,1,?)",
                    (title + "?", title, "direct", unit, company, skill, "2026-01-01T00:00:00Z"))
    db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
           (mid, value, as_of, "monitor", f"FRED series x, period beginning {as_of[:10]}: {value}", "https://fred.stlouisfed.org/series/x"))
    return mid


class StatePagesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}); p.start(); self.addCleanup(p.stop)
        db.init()
        fresh_caches()
        self.addCleanup(fresh_caches)
        for name, code, ur, pop, gdp in (("California", "CA", 5.0, 39355.3, 3429343.2), ("Texas", "TX", 4.4, 31709.8, 2334563.1),
                                         ("Vermont", "VT", 2.6, 644.7, 38059.5), ("Georgia (US state)", "GA", 3.5, 11180.9, 760000.0)):
            add(f"{name} · unemployment rate", name, f"free|fred|{code}UR", ur)
            add(f"{name} · population", name, f"free|fred|{code}POP", pop, "thousand people", "2025-01-01T00:00:00Z")
            add(f"{name} · real GDP", name, f"free|fred|{code}RGSP", gdp, "USD mn (chained 2017)", "2025-01-01T00:00:00Z")
        for c, iso, ur in (("Germany", "DEU", 3.4), ("France", "FRA", 7.4), ("Spain", "ESP", 11.0), ("Georgia", "GEO", 13.9)):
            add(f"{c} · unemployment rate", c, f"free|wb|SL.UEM.TOTL.ZS|{iso}", ur, as_of="2025-12-31T00:00:00Z")
        add("United States · unemployment rate", "United States", "free|fred|UNRATE", 4.1)
        self.c = TestClient(main.app)

    def test_states_rank_among_states_and_countries_among_countries(self):
        ranks = {n: [main.pp.subject(t) for t in ts] for n, sl, ts in main._rankings()}
        self.assertEqual(ranks["unemployment rate (US states)"], ["California", "Texas", "Georgia (US state)", "Vermont"])
        self.assertEqual(ranks["population (US states)"][0], "California")
        self.assertEqual(set(ranks["unemployment rate"]), {"Georgia", "Spain", "France", "United States", "Germany"})
        page = self.c.get("/top/unemployment-rate-us-states")
        self.assertEqual(page.status_code, 200)
        self.assertIn("<title>States ranked by unemployment rate | Tally</title>", page.text)
        self.assertIn("4 states ranked by unemployment rate", page.text)
        self.assertNotIn("Texas", self.c.get("/top/unemployment-rate").text)

    def test_the_states_hub(self):
        r = self.c.get("/states")
        self.assertEqual(r.status_code, 200)
        self.assertIn("<h1 style=\"margin-top:6px\">US states</h1>", r.text)
        t = r.text
        self.assertLess(t.index(">California</a>"), t.index(">Texas</a>"))
        self.assertLess(t.index(">Texas</a>"), t.index(">Vermont</a>"))
        self.assertIn("39.36M", t)  # thousands of people, shown whole
        self.assertIn("$3.43T", t)  # millions of dollars, shown whole
        self.assertIn('href="/top/unemployment-rate-us-states"', t)  # each column's ranking is the states' own
        self.assertNotIn(">Germany</a>", t)
        by_ur = self.c.get("/states", params={"sort": "unemployment"}).text
        self.assertLess(by_ur.index(">California</a>"), by_ur.index(">Vermont</a>"))
        self.assertNotIn(">California</a>", self.c.get("/countries").text)
        self.assertIn(">United States</a>", self.c.get("/countries").text)  # the national series stay a country's

    def test_a_states_page_places_it_among_states(self):
        r = self.c.get("/c/texas")
        self.assertEqual(r.status_code, 200)
        self.assertIn('<span class="tbadge tb-state">US state</span>', r.text)
        self.assertIn('<a href="/states" style="text-decoration:none">', r.text)
        self.assertIn("<h2>Among US states</h2>", r.text)
        self.assertIn('<a href="/top/population-us-states"><b>#2 of 4</b> by population</a>', r.text)
        self.assertIn('<a href="/top/unemployment-rate-us-states"><b>#2 of 4</b> by unemployment rate</a>', r.text)
        self.assertLess(r.text.index("by population"), r.text.index("by unemployment rate"))
        self.assertIn("Similar in size:", r.text)
        self.assertIn(">California</a>", r.text)
        self.assertEqual(tx.type_of("Georgia"), "country")
        self.assertEqual(tx.type_of("Georgia (US state)"), "state")
        self.assertEqual(tx.type_of("United States"), "country")

    def test_search_suggestions_say_it_is_a_state(self):
        b = self.c.get("/api/suggest", params={"q": "texas"}).json()["boards"][0]
        self.assertEqual((b["type"], b["chips"]), ("state", ["US state", "TX"]))
        found = {n["title"] for n in self.c.get("/api/suggest", params={"q": "state unemployment rate"}).json()["numbers"]}
        self.assertTrue({"California · unemployment rate", "Texas · unemployment rate", "Vermont · unemployment rate"} <= found)
        self.assertNotIn("Germany · unemployment rate", found)

    def test_states_are_in_the_nav_and_the_site_map(self):
        self.assertIn('<a href="/states" style="text-decoration:none">US states</a>', self.c.get("/numbers").text)
        pages = {u for u, _ in main._sitemap_parts()["pages"]}
        self.assertIn("/states", pages)
        self.assertIn("/top/unemployment-rate-us-states", pages)


class StatesCommandTests(unittest.TestCase):
    def setUp(self):
        from test_agencies import clear
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        clear()
        self.addCleanup(clear)
        p = patch.dict(os.environ, {"BEA_API_KEY": "test-key"}); p.start(); self.addCleanup(p.stop)
        p = patch("free_sources.time.sleep", lambda s: None); p.start(); self.addCleanup(p.stop)

    def net(self, code="VT", fips="50", name="Vermont", skip=()):
        """Every agency answering for one state, two years each; an agency named in skip has nothing for it."""
        from agency_fakes import Net, pop_files
        n = Net(bls={} if "bls" in skip else {f"LASST{fips}0000000000003": [("2024-01", 1.5), ("2025-01", 2.5)], f"SMS{fips}000000000000001": [("2024-01", 1.5), ("2025-01", 2.5)]},
                bea_regional={} if "bea" in skip else {("SAGDP9", "1"): {fips: [("2024", 1.5), ("2025", 2.5)]}, ("SAINC1", "3"): {fips: [("2024", 1.5), ("2025", 2.5)]}},
                pop=pop_files({fips: {2024: 1500, 2025: 2500}}), h08={name: {2024: 1.5, 2025: 2.5}},
                fhfa={} if "fhfa" in skip else {code: [(2024, 1, 1.5), (2025, 1, 2.5)]})
        for verb in ("get", "post"):
            p = patch(f"free_sources.httpx.{verb}", getattr(n, verb)); p.start(); self.addCleanup(p.stop)
        return n

    def test_creates_every_series_of_a_state_with_its_history(self):
        import setup_demo
        n = self.net()
        with patch.object(sys, "argv", ["x", "states", "vt"]):
            setup_demo.states()
            asked = len(n.asked)
            setup_demo.states()  # again: nothing new
        ms = {m["title"]: m for m in db.q("SELECT * FROM metrics")}
        self.assertEqual(len(ms), len(fs.STATE_SERIES))
        ur = ms["Vermont · unemployment rate"]
        self.assertEqual((ur["company"], ur["skill"], ur["unit"], ur["template_id"]), ("Vermont", "free|bls|LASST500000000000003", "percent", "fred:STUR"))
        self.assertEqual(ur["source_url"], "https://data.bls.gov/timeseries/LASST500000000000003")
        self.assertEqual(ur["question"], "What is the unemployment rate in Vermont, seasonally adjusted (BLS)?")
        self.assertEqual(ms["Vermont · real GDP"]["skill"], "free|bea|Regional|SAGDP9|1|VT")
        self.assertEqual(ms["Vermont · real GDP"]["unit"], "USD mn (chained 2017)")
        self.assertEqual([p["value"] for p in core.series(ur["id"])], [1.5, 2.5])
        self.assertEqual([p["value"] for p in core.series(ms["Vermont · population"]["id"])], [1.5, 2.5])  # people, in thousands
        self.assertFalse([m for m in ms.values() if "fred" in (m["skill"] or "") or "fred" in (m["source_url"] or "")])
        self.assertEqual(db.one("SELECT COUNT(*) n FROM recipes")["n"], len(fs.STATE_SERIES))
        self.assertEqual(len(n.asked), asked)  # the second run's reads were all kept from the first
        self.assertEqual(len([a for a in n.asked if a[0] == "POST"]), 6)  # both BLS series together, ten years a request from 1976: six requests in all

    def test_a_series_the_agency_lacks_is_reported_not_guessed(self):
        import setup_demo
        self.net("WY", "56", "Wyoming", skip=("fhfa",))
        out = []
        with patch.object(sys, "argv", ["x", "states", "WY"]), patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            setup_demo.states()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM metrics")["n"], len(fs.STATE_SERIES) - 1)
        self.assertIn("not read: free|fhfa|state|WY", out[-1])

    def test_without_a_bea_key_its_series_are_skipped_and_named(self):
        import setup_demo
        self.net()
        out = []
        with patch.dict(os.environ, {"BEA_API_KEY": ""}), patch.object(sys, "argv", ["x", "states", "VT"]), patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            setup_demo.states()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM metrics")["n"], len(fs.STATE_SERIES) - 2)
        self.assertIn("needs BEA_API_KEY", "\n".join(out))
        self.assertIn("not read: free|bea|Regional|SAGDP9|1|VT free|bea|Regional|SAINC1|3|VT", out[-1])

    def test_an_unknown_code_stops_before_anything_is_read(self):
        import setup_demo
        with patch.object(sys, "argv", ["x", "states", "ZZ"]), self.assertRaises(SystemExit):
            setup_demo.states()


if __name__ == "__main__":
    unittest.main()
