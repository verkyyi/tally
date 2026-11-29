import os
os.environ['TALLY_AUTOSYNC'] = '0'

import sys
import tempfile
import unittest
from unittest.mock import patch

import core
import db
import free_sources as fs


def fake(pages):
    """A _get that answers from a dict of address -> JSON, and fails like a down source for anything else."""
    def get(url, ttl=0):
        if url not in pages:
            raise RuntimeError(f"{url} -> 503")
        return pages[url]
    return get


HF = "https://huggingface.co/api/models/meta-llama/Llama-3.1-8B-Instruct"
CRATE = "https://crates.io/api/v1/crates/serde/downloads"
DOCKER = "https://hub.docker.com/v2/repositories/library/nginx/"


def crate_downloads():
    """Two whole weeks (2026-11-09 to 2026-11-22, Monday to Sunday) and a partial one: two versions counted one by one, the rest together."""
    from datetime import date, timedelta
    vd, extra = [], []
    for i in range(17):
        d = (date(2026, 11, 9) + timedelta(days=i)).isoformat()
        vd += [{"version": 1, "downloads": 10, "date": d}, {"version": 2, "downloads": 5, "date": d}]
        extra.append({"date": d, "downloads": 1 if i < 7 else 2})
    return {"version_downloads": vd, "meta": {"extra_downloads": extra}}


class RegistryReaderTests(unittest.TestCase):
    def test_hugging_face_downloads_and_likes(self):
        with patch("free_sources._get", fake({HF: {"id": "meta-llama/Llama-3.1-8B-Instruct", "downloads": 3769894, "likes": 9208}})):
            d = fs.read("free|hf|meta-llama/Llama-3.1-8B-Instruct|downloads")
            self.assertEqual(d["value"], 3769894)
            self.assertIn("last 30 days", d["quote"])
            self.assertEqual(d["evidence_url"], "https://huggingface.co/meta-llama/Llama-3.1-8B-Instruct")
            self.assertEqual(fs.read("free|hf|meta-llama/Llama-3.1-8B-Instruct|likes")["value"], 9208)
            self.assertEqual(fs.history("free|hf|meta-llama/Llama-3.1-8B-Instruct|downloads"), [])

    def test_crates_whole_weeks_and_the_live_one(self):
        with patch("free_sources._get", fake({CRATE: crate_downloads()})):
            self.assertEqual(fs.crate_days("serde")[0], ("2026-11-09", 16))
            d = fs.read("free|crates|serde")
            self.assertEqual((d["value"], d["as_of"]), (7 * 17, "2026-11-22"))  # the newest whole week; the three days after it wait
            self.assertEqual(d["evidence_url"], "https://crates.io/crates/serde")
            self.assertEqual([p[:2] for p in fs.history("free|crates|serde")], [("2026-11-15", 7 * 16)])  # the weeks before the live reading

    def test_docker_pulls_official_and_company_images(self):
        pages = {DOCKER: {"name": "nginx", "pull_count": 13656348159}, "https://hub.docker.com/v2/repositories/grafana/loki/": {"pull_count": 4833578487}}
        with patch("free_sources._get", fake(pages)):
            d = fs.read("free|docker|library/nginx")
            self.assertEqual((d["value"], d["evidence_url"]), (13656348159, "https://hub.docker.com/_/nginx"))
            self.assertEqual(fs.read("free|docker|grafana/loki")["evidence_url"], "https://hub.docker.com/r/grafana/loki")
            self.assertEqual(fs.history("free|docker|library/nginx"), [])

    def test_a_source_that_is_down_gives_none(self):
        with patch("free_sources._get", fake({})):
            for spec in ("free|hf|a/b|downloads", "free|crates|serde", "free|docker|library/nginx"):
                self.assertIsNone(fs.read(spec))
                self.assertEqual(fs.history(spec), [])
        with patch("free_sources._get", fake({CRATE: {"version_downloads": [], "meta": {"extra_downloads": []}}})):
            self.assertIsNone(fs.read("free|crates|serde"))  # no whole week counted: no value, not a zero

    def test_lists(self):
        top = "https://huggingface.co/api/models?sort=downloads&direction=-1&limit=2"
        crates = {f"https://crates.io/api/v1/crates?sort=downloads&per_page=100&page={p}": {"crates": [{"id": f"c{p}-{i}"} for i in range(100)]} for p in (1, 2)}
        with patch("free_sources._get", fake({top: [{"id": "a/x"}, {"id": "b/y"}]} | crates)):
            self.assertEqual(fs.hf_top(2), ["a/x", "b/y"])
            got = fs.crates_top(150)
            self.assertEqual((len(got), got[0], got[-1]), (150, "c1-0", "c2-49"))
        ns = {f"https://hub.docker.com/v2/repositories/{n}/?page_size=6&ordering=pull_count": {"results": []} for n in fs.DOCKER_COMPANIES}
        ns["https://hub.docker.com/v2/repositories/grafana/?page_size=6&ordering=pull_count"] = {"results": [{"name": "loki", "pull_count": 5e9}, {"name": "test", "pull_count": 10}]}
        ns["https://hub.docker.com/v2/repositories/library/?page_size=50&ordering=pull_count"] = {"results": [{"name": "nginx"}, {"name": "redis"}], "next": "https://hub.docker.com/page-refused"}
        with patch("free_sources._get", fake(ns)):
            self.assertEqual(fs.docker_images(), [("grafana/loki", "Grafana Labs"), ("library/nginx", "nginx"), ("library/redis", "Redis")])


class RegistryRoundTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()

    def test_crates_wait_for_the_weekly_round_and_hugging_face_docker_stay_daily(self):
        for i, skill in enumerate(("free|crates|serde", "free|hf|a/b|downloads", "free|docker|library/nginx")):
            db.run("INSERT INTO metrics(question,title,kind,unit,skill,created_at,last_checked_at) VALUES('q',?,'direct','x',?,?,?)",
                   (f"N{i}", skill, db.now(), "2026-01-01T00:00:00Z"))
        read = []
        with patch("core.free_sources.read", lambda spec: read.append(spec)):
            core.refresh_free()
            self.assertEqual(sorted(s.split("|")[1] for s in read), ["docker", "hf"])
            core.refresh_sec()
            self.assertEqual(read[-1].split("|")[1], "crates")

    def test_setup_command_creates_numbers_with_history(self):
        import setup_demo
        pages = {"https://huggingface.co/api/models?sort=downloads&direction=-1&limit=1": [{"id": "meta-llama/Llama-3.1-8B-Instruct"}],
                 HF: {"id": "meta-llama/Llama-3.1-8B-Instruct", "downloads": 100, "likes": 7},
                 "https://crates.io/api/v1/crates?sort=downloads&per_page=100&page=1": {"crates": [{"id": "serde"}]}, CRATE: crate_downloads()}
        with patch("free_sources._get", fake(pages)), patch.object(sys, "argv", ["x", "registries", "hf", "crates", "--top", "1"]):
            setup_demo.registries()
            setup_demo.registries()  # again: nothing new
        ms = {m["title"]: m for m in db.q("SELECT * FROM metrics")}
        self.assertEqual(sorted(ms), ["meta-llama/Llama-3.1-8B-Instruct · Hugging Face downloads, monthly", "meta-llama/Llama-3.1-8B-Instruct · Hugging Face likes",
                                      "serde · crates.io downloads, weekly"])
        self.assertEqual(ms["meta-llama/Llama-3.1-8B-Instruct · Hugging Face likes"]["company"], "meta-llama")
        serde = ms["serde · crates.io downloads, weekly"]
        self.assertEqual([(p["at"][:10], p["value"]) for p in core.series(serde["id"])], [("2026-11-15", 112), ("2026-11-22", 119)])
        self.assertEqual(db.one("SELECT COUNT(*) n FROM recipes")["n"], 3)

    def test_rankings_name_the_registries(self):
        import main
        for i in range(3):
            mid, _ = db.run("INSERT INTO metrics(question,title,kind,unit,skill,company,curated,created_at) VALUES('q',?,'direct','downloads',?,'org',1,?)",
                            (f"org/m{i} · Hugging Face downloads, monthly", f"free|hf|org/m{i}|downloads", db.now()))
            db.run("INSERT INTO observations(metric_id,value,as_of,origin,seeded) VALUES(?,?,?,'monitor',0)", (mid, 10.0 * (i + 1), db.now()))
        main._ranks["at"] = 0
        r = {sl: ts for _, sl, ts in main._rankings0()}
        self.assertIn("hugging-face-downloads-monthly", r)
        import public_pages as pp
        self.assertEqual([pp.subject(t) for t in r["hugging-face-downloads-monthly"]], ["org/m2", "org/m1", "org/m0"])  # each model by its id, not its org


if __name__ == "__main__":
    unittest.main()
