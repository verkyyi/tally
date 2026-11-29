"""US figures read from the agencies that make them instead of FRED (free_sources AGENCIES, MACRO_AGENCY, STATE_AGENCY), the
re-sourcing command (setup_demo.py resource_macro, import_resourced), and Freddie Mac kept to its page (sources.PAGES)."""
import os
os.environ['TALLY_AUTOSYNC'] = '0'

import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from agency_fakes import Net, Resp, pop_files

import core
import db
import free_sources as fs
import sources
import taxonomy as tx


def clear():
    fs._cache.clear()
    fs._memo_store.clear()
    fs._bls_hist.clear()
    fs._bls_used[:] = ["", 0]


class Agency(unittest.TestCase):
    """Each test runs on a fake network, with no keys unless it sets one, and no waiting."""

    def setUp(self):
        clear()
        self.addCleanup(clear)
        env = {k: v for k, v in os.environ.items() if k not in ("BLS_API_KEY", "BEA_API_KEY", "EIA_API_KEY", "CENSUS_API_KEY")}
        p = patch.dict(os.environ, env, clear=True); p.start(); self.addCleanup(p.stop)
        p = patch("free_sources.time.sleep", lambda s: None); p.start(); self.addCleanup(p.stop)
        p = patch("free_sources.FRED_GAP", 0); p.start(); self.addCleanup(p.stop)

    def net(self, **fixtures):
        n = Net(**fixtures)
        for name in ("get", "post"):
            p = patch(f"free_sources.httpx.{name}", getattr(n, name)); p.start(); self.addCleanup(p.stop)
        return n


