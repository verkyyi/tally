import os
os.environ['TALLY_AUTOSYNC'] = '0'

import base64
import json
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import db
import demand
import growth
import main

BROWSER = {"user-agent": "Mozilla/5.0 (Macintosh) Safari/605", "accept-language": "en-US", "sec-fetch-mode": "navigate"}


class GrowthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        main._years.update(at=0.0, set=set())
        self.c = TestClient(main.app)

    def landings(self):
        return {(r["path"], r["ref"]): r["n"] for r in db.q("SELECT path, ref, n FROM landings")}

    def test_landings_keep_the_exact_page_from_other_sites_and_assistants_only(self):
        self.c.get("/privacy", headers={**BROWSER, "referer": "https://www.google.com/"})
        self.c.get("/privacy", headers={**BROWSER, "referer": "https://www.google.com/"})
        self.c.get("/terms", headers={"user-agent": "Mozilla/5.0 AppleWebKit/537.36; compatible; ChatGPT-User/1.0; +https://openai.com/bot"})
        self.c.get("/terms", headers={"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"})
        self.c.get("/terms", headers=BROWSER)  # direct
        self.c.get("/compare?a=1&b=2", headers={**BROWSER, "referer": "https://www.google.com/"})  # never reached from a search result
        self.assertEqual(self.landings(), {("/privacy", "www.google.com"): 2, ("/terms", "bot:chatgpt-user"): 1})

    def test_a_browser_user_agent_without_browser_headers_is_a_scraper(self):
        self.c.get("/privacy", headers={"user-agent": BROWSER["user-agent"], "referer": "https://www.google.com/"})
        self.c.get("/privacy", headers={**BROWSER, "referer": "https://www.google.com/"})
        people = {r["ref"]: r["n"] for r in db.q("SELECT ref, SUM(n) n FROM visits WHERE path='*visitors' GROUP BY ref")}
        self.assertEqual(people, {"www.google.com": 1})
        self.assertEqual(self.landings(), {("/privacy", "www.google.com"): 1})

    def test_a_second_page_counts_once_under_the_site_the_visitor_came_from(self):
        main._seen.update(day="", ids={})
        self.c.get("/privacy", headers={**BROWSER, "referer": "https://news.ycombinator.com/"})
        self.c.get("/terms", headers={**BROWSER, "referer": "https://tallycatalog.com/privacy"})
        self.c.get("/terms", headers={**BROWSER, "referer": "https://tallycatalog.com/privacy"})
        self.c.get("/privacy", headers={**BROWSER, "user-agent": "Mozilla/5.0 (Windows) Firefox/120", "referer": "https://news.ycombinator.com/"})
        got = {r["ref"]: (r["visitors"], r["read_on"], r["share"]) for r in growth.sources("2000-01-01")}
        self.assertEqual(got, {"news.ycombinator.com": (2, 1, 0.5)})

    def test_inspections_sample_every_kind_and_stop_at_the_day_limit(self):
        import random
        kinds = {"numbers": [f"/c/x/n{i}" for i in range(30)], "years": ["/c/x/n1/2024", "/c/x/n2/2025"], "pages": []}
        ok = MagicMock(status_code=200); ok.json.return_value = {"inspectionResult": {"indexStatusResult": {"verdict": "PASS", "coverageState": "Submitted and indexed"}}}
        no = MagicMock(status_code=200); no.json.return_value = {"inspectionResult": {"indexStatusResult": {"verdict": "NEUTRAL", "coverageState": "URL is unknown to Google"}}}
        answers = iter([ok, no] * 50)
        with patch("growth._key", lambda: {"type": "authorized_user"}), patch("growth._token", lambda k: "t"), \
             patch("growth.httpx.post", lambda *a, **k: next(answers)), patch("growth.PER_DAY", 12):
            self.assertEqual(growth.inspect_some(kinds, random.Random(1)), 10)
            self.assertEqual(growth.inspect_some(kinds, random.Random(2)), 2)   # the day's limit
            self.assertEqual(growth.inspect_some(kinds, random.Random(3)), 0)
        by = {r["kind"]: r["n"] for r in db.q("SELECT kind, COUNT(*) n FROM inspections GROUP BY kind")}
        self.assertEqual(by, {"years": 2, "numbers": 10})  # both years pages, never one twice; the rest from numbers
        cov = {c["kind"]: c for c in growth.coverage()}
        self.assertEqual(cov["years"]["inspected"], 2)
        self.assertIn("URL is unknown to Google", cov["numbers"]["not_indexed"])

    def test_no_key_inspects_nothing(self):
        with patch.dict(os.environ, {"TALLY_GSC_KEY": ""}):
            self.assertEqual(growth.inspect_some({"numbers": ["/c/x/n"]}), 0)

    def test_a_count_gives_up_quickly_when_the_database_is_busy(self):
        import sqlite3
        lock = sqlite3.connect(db.DB_PATH, timeout=1, isolation_level=None)
        lock.execute("BEGIN EXCLUSIVE")
        try:
            t = time.time()
            db.count("INSERT INTO visits(day,path,ref,n) VALUES('2026-11-29','/x','',1)")
            self.assertLess(time.time() - t, 3)
        finally:
            lock.execute("ROLLBACK"); lock.close()
        self.c.get("/privacy", headers=BROWSER)  # and a page still counts once the lock is gone
        self.assertEqual(db.one("SELECT SUM(n) n FROM visits WHERE path='/privacy'")["n"], 1)

    def test_token_is_a_signed_request(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        sent = {}

        def post(url, data, timeout):
            sent.update(url=url, **data)
            return MagicMock(json=lambda: {"access_token": "tok"}, raise_for_status=lambda: None)
        with patch("growth.httpx.post", post):
            self.assertEqual(growth._token({"client_email": "sa@x.iam", "private_key": pem}), "tok")
        head, claim, sig = sent["assertion"].split(".")
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        k.public_key().verify(pad(sig), f"{head}.{claim}".encode(), padding.PKCS1v15(), hashes.SHA256())  # raises if wrong
        self.assertEqual(json.loads(pad(claim))["scope"], growth.SCOPE)
        self.assertEqual(sent["url"], "https://oauth2.googleapis.com/token")

    def test_token_from_an_owners_consent(self):
        sent = {}

        def post(url, data, timeout):
            sent.update(url=url, **data)
            return MagicMock(json=lambda: {"access_token": "tok2"}, raise_for_status=lambda: None)
        with patch("growth.httpx.post", post):
            self.assertEqual(growth._token({"type": "authorized_user", "client_id": "c", "client_secret": "s", "refresh_token": "r"}), "tok2")
        self.assertEqual((sent["grant_type"], sent["refresh_token"]), ("refresh_token", "r"))

    def test_pull_stores_days_and_rows_and_unanswered_queries_become_asks(self):
        key = self.tmp + "/k.json"
        with open(key, "w") as f:
            json.dump({"client_email": "sa@x.iam", "private_key": "unused"}, f)
        days = [growth._ago(n) for n in (3, 2, 1)]
        totals = [{"keys": [d], "clicks": 1, "impressions": 100} for d in days]
        rows = [{"keys": [d, q, "https://tallycatalog.com/c/acme/valuation"], "clicks": 0, "impressions": 5, "position": 12.0}
                for d in days for q in ("acme valuation", "widgetco valuation", "what is acme")]
        rows += [{"keys": [days[0], "rareco funding", "https://tallycatalog.com/"], "clicks": 0, "impressions": 1, "position": 40.0}]
        with patch.dict(os.environ, {"TALLY_GSC_KEY": key}), patch("growth._token", lambda k: "t"), \
                patch("growth._query", lambda t, body: totals if body["dimensions"] == ["date"] else rows):
            self.assertEqual(growth.pull(), (3, 10))
            self.assertEqual(growth.pull(), (3, 10))  # read again: corrected, not doubled
        self.assertEqual(db.one("SELECT SUM(impressions) n FROM gsc")["n"], 300)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM gsc_rows")["n"], 10)
        self.assertEqual(db.one("SELECT path FROM gsc_rows LIMIT 1")["path"], "/c/acme/valuation")
        growth.to_asks(lambda q: q.startswith("acme"))
        growth.to_asks(lambda q: q.startswith("acme"))  # once a day each, however often it runs
        asks = {r["q"]: r["n"] for r in db.q("SELECT q, SUM(n) n FROM asks WHERE via='google' GROUP BY q")}
        self.assertEqual(asks, {"widgetco valuation": 3})  # shown on three days, unanswered, reads like a number; one day is not enough
        self.assertEqual([q for q, _ in demand.waiting(lambda q: False)], ["widgetco valuation"])

    def test_no_key_reads_nothing_and_daily_runs_once(self):
        with patch.dict(os.environ, {"TALLY_GSC_KEY": ""}):
            self.assertIsNone(growth.pull())
            self.assertEqual(growth.daily(lambda q: False), {"gsc": None, "asks": 0, "error": "no Search Console credential (TALLY_GSC_KEY)"})
            self.assertIsNone(growth.daily(lambda q: False))
            self.assertIn("credential", growth.snapshot()["search_console"]["last_read"]["error"])

    def test_daily_survives_a_failing_read(self):
        with patch("growth.pull", side_effect=RuntimeError("revoked")):
            self.assertIn("revoked", growth.daily(lambda q: False)["error"])

    def test_ops_snapshot_needs_its_token(self):
        self.assertEqual(self.c.get("/ops/traffic.json").status_code, 404)
        with patch.dict(os.environ, {"TALLY_OPS_TOKEN": "s3cret"}):
            self.assertEqual(self.c.get("/ops/traffic.json", headers={"authorization": "Bearer nope"}).status_code, 404)
            r = self.c.get("/ops/traffic.json", headers={"authorization": "Bearer s3cret"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.json()), {"generated_at", "since", "search_console", "people", "assistants", "crawlers", "asked_not_found", "demand", "accounts"})

    def test_a_year_page_is_indexed_with_enough_values_or_when_google_shows_it(self):
        def obs(mid, day):
            db.run("INSERT INTO observations(metric_id, value, as_of, seeded) VALUES(?,?,?,0)", (mid, 1, day))
        for d in ("2024-01-01", "2024-05-01", "2024-09-01", "2025-02-01"):
            obs(1, d)
        self.assertEqual(main._indexed_years(), {(1, 2024)})
        db.run("INSERT INTO gsc_rows(day,query,path,clicks,impressions,position) VALUES('2026-11-20','acme 2025','/c/acme/valuation/2025',0,3,30)")
        main._years.update(at=0.0)
        with patch("main.pp.paths", lambda: {"by_path": {"/c/acme/valuation": 1}}):
            self.assertEqual(main._indexed_years(), {(1, 2024), (1, 2025)})

    def test_new_sec_figures_keep_their_year_pages_out_of_the_index_until_released(self):
        for i, (skill, made) in enumerate((("free|sec|1|us-gaap:Assets|q|USD", "2026-11-29T00:00:00Z"), ("free|gh|a/b|stargazers_count", "2026-11-29T00:00:00Z"))):
            db.run("INSERT INTO metrics(id,question,title,kind,unit,skill,created_at) VALUES(?,?,?,?,?,?,?)", (i + 1, "q", f"N{i}", "direct", "x", skill, made))
            for d in ("2024-03-31", "2024-06-30", "2024-09-30"):
                db.run("INSERT INTO observations(metric_id,value,as_of,seeded) VALUES(?,1,?,0)", (i + 1, d + "T00:00:00Z"))
        main._years.update(at=0.0)
        self.assertEqual(main._indexed_years(), {(2, 2024)})
        db.run("INSERT INTO settings(k,v) VALUES('sec_years_held_from','2026-12-01T00:00:00Z')")
        main._years.update(at=0.0)
        self.assertEqual(main._indexed_years(), {(1, 2024), (2, 2024)})

    def test_a_stale_site_map_is_served_while_a_new_one_is_built(self):
        import threading
        started, release = threading.Event(), threading.Event()
        def slow():
            started.set(); release.wait(5)
            return {"numbers-1": [("/c/x/new", "")]}
        main._sitemap.update(at=0.0, files={"numbers-1": [("/c/x/old", "")]})
        with patch("main._shards", slow):
            self.assertIn("/c/x/old", str(main._sitemaps()))   # answered at once, from the old copy
            self.assertTrue(started.wait(2))
            self.assertIn("/c/x/old", str(main._sitemaps()))   # still building: no second build, no wait
            release.set()
            for _ in range(50):
                if "/c/x/new" in str(main._sitemap["files"]):
                    break
                time.sleep(0.05)
        self.assertIn("/c/x/new", str(main._sitemaps()))
        main._sitemap.update(at=0.0, files={})

    def test_only_searched_comparisons_are_offered_for_the_index(self):
        self.assertIn(main._pair_key("OpenAI", "Anthropic"), main._indexed_pairs())
        self.assertNotIn(("figma", "hugging-face"), main._indexed_pairs())
        db.run("INSERT INTO gsc_rows(day,query,path,clicks,impressions,position) VALUES(?,?,?,0,5,4.0)", (growth._today(), "hugging face vs figma", "/vs/hugging-face/figma"))
        self.assertIn(("figma", "hugging-face"), main._indexed_pairs())

    def test_sitemap_does_not_list_what_robots_keeps_out(self):
        self.assertNotIn("/track<", main._sitemap_body())

    def test_googlebot_is_kept_to_pages_and_assistants_keep_the_data_copies(self):
        text = self.c.get("/robots.txt").text
        google, everyone = text.split("\n\n")
        self.assertIn("Disallow: /*.json$", google)
        self.assertNotIn(".json", everyone)
        for rule in ("Disallow: /badge/", "Disallow: /n/*/chart.svg", "Disallow: /*?range="):  # previews and views that cost crawl
            self.assertIn(rule, google)
            self.assertNotIn(rule, everyone)
        for part in (google, everyone):
            self.assertIn("Disallow: /app?", part)
            self.assertIn("Disallow: /api/", part)
        self.assertIn("Sitemap:", everyone)

    def test_sitemap_is_an_index_of_files_by_kind_each_within_the_limit(self):
        parts = {"pages": [("/", "2026-11-28")], "subjects": [], "compare": [], "numbers": [(f"/c/x/n{i}", "") for i in range(5)], "years": []}
        main._sitemap.update(at=0.0, files={})
        with patch("main._sitemap_parts", lambda: parts), patch("main.SHARD", 2):
            index = self.c.get("/sitemap.xml").text
            self.assertIn("<sitemapindex", index)
            self.assertEqual(index.count("<sitemap>"), 4)  # pages-1, numbers-1..3; empty kinds have no file
            self.assertIn("/sitemaps/numbers-3.xml</loc>", index)
            self.assertIn("/c/x/n4</loc>", self.c.get("/sitemaps/numbers-3.xml").text)
            self.assertEqual(self.c.get("/sitemaps/subjects-1.xml").status_code, 404)
        main._sitemap.update(at=0.0, files={})


if __name__ == "__main__":
    unittest.main()


class CountBatchingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()

    def test_counts_wait_in_memory_and_land_together(self):
        sql = "INSERT INTO visits(day,path,ref,n) VALUES(?,?,?,1) ON CONFLICT(day,path,ref) DO UPDATE SET n=n+1"
        with patch.dict(db._batch, on=True, rows=[]):
            for _ in range(3):
                db.count(sql, ("2026-12-05", "/top", ""))
            self.assertIsNone(db.one("SELECT n FROM visits WHERE path='/top'"))  # nothing written yet
            db.flush_counts()
        self.assertEqual(db.one("SELECT n FROM visits WHERE path='/top'")["n"], 3)

    def test_unbatched_counts_are_written_at_once(self):
        db.count("INSERT INTO visits(day,path,ref,n) VALUES(?,?,?,1) ON CONFLICT(day,path,ref) DO UPDATE SET n=n+1", ("2026-12-05", "/x", ""))
        self.assertEqual(db.one("SELECT n FROM visits WHERE path='/x'")["n"], 1)


class SheddingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        self.c = TestClient(main.app)
        main._inflight["n"] = main.SHED_AT  # as if the app already had that many requests in hand
        self.addCleanup(main._inflight.update, n=0)

    def test_when_busy_only_stray_deep_pages_are_turned_away(self):
        r = self.c.get("/terms", headers=BROWSER)
        self.assertEqual((r.status_code, r.headers.get("retry-after")), (503, "120"))
        self.assertEqual(self.c.get("/terms", headers={**BROWSER, "referer": "https://news.ycombinator.com/"}).status_code, 200)
        self.assertEqual(self.c.get("/terms", headers={"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"}).status_code, 200)
        self.assertEqual(self.c.get("/robots.txt", headers=BROWSER).status_code, 200)
        self.assertEqual(self.c.get("/terms", headers={**BROWSER, "sec-fetch-user": "?1"}).status_code, 200)  # a person opening a bookmark
        self.assertEqual(main._inflight["n"], main.SHED_AT)  # every request let through was counted back out

    def test_busy_writes_what_each_thread_is_doing_once(self):
        import io, contextlib
        main._slow["snap"] = 0.0
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.c.get("/robots.txt", headers=BROWSER)
            self.c.get("/robots.txt", headers=BROWSER)
        self.assertEqual(out.getvalue().count("busy: "), 1)  # at most every ten minutes
        self.assertIn("MainThread", out.getvalue())

    def test_slow_requests_are_logged_twenty_a_minute(self):
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            for _ in range(25):
                main._note_slow("/c/x/y", 4.2)
        self.assertLessEqual(out.getvalue().count("slow request: 4.2s /c/x/y"), 20)
        self.assertGreater(out.getvalue().count("slow request"), 0)

    def test_not_busy_serves_everyone(self):
        main._inflight["n"] = 0
        self.assertEqual(self.c.get("/terms", headers=BROWSER).status_code, 200)
