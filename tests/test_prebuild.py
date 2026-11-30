import os
os.environ['TALLY_AUTOSYNC'] = '0'

import pickle
import tempfile
import time
import unittest
from unittest.mock import patch

import db
import main


class PrebuiltTests(unittest.TestCase):
    """The web process takes a site-wide list from prebuild.py's file when there is one, and works it out itself otherwise."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        main._pre.clear()

    def test_no_folder_or_no_file_means_none(self):
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}):
            self.assertIsNone(main._prebuilt("rankings"))
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": self.dir}):
            self.assertIsNone(main._prebuilt("rankings"))

    def test_the_file_wins_and_is_read_again_when_it_changes(self):
        path = os.path.join(self.dir, "rankings.pkl")
        with open(path, "wb") as f:
            pickle.dump([("a", "a", [])], f)
        cache = {"at": 0.0, "rows": []}
        built = []
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": self.dir}):
            self.assertEqual(main._kept(cache, "rows", 60, lambda: built.append(1) or ["here"], "rankings"), [("a", "a", [])])
            self.assertEqual(built, [])  # nothing worked out in the web process
            with open(path, "wb") as f:
                pickle.dump([("b", "b", [])], f)
            os.utime(path, (time.time() + 5, time.time() + 5))
            self.assertEqual(main._prebuilt("rankings"), [("b", "b", [])])
            with open(path, "wb") as f:
                f.write(b"half a fil")  # a torn file: the last good copy stands
            os.utime(path, (time.time() + 10, time.time() + 10))
            self.assertEqual(main._prebuilt("rankings"), [("b", "b", [])])

    def test_prebuild_writes_every_list_the_app_reads(self):
        import prebuild
        with patch.object(prebuild, "OUT", self.dir):
            took = dict(prebuild.build())
        for name in ("years", "rankings", "sectors", "alike", "pairs", "peers", "week", "sitemap", "comparables", "catalog2", "taxonomy", "alternatives"):
            self.assertIn(name, took)
            self.assertTrue(os.path.exists(os.path.join(self.dir, name + ".pkl")))
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": self.dir}):
            self.assertIsNotNone(main._sitemaps())
            import taxonomy
            taxonomy._cache.update(key=None, v=None, checked=0.0)
            with patch("taxonomy.build", side_effect=AssertionError("worked out in the web process")):
                self.assertEqual(taxonomy.get()["subjects"], {})  # the prebuilt copy, for the same numbers


class IndexNowQueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()

    def test_what_one_pass_cannot_send_waits_for_the_next(self):
        import indexnow
        db.run("INSERT INTO settings(k,v) VALUES('indexnow_at','2026-01-01T00:00:00Z')")
        indexnow.enqueue([f"/c/x/n{i}" for i in range(25)])
        sent = []
        with patch.dict(os.environ, {"TALLY_INDEXNOW": "1"}), patch("indexnow.send", lambda paths: sent.append(list(paths)) or True), \
             patch("indexnow.due", lambda since: []):
            self.assertEqual(indexnow.flush(limit=10), 10)
            self.assertEqual(indexnow.flush(limit=10), 10)
            self.assertEqual(indexnow.flush(limit=10), 5)
            self.assertEqual(indexnow.flush(limit=10), 0)
        self.assertEqual(sum(len(x) for x in sent), 25)
        self.assertEqual(len({p for x in sent for p in x}), 25)

    def test_a_refused_notice_keeps_its_addresses(self):
        import indexnow
        db.run("INSERT INTO settings(k,v) VALUES('indexnow_at','2026-01-01T00:00:00Z')")
        indexnow.enqueue(["/c/x/a", "/c/x/b"])
        with patch.dict(os.environ, {"TALLY_INDEXNOW": "1"}), patch("indexnow.send", lambda paths: False), patch("indexnow.due", lambda since: []):
            self.assertEqual(indexnow.flush(), 0)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM indexnow_queue")["n"], 2)


if __name__ == "__main__":
    unittest.main()