class ReaderTests(Agency):
    def test_bls_monthly_values_dated_by_the_month_without_the_annual_average(self):
        self.net(bls={"LNS14000000": [("2026-08", 4.3), ("2026-09", "-"), ("2026-10", 4.1)]})
        self.assertEqual([p[:2] for p in fs.history("free|bls|LNS14000000")], [("2026-08-01", 4.3), ("2026-10-01", 4.1)])
        r = fs.read("free|bls|LNS14000000")
        self.assertEqual((r["value"], r["as_of"], r["evidence_url"]), (4.1, "2026-10-01T00:00:00Z", "https://data.bls.gov/timeseries/LNS14000000"))
        self.assertEqual(r["quote"], "BLS series LNS14000000, period beginning 2026-10-01: 4.1")

    def test_bls_batches_without_a_key_25_series_and_10_years_a_request(self):
        ids = [f"LASST{f}0000000000003" for f in list(fs.STATE_FIPS.values())[:30]]
        n = self.net(bls={sid: [("1976-01", 5.0), ("2026-10", 4.0)] for sid in ids})
        got = fs.bls_history(ids)
        self.assertEqual(got[ids[29]], [("1976-01-01", 5.0), ("2026-10-01", 4.0)])
        posts = [a[2] for a in n.asked if a[0] == "POST"]
        self.assertEqual(len(posts), 2 * 6)  # two batches (25 + 5), each over 1976-2026 in six ten-year steps
        self.assertTrue(all(len(b["seriesid"]) <= 25 and int(b["endyear"]) - int(b["startyear"]) < 10 and "registrationkey" not in b for b in posts))
        fs.bls_history(ids)
        self.assertEqual(len([a for a in n.asked if a[0] == "POST"]), 12)  # kept: asked again, nothing is sent

    def test_bls_with_a_key_50_series_and_20_years_and_the_key_in_the_body_only(self):
        os.environ["BLS_API_KEY"] = "sekret-bls"
        ids = [f"SMS{f}000000000000001" for f in fs.STATE_FIPS.values()]
        n = self.net(bls={sid: [("1990-01", 1.0)] for sid in ids})
        fs.bls_history(ids)
        posts = [a[2] for a in n.asked if a[0] == "POST"]
        self.assertEqual([len(b["seriesid"]) for b in posts], [50, 50, 1, 1])  # 51 series from 1990: two batches, two twenty-year steps each
        self.assertTrue(all(b["registrationkey"] == "sekret-bls" for b in posts))
        self.assertFalse(any("sekret" in a[1] for a in n.asked))

    def test_bls_daily_limit_stops_asking_and_reads_nothing_partial(self):
        self.net(bls={"LNS14000000": [("1950-01", 5.0), ("2026-10", 4.1)]}, bls_limit_after=2)
        with self.assertRaises(fs.DailyLimit):
            fs.bls_history(["LNS14000000"])
        self.assertNotIn("LNS14000000", fs._bls_hist)  # half a history is not kept
        with self.assertRaises(fs.DailyLimit):
            fs._bls_post(["LNS14000000"], 2026, 2026)  # and nothing more is sent today
        self.assertEqual(fs._bls_used[1], 25)

    def test_the_weekly_round_reads_every_bls_number_in_a_few_requests(self):
        series = {sid: [("2026-09", 1.0), ("2026-10", 2.0)] for sid in fs.bls_known()}
        n = self.net(bls=series)
        for _, code in fs.STATES[:5]:
            self.assertEqual(fs.read(fs.state_spec("{}UR", code))["value"], 2.0)
        self.assertEqual(fs.read("free|bls|CUSR0000SA0")["value"], 2.0)
        self.assertEqual(len([a for a in n.asked if a[0] == "POST"]), -(-len(fs.bls_known()) // 25))  # one request per 25 series, for all of them

    def test_bea_needs_its_key_and_says_so(self):
        n = self.net(bea_nipa={"T10105": {"A191RC": [("2026Q2", 30486.0)]}})
        printed = []
        with patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
            self.assertIsNone(fs.read("free|bea|NIPA|T10105|Q|A191RC"))
        self.assertIn("needs BEA_API_KEY", printed[0])
        self.assertEqual(n.asked, [])

    def test_bea_national_and_state_tables(self):
        os.environ["BEA_API_KEY"] = "sekret-bea"
        self.net(bea_nipa={"T10105": {"A191RC": [("2026Q1", 30100.5), ("2026Q2", 30486.0)], "A191RL": [("2026Q2", 1.0)]},
                           "T20804": {"DPCERG": [("2026M10", 127.123)]}},
                 bea_regional={("SAGDP9N", "1"): {"06": [("2024", 3429343.2), ("2025", 3500000.0)], "50": [("2025", 38059.5)]}})
        self.assertEqual([p[:2] for p in fs.history("free|bea|NIPA|T10105|Q|A191RC")], [("2026-01-01", 30100.5), ("2026-04-01", 30486.0)])
        self.assertEqual(fs.history("free|bea|NIPA|T20804|M|DPCERG")[0][:2], ("2026-10-01", 127.123))
        ca = fs.history("free|bea|Regional|SAGDP9|1|CA")  # the table is named SAGDP9N here: the other name is tried
        self.assertEqual([p[:2] for p in ca], [("2024-01-01", 3429343.2), ("2025-01-01", 3500000.0)])
        self.assertEqual(ca[0][2], "https://www.bea.gov/data/gdp/gdp-state")
        self.assertEqual(fs.read("free|bea|Regional|SAGDP9|1|VT")["value"], 38059.5)

    def test_a_key_never_reaches_a_message(self):
        os.environ["BEA_API_KEY"] = "sekret-bea"
        with patch("free_sources.httpx.get", lambda url, **kw: Resp(500, "")):
            with self.assertRaises(RuntimeError) as e:
                fs._bea({"datasetname": "NIPA"})
        self.assertNotIn("sekret", str(e.exception))
        self.assertIn("UserID=…", str(e.exception))
        self.assertEqual(fs.redact("api_key=abc&x=1 registrationkey=zz"), "api_key=…&x=1 registrationkey=…")

    def test_census_population_joins_three_files_in_thousands(self):
        people = {"06": {2000: 33987977, 2009: 36961229, 2010: 37319550, 2019: 39437463, 2020: 39503200, 2025: 39355309},
                  "00": {2025: 341784857}}
        self.net(pop=pop_files(people))
        ca = fs.history("free|census|pop|CA")
        self.assertEqual([p[:2] for p in ca], [("2000-01-01", 33987.977), ("2009-01-01", 36961.229), ("2010-01-01", 37319.55),
                                               ("2019-01-01", 39437.463), ("2020-01-01", 39503.2), ("2025-01-01", 39355.309)])
        self.assertIn("July 1", ca[0][3])
        self.assertEqual(fs.read("free|census|pop|US")["value"], 341784.857)

    def test_census_h08_reads_the_constant_dollar_block(self):
        self.net(h08={"California": {2025: 100800, 2024: 103200, 2017: 90000}, "District of Columbia": {2025: 110000}, "Georgia": {2025: 75000}})
        self.assertEqual([p[:2] for p in fs.history("free|census|h08|CA")], [("2017-01-01", 90000.0), ("2024-01-01", 103200.0), ("2025-01-01", 100800.0)])
        self.assertEqual(fs.read("free|census|h08|DC")["value"], 110000.0)
        self.assertEqual(fs.read("free|census|h08|GA")["value"], 75000.0)  # "Georgia" in the table is the state

    def test_fhfa_quarters_dated_by_their_first_day(self):
        self.net(fhfa={"CA": [(1975, 1, 41.2), (2026, 3, 980.55)], "TX": [(2026, 3, 600.0)]})
        self.assertEqual([p[:2] for p in fs.history("free|fhfa|state|CA")], [("1975-01-01", 41.2), ("2026-07-01", 980.55)])

    def test_federal_reserve_packages_months_weeks_and_a_scale(self):
        self.net(frb={"H15": {"RIFSPFF_N.M": {"2026-09": 3.75, "2026-10": 3.88}, "RIFLGFCY10_N.M": {"2026-10": 4.99}},
                      "G19": {"DTCTL.M": {"2026-09": 5224415.99}}, "H41": {"RESPPMA_N.WW": {"2026-11-18": 6741452, "2026-11-25": 6732044}}})
        self.assertEqual([p[:2] for p in fs.history("free|frb|H15|RIFSPFF_N.M")], [("2026-09-01", 3.75), ("2026-10-01", 3.88)])
        self.assertEqual(fs.read("free|frb|G19|DTCTL.M|0.001")["value"], 5224.41599)  # a scale, when a unit needs one
        self.assertEqual(fs.agency_for("TOTALSL")[0], "free|frb|G19|DTCTL.M")  # FRED and G.19 both give millions
        w = fs.read("free|frb|H41|RESPPMA_N.WW")
        self.assertEqual((w["value"], w["as_of"]), (6732044, "2026-11-25T00:00:00Z"))
        self.assertIn("period ending 2026-11-25", w["quote"])
        self.assertIsNone(fs.read("free|frb|H15|NOPE"))

    def test_treasury_yields_averaged_by_month_and_the_current_month_left_out(self):
        this = int(fs.time.strftime("%Y"))
        month = fs.time.strftime("%m")
        self.net(yields={1990: [("01/02/1990", 7.87, 7.94), ("01/03/1990", 7.98, 7.99)],
                         this: [(f"{month}/02/{this}", 1.0, 1.0)]})
        got = fs.history("free|treasury|yield|10 Yr")
        self.assertEqual(got[0][:2], ("1990-01-01", 7.97))  # (7.94 + 7.99) / 2, to two decimals
        self.assertEqual(len(got), 1)

    def test_treasury_debt_last_day_of_each_whole_quarter_in_millions(self):
        self.net(debt=[("1993-04-01", 4225873987843.85), ("1993-06-30", 4351999999999.99), ("1993-07-01", 4352000000000.00), ("1993-09-30", 4411488883139.38)])
        self.assertEqual([p[:2] for p in fs.history("free|treasury|debt")], [("1993-04-01", 4352000), ("1993-07-01", 4411489)])

    def test_eia_needs_its_key_then_reads_months_and_weeks(self):
        n = self.net(eia={"RWTC": [("2026-09", 64.1), ("2026-10", 61.2)], "EMM_EPMR_PTE_NUS_DPG": [("2026-11-24", 3.05)]})
        self.assertIsNone(fs.read("free|eia|petroleum/pri/spt|RWTC|monthly"))
        os.environ["EIA_API_KEY"] = "sekret-eia"
        self.assertEqual(fs.read("free|eia|petroleum/pri/spt|RWTC|monthly")["as_of"], "2026-10-01T00:00:00Z")
        g = fs.read("free|eia|petroleum/pri/gnd|EMM_EPMR_PTE_NUS_DPG|weekly")
        self.assertEqual((g["value"], g["as_of"]), (3.05, "2026-11-24T00:00:00Z"))
        self.assertTrue(g["evidence_url"].startswith("https://www.eia.gov/dnav/pet/hist/"))
        self.assertEqual(len(n.asked), 2)

    def test_labor_department_claims_by_week(self):
        self.net(claims=[("01/07/1967", 208000), ("11/21/2026", 216000)])
        self.assertEqual([p[:2] for p in fs.history("free|dol|claims")], [("1967-01-07", 208000.0), ("2026-11-21", 216000.0)])

    def test_freddie_mac_rate_is_read_and_kept_to_its_page(self):
        self.net(pmms=[("4/2/1971", 7.33), ("11/25/2026", 6.12)])
        r = fs.read("free|freddie|pmms30")
        self.assertEqual((r["value"], r["as_of"], r["evidence_url"]), (6.12, "2026-11-25T00:00:00Z", "https://www.freddiemac.com/pmms"))
        self.assertEqual(sources.status(r["evidence_url"]), "pages")
        self.assertTrue(sources.readable(r["evidence_url"]))
        self.assertFalse(sources.open_data(r["evidence_url"]))
        self.assertTrue(sources.open_data("https://data.bls.gov/timeseries/LNS14000000"))

    def test_fred_is_not_read_for_the_record_only_compared(self):
        self.net(fred={"UNRATE": [("2026-08-01", "4.3"), ("2026-09-01", "."), ("2026-10-01", "4.1")]})
        self.assertIsNone(fs.read("free|fred|UNRATE"))
        self.assertEqual(fs.history("free|fred|UNRATE"), [])
        self.assertEqual([p[:2] for p in fs.fred_points("UNRATE")], [("2026-08-01", 4.3), ("2026-10-01", 4.1)])


class MappingTests(unittest.TestCase):
    def test_every_national_series_has_its_agency_but_one(self):
        missing = [sid for sid, *_ in fs.FRED if sid not in fs.MACRO_AGENCY]
        self.assertEqual(missing, ["MSPUS"])
        for sid, (spec, _) in fs.MACRO_AGENCY.items():
            self.assertIn(spec.split("|")[1], fs.AGENCIES, sid)
        self.assertEqual(fs.agency_for("MORTGAGE30US")[0], "free|freddie|pmms30")
        self.assertEqual(fs.agency_for("UNRATE"), ("free|bls|LNS14000000", ""))
        self.assertIsNone(fs.agency_for("MSPUS"))

    def test_every_state_series_has_its_agency(self):
        self.assertEqual(set(fs.STATE_AGENCY), {pat for pat, *_ in fs.STATE_SERIES})
        self.assertEqual(len(fs.STATE_OF_SKILL), 51 * len(fs.STATE_SERIES))
        self.assertEqual(fs.agency_for("CAUR")[0], "free|bls|LASST060000000000003")
        self.assertEqual(fs.agency_for("DCNA")[0], "free|bls|SMS11000000000000001")
        self.assertEqual(fs.agency_for("MEHOINUSGAA672N")[0], "free|census|h08|GA")
        self.assertEqual(fs.agency_for("WYSTHPI")[0], "free|fhfa|state|WY")
        self.assertEqual(fs.agency_for("TXRGSP")[0], "free|bea|Regional|SAGDP9|1|TX")

    def test_a_number_is_a_state_or_the_country_by_its_agency_skill(self):
        self.assertEqual(fs.state_of("free|bls|LASST060000000000003"), "CA")
        self.assertEqual(fs.state_of("free|census|pop|DC"), "DC")
        self.assertIsNone(fs.state_of("free|bls|LNS14000000"))
        self.assertIsNone(fs.state_of("free|census|pop|US"))
        self.assertEqual(tx.subject_type([("free|fhfa|state|CA", "fred:STSTHPI", "California · house price index")]), "state")
        self.assertEqual(tx.subject_type([("free|bls|LNS14000000", "fred:UNRATE", "United States · unemployment rate")]), "country")
        self.assertEqual(tx._attributes("state", [("free|bls|SMS06000000000000001", "", "California · nonfarm payroll employment")]), {"code": "CA"})

    def test_where_a_value_comes_from_names_the_agency(self):
        self.assertEqual(tx.provenance("free|bls|CUSR0000SA0", "BLS series CUSR0000SA0, period beginning 2026-10-01: 337.476"), "BLS Oct 2026")
        self.assertEqual(tx.provenance("free|frb|H41|RESPPMA_N.WW", "x, period ending 2026-11-25: 6,732,044"), "Federal Reserve Nov 2026")

    def test_which_need_a_key(self):
        self.assertEqual(fs.needs_key("free|bea|NIPA|T10105|Q|A191RC"), "BEA_API_KEY")
        self.assertEqual(fs.needs_key("free|eia|petroleum/pri/spt|RWTC|monthly"), "EIA_API_KEY")
        self.assertEqual(fs.needs_key("free|census|eits|marts|44X72|SM|yes"), "CENSUS_API_KEY")
        self.assertEqual(fs.needs_key("free|census|pop|CA"), "")
        self.assertEqual(fs.needs_key("free|bls|LNS14000000"), "")


def add(title, company, skill, points, unit="percent", live=None):
    """A number read through FRED, as the record holds them: its copied history and, optionally, a live reading."""
    mid, _ = db.run("INSERT INTO metrics(question, title, kind, unit, company, skill, curated, created_at, source_url) VALUES(?,?,?,?,?,?,1,?,?)",
                    (title + "?", title, "direct", unit, company, skill, "2026-01-01T00:00:00Z", "https://fred.stlouisfed.org/series/x"))
    for d, v in points:
        db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
               (mid, v, d + "T00:00:00Z", "source_history", f"FRED series x, period beginning {d}", "https://fred.stlouisfed.org/series/x"))
    if live:
        db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
               (mid, live[1], live[0] + "T00:00:00Z", "monitor", f"FRED series x, period beginning {live[0]}: {live[1]}", "https://fred.stlouisfed.org/series/x"))
        db.run("INSERT INTO changes(metric_id, before, after, at, origin, kind, url) VALUES(?,?,?,?,?,?,?)", (mid, "4.3", str(live[1]), db.now(), "monitor", "value_changed", "https://fred.stlouisfed.org/series/x"))
    return mid


