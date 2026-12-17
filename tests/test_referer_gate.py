import os
os.environ['TALLY_AUTOSYNC'] = '0'

import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import db
import main

CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
SAME = {"user-agent": CHROME, "referer": "https://tallycatalog.com/c/acme", "sec-fetch-user": "?1", "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "navigate", "accept-language": "en"}


class RefererGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        self.c = TestClient(main.app)

    def visits(self):
        db.flush_counts()
        return db.one("SELECT COALESCE(SUM(n),0) n FROM visits")["n"]

    def test_a_same_site_referer_without_the_cookie_is_sent_round_once(self):
        before = self.visits()
        r = self.c.get("/compare?a=1&b=2", headers=SAME, follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["location"], "/compare?a=1&b=2")
        self.assertIn("tally_seen=1", r.headers["set-cookie"])
        self.assertLess(len(r.content), 50)
        self.assertEqual(self.visits(), before)  # not a visit
        again = self.c.get("/compare?a=1&b=2", headers=SAME, follow_redirects=False)  # the client kept the cookie
        self.assertNotEqual(again.status_code, 302)

    def test_a_translated_address_comes_back_to_itself(self):
        r = self.c.get("/zh/", headers=SAME, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (302, "/zh/"))

    def test_untouched(self):
        cases = [
            {"user-agent": CHROME},                                                          # no referer: typed, bookmark
            dict(SAME, referer="https://www.google.com/"),                                   # another site
            dict(SAME, **{"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"}),
            dict(SAME, **{"user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17 Safari/605.1.15 (Applebot/0.1)"}),
            dict(SAME, **{"user-agent": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)"}),
            dict(SAME, **{"user-agent": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; PerplexityBot/1.0)"}),
        ]
        for h in cases:
            c = TestClient(main.app)
            self.assertNotEqual(c.get("/", headers=h, follow_redirects=False).status_code, 302, h)
        for path in ("/robots.txt", "/static/nothing.css", "/sitemap.xml", "/api/me"):
            self.assertNotEqual(TestClient(main.app).get(path, headers=SAME, follow_redirects=False).status_code, 302, path)

    def test_our_probe_sees_the_gate_a_browser_sees(self):
        r = self.c.get("/", headers=dict(SAME, **{"user-agent": "24haowan-probe/tally-bot"}), follow_redirects=False)
        self.assertEqual(r.status_code, 302)

    def test_a_page_sets_the_cookie_so_the_next_click_passes(self):
        first = self.c.get("/", headers={"user-agent": CHROME})
        self.assertEqual(first.status_code, 200)
        self.assertIn("tally_seen=1", first.headers.get("set-cookie", ""))
        self.assertEqual(self.c.get("/", headers=SAME, follow_redirects=False).status_code, 200)

    def test_off_switch(self):
        with patch.object(main, "_GATE_ON", False):
            self.assertNotEqual(self.c.get("/", headers=SAME, follow_redirects=False).status_code, 302)


if __name__ == "__main__":
    unittest.main()
