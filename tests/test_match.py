import os
os.environ['TALLY_AUTOSYNC'] = '0'
import tempfile
import unittest
from unittest.mock import patch

import core
import db


class MatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        rows = [("OpenAI · annual revenue", "What is OpenAI's annual revenue?"), ("OpenAI · latest valuation", "What is OpenAI's latest valuation?"),
                ("Shopify · annual revenue", "What was Shopify's revenue in its most recent full fiscal year?"), ("Rippling · headcount", "How many people work at Rippling?")]
        rows += [(f"Filer {i} · annual revenue", f"What was Filer {i}'s revenue in its most recent full fiscal year?") for i in range(400)]
        for i, (title, q) in enumerate(rows, 1):
            db.run("INSERT INTO metrics(id,question,title,kind,created_by,created_at,refreshes) VALUES(?,?,?,'direct','t',?,0)", (i, q, title, db.now()))

    def test_the_model_sees_a_short_list_led_by_the_named_company(self):
        got = core.match_candidates("open ai annual revenue")
        self.assertLessEqual(len(got), core.MATCH_AMONG)
        self.assertEqual(got[0]["id"], 1)                       # "open ai" is read as OpenAI, and its revenue comes before its valuation
        self.assertEqual([c["id"] for c in got[:2]], [1, 2])
        self.assertEqual(core.match_candidates("shopify yearly revenue")[0]["id"], 3)
        self.assertEqual(core.match_candidates("rippling revenue")[0]["id"], 4)   # the company's name outweighs a word 400 numbers carry

    def test_nothing_shared_asks_the_model_nothing(self):
        self.assertEqual(core.match_candidates("the of a"), [])
        self.assertEqual(core.match_candidates("zzzz qqqq"), [])
        with patch("llm.ask_json", side_effect=AssertionError("no call when there is nothing to compare with")):
            self.assertIsNone(core.match_metric("zzzz qqqq"))

    def test_the_whole_record_is_never_sent(self):
        sent = {}

        def ask(system, user, max_tokens=8000):
            sent["user"] = user
            return {"match_id": 1}
        with patch("llm.ask_json", side_effect=ask):
            self.assertEqual(core.match_metric("openai yearly revenue"), 1)
        self.assertLessEqual(sent["user"].count("\n"), core.MATCH_AMONG + 4)
        self.assertIn("1: What is OpenAI's annual revenue?", sent["user"])


if __name__ == "__main__":
    unittest.main()