class ResourceCommandTests(Agency):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        self.unrate = add("United States · unemployment rate", "United States", "free|fred|UNRATE", [("2026-08-01", 4.3), ("2026-09-01", 4.2)], live=("2026-10-01", 4.1))
        self.caur = add("California · unemployment rate", "California", "free|fred|CAUR", [("2026-09-01", 5.1), ("2026-10-01", 5.0)])
        self.gdp = add("United States · gross domestic product", "United States", "free|fred|GDP", [("2026-04-01", 30486.0)], "USD bn")
        self.mspus = add("United States · median home sale price", "United States", "free|fred|MSPUS", [("2026-04-01", 410800.0)], "USD")
        self.n = self.net(bls={"LNS14000000": [("2026-08", 4.3), ("2026-09", 4.2), ("2026-10", 4.1)],
                               "LASST060000000000003": [("2026-09", 5.1), ("2026-10", 5.2)]},
                          fred={"UNRATE": [("2026-08-01", "4.3"), ("2026-09-01", "4.2"), ("2026-10-01", "4.1")],
                                "CAUR": [("2026-09-01", "5.1"), ("2026-10-01", "5.0")], "GDP": [("2026-04-01", "30486.0")]})

    def run_cmd(self, *args):
        import setup_demo
        out = []
        with patch.object(sys, "argv", ["x", *args]), patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))), patch("setup_demo.time.sleep", lambda s: None):
            getattr(setup_demo, args[0])()
        return "\n".join(out)

    def test_dry_run_reports_agreement_and_flags_and_writes_nothing(self):
        before = db.q("SELECT * FROM observations ORDER BY id")
        out = self.run_cmd("resource_macro", "--report", self.tmp + "/r.tsv")
        self.assertIn("UNRATE | United States · unemployment rate | free|bls|LNS14000000 | 3 | 0 | 2026-10-01 4.1 | 2026-10-01 4.1 | ok", out)
        self.assertIn("CAUR", out)
        self.assertIn("LATEST DIFFERS; 1 of 2 dates differ", out)
        self.assertIn("2026-10-01 FRED 5 vs 5.2", out)
        self.assertIn("BEA_API_KEY is not set", out)
        self.assertIn("GDP | United States · gross domestic product | free|bea|NIPA|T10105|Q|A191RC | 0 | 0 | 2026-04-01 30486 | NOT READ", out)
        self.assertIn("MSPUS | United States · median home sale price | NO AGENCY SOURCE", out)
        self.assertIn("numbers: 4 | clean: 1 | flagged: 1 | not read: 1 | no agency source: 1", out)
        self.assertIn("dry run: nothing written", out)
        self.assertEqual(db.q("SELECT * FROM observations ORDER BY id"), before)
        self.assertEqual(db.one("SELECT skill FROM metrics WHERE id=?", (self.unrate,))["skill"], "free|fred|UNRATE")
        with open(self.tmp + "/r.tsv") as f:
            rows = f.read().splitlines()
        self.assertEqual(rows[0].split("\t")[:3], ["fred_id", "title", "agency_skill"])
        self.assertEqual(len(rows), 5)
        self.assertEqual(len([a for a in self.n.asked if "fred.stlouisfed.org" in a[1]]), 3)  # FRED asked, to compare, for each number with an agency source

    def test_write_switches_each_number_and_drops_every_fred_point(self):
        out = self.run_cmd("resource_macro", "--write", "--out", self.tmp + "/b.json")
        self.assertIn("switched to their agency: 2 | left as they are: 2", out)
        self.assertFalse([a for a in self.n.asked if "fred.stlouisfed.org" in a[1]])  # writing compares with the stored points: FRED is not asked
        m = core.metric(self.unrate)
        self.assertEqual((m["skill"], m["source_url"]), ("free|bls|LNS14000000", "https://data.bls.gov/timeseries/LNS14000000"))
        self.assertEqual((m["question"], m["unit"]), fs.definition("UNRATE"))  # a national number takes its wording from free_sources.FRED
        self.assertEqual(core.metric(self.caur)["question"], "California · unemployment rate?")  # a state's is left as it is
        obs = db.q("SELECT value, as_of, origin, evidence_url, quote FROM observations WHERE metric_id=? ORDER BY as_of", (self.unrate,))
        self.assertEqual([(o["value"], o["origin"]) for o in obs], [(4.3, "source_history"), (4.2, "source_history"), (4.1, "run_now")])
        self.assertEqual(obs[-1]["quote"], "BLS series LNS14000000, period beginning 2026-10-01: 4.1")
        self.assertFalse(db.q("SELECT 1 FROM observations WHERE evidence_url LIKE '%fred.stlouisfed%' AND metric_id IN (?,?)", (self.unrate, self.caur)))
        self.assertEqual(db.one("SELECT url FROM changes WHERE metric_id=?", (self.unrate,))["url"], "https://data.bls.gov/timeseries/LNS14000000")
        self.assertEqual([p["value"] for p in core.series(self.caur)], [5.1, 5.2])
        self.assertEqual(core.metric(self.gdp)["skill"], "free|fred|GDP")  # not read (no key): left as it was
        self.assertEqual(core.metric(self.mspus)["skill"], "free|fred|MSPUS")
        with open(self.tmp + "/b.json") as f:
            self.assertEqual(len(json.load(f)["resourced"]), 2)
        again = self.run_cmd("resource_macro", "--write")  # run again: the switched numbers are no longer FRED's
        self.assertIn("numbers: 2 |", again)

    def test_import_resourced_brings_the_switch_to_another_database(self):
        self.run_cmd("resource_macro", "--write", "--out", self.tmp + "/b.json")
        with patch('db.DB_PATH', self.tmp + '/live.db'):
            db.init()
            live = add("California · unemployment rate", "California", "free|fred|CAUR", [("2026-09-01", 5.1)], live=("2026-10-01", 5.0))
            other = add("United States · unemployment rate", "United States", "free|fred|UNRATE", [("2026-09-01", 4.2)])
            out = self.run_cmd("import_resourced", self.tmp + "/b.json")
            self.assertIn("2 numbers in the file | here: 2", out)
            self.assertEqual(core.metric(live)["skill"], "free|fred|CAUR")  # without --write nothing changes
            self.run_cmd("import_resourced", self.tmp + "/b.json", "--write")
            self.assertEqual(core.metric(live)["skill"], "free|bls|LASST060000000000003")
            self.assertEqual([(p["value"], p["origin"]) for p in core.series(live)], [(5.1, "source_history"), (5.2, "run_now")])
            self.assertEqual(core.metric(other)["skill"], "free|bls|LNS14000000")

    def test_only_the_named_series(self):
        out = self.run_cmd("resource_macro", "--stored", "unrate")
        self.assertIn("numbers: 1 |", out)
        self.assertFalse([a for a in self.n.asked if "fred.stlouisfed.org" in a[1]])


