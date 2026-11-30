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

    def test_a_new_file_is_read_by_one_thread_while_the_others_serve_the_old_copy(self):
        """Every request thread that saw a new file used to read a copy of its own at once: a memory peak never given back."""
        import threading
        path = os.path.join(self.dir, "rankings.pkl")
        with open(path, "wb") as f:
            pickle.dump(["old"], f)
        real, reads, inside, release = pickle.load, [], threading.Event(), threading.Event()

        def slow_load(f):
            reads.append(1)
            inside.set()
            release.wait(5)
            return real(f)
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": self.dir}):
            self.assertEqual(main._prebuilt("rankings"), ["old"])
            with open(path, "wb") as f:
                pickle.dump(["new"], f)
            os.utime(path, (time.time() + 5, time.time() + 5))
            first, others = [], []
            with patch("pickle.load", slow_load):
                t0 = threading.Thread(target=lambda: first.append(main._prebuilt("rankings")))
                t0.start()
                self.assertTrue(inside.wait(5))
                ts = [threading.Thread(target=lambda: others.append(main._prebuilt("rankings"))) for _ in range(10)]
                for t in ts:
                    t.start()
                for t in ts:
                    t.join(5)
                self.assertEqual(others, [["old"]] * 10)  # answered at once from the copy in hand, without a read of their own
                release.set()
                t0.join(5)
            self.assertEqual(len(reads), 1)
            self.assertEqual(first, [["new"]])
            self.assertEqual(main._prebuilt("rankings"), ["new"])

    def test_with_no_copy_yet_threads_wait_for_the_one_read(self):
        import threading
        path = os.path.join(self.dir, "rankings.pkl")
        with open(path, "wb") as f:
            pickle.dump(["only"], f)
        real, reads, go = pickle.load, [], threading.Event()

        def slow_load(f):
            reads.append(1)
            go.wait(5)
            return real(f)
        got = []
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": self.dir}), patch("pickle.load", slow_load):
            ts = [threading.Thread(target=lambda: got.append(main._prebuilt("rankings"))) for _ in range(8)]
            for t in ts:
                t.start()
            time.sleep(0.2)
            go.set()
            for t in ts:
                t.join(5)
        self.assertEqual(got, [["only"]] * 8)
        self.assertEqual(len(reads), 1)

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
