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
        for name in ("years", "rankings", "sectors", "alike", "pairs", "week", "sitemap", "comparables"):
            self.assertIn(name, took)
            self.assertTrue(os.path.exists(os.path.join(self.dir, name + ".pkl")))
        with patch.dict(os.environ, {"TALLY_PREBUILT_DIR": self.dir}):
            self.assertIsNotNone(main._sitemaps())


if __name__ == "__main__":
    unittest.main()