class MacroCommandTests(Agency):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()

    def test_new_us_numbers_come_from_the_agencies_and_keyless_ones_are_named(self):
        import setup_demo
        self.net(bls={s.split("|")[2]: [("2026-10", 1.5)] for s, _ in fs.MACRO_AGENCY.values() if s.startswith("free|bls|")},
                 frb={"H15": {"RIFSPFF_N.M": {"2026-10": 3.88}, "RIFLGFCY10_N.M": {"2026-10": 4.99}, "RIFLGFCY02_N.M": {"2026-10": 4.6}},
                      "H6": {"M2.M": {"2026-10": 23532.8}}, "G19": {"DTCTL.M": {"2026-09": 5224415.99}}, "H41": {"RESPPMA_N.WW": {"2026-11-25": 6732044}},
                      "G17": {"IP.B50001.S": {"2026-10": 102.2}}},
                 debt=[("2026-06-30", 4.0e13)], claims=[("11/21/2026", 216000)], pmms=[("11/25/2026", 6.12)])
        out = []
        with patch.object(sys, "argv", ["x", "macro", "us"]), patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            setup_demo.macro()
        skills = {m["skill"] for m in db.q("SELECT skill FROM metrics")}
        self.assertFalse([s for s in skills if s.startswith("free|fred|")])
        self.assertIn("free|bls|CUSR0000SA0", skills)
        self.assertIn("free|freddie|pmms30", skills)
        self.assertEqual(len(skills), 7 + 7 + 3)  # BLS 7, the Board 7, Treasury debt, claims, Freddie Mac
        done = next(o for o in out if o.startswith("US agencies done"))
        for sid in ("GDP (BEA_API_KEY not set)", "MCOILWTICO (EIA_API_KEY not set)", "RSAFS (CENSUS_API_KEY not set)", "MSPUS (no agency source)"):
            self.assertIn(sid, done)


class OpenDataTests(unittest.TestCase):
    """A number from Freddie Mac shows on its page and stays out of every open-data answer."""

    def setUp(self):
        import main
        from fastapi.testclient import TestClient
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}); p.start(); self.addCleanup(p.stop)
        db.init()
        main._bulk["at"] = 0.0
        self.addCleanup(main._bulk.update, at=0.0)
        self.mid, _ = db.run("INSERT INTO metrics(question, title, kind, unit, company, skill, curated, created_at, source_url) VALUES(?,?,?,?,?,?,1,?,?)",
                             ("What is the average 30-year fixed mortgage rate in the US (Freddie Mac)?", "United States · 30-year mortgage rate", "direct", "percent",
                              "United States", "free|freddie|pmms30", "2026-01-01T00:00:00Z", "https://www.freddiemac.com/pmms"))
        for d, v, origin in (("2026-11-19", 6.2, "source_history"), ("2026-11-25", 6.12, "run_now")):
            db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
                   (self.mid, v, d + "T00:00:00Z", origin, "Freddie Mac PMMS", "https://www.freddiemac.com/pmms"))
        self.other, _ = db.run("INSERT INTO metrics(question, title, kind, unit, company, skill, curated, created_at) VALUES(?,?,?,?,?,?,1,?)",
                               ("What is the US unemployment rate?", "United States · unemployment rate", "direct", "percent", "United States", "free|bls|LNS14000000", "2026-01-01T00:00:00Z"))
        db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
               (self.other, 4.1, "2026-10-01T00:00:00Z", "run_now", "BLS", "https://data.bls.gov/timeseries/LNS14000000"))
        self.c, self.main = TestClient(main.app), main

    def test_kept_out_of_json_csv_and_bulk_files(self):
        d = self.c.get(f"/n/{self.mid}.json").json()
        self.assertIsNone(d["value"])
        self.assertEqual(d["history"], [])
        self.assertNotIn("6.12", self.c.get(f"/n/{self.mid}/history.csv").text)
        self.assertNotIn("mortgage", self.c.get("/data/numbers.csv").text)
        self.assertNotIn("6.12", self.c.get("/data/history.csv").text)
        self.assertIn("unemployment", self.c.get("/data/numbers.csv").text)

    def test_kept_out_of_the_agent_tools_and_search(self):
        self.assertTrue(self.main._withheld(core.metric(self.mid)))
        self.assertFalse(self.main._withheld(core.metric(self.other)))
        d = self.main._mcp_number({"id": self.mid})
        self.assertIsNone(d["value"])
        c = self.main._mcp_company({"name": "United States"})
        vals = {n["title"]: n["value"] for n in c["numbers"]}
        self.assertIsNone(vals["United States · 30-year mortgage rate"])
        self.assertEqual(vals["United States · unemployment rate"], 4.1)

    def test_still_shown_on_its_page(self):
        page = self.c.get(f"/n/{self.mid}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("6.12", page.text)


if __name__ == "__main__":
    unittest.main()
