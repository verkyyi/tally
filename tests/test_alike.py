"""Likeness between subjects (main._alike0): the build that compares subjects without a headline number set by set gives the
very same neighbours, in the same order, as the one that compared every pair of subjects (kept below as the reference)."""
import os
os.environ['TALLY_AUTOSYNC'] = '0'

import random
import tempfile
import unittest
from unittest.mock import patch

import core
import db
import main
import public_pages as pp
from main import KEEP_ALIKE, NEAR, _HEAD


def alike_every_pair():
    """main._alike0 as it was until 2026-11-29: each subject with no headline number compared with every other."""
    import bisect
    import math
    groups = pp.groups()
    rows = {r["id"]: r for r in db.q("SELECT * FROM metrics")}
    last = {}
    for m in rows.values():
        if pp.kind(m) in _HEAD:
            last[m["id"]] = (core.latest_obs(m["id"]) or {}).get("value")
    kinds, head = {}, {}
    for n, ids in groups.items():
        ms = [rows.get(i) for i in ids]
        kinds[n] = {pp.kind(m) for m in ms if m}
        head[n] = {}
        for m in ms:
            k = pp.kind(m) if m else ""
            if k in _HEAD and k not in head[n]:
                v = last.get(m["id"])
                if v and v > 0:
                    head[n][k] = math.log10(v)
    ladder = {k: sorted((h[k], n) for n, h in head.items() if k in h) for k in _HEAD}
    out = {}
    for a in kinds:
        if head[a]:
            cands = set()
            for k, v in head[a].items():
                i = bisect.bisect_left(ladder[k], (v, a))
                cands.update(n for _, n in ladder[k][max(0, i - NEAR):i + NEAR + 1])
        else:
            cands = kinds.keys()
        near = {}
        for b in cands:
            shared = len(kinds[a] & kinds[b]) if a != b else 0
            if shared >= 3:
                near[b] = (shared, next((abs(head[a][k] - head[b][k]) for k in _HEAD if k in head[a] and k in head[b]), 9.0))
        out[a] = dict(sorted(near.items(), key=lambda x: (x[1][1] > 1.0, -x[1][0], x[1][1], x[0]))[:KEEP_ALIKE])
    return out


OTHER = ["population", "gdp", "unemployment rate", "inflation rate", "api input price", "api output price", "context window",
         "monthly visits", "app downloads", "weekly downloads", "open issues", "contributors", "median income", "home price"]


def seed(rng):
    n = 0

    def number(name, what, value):
        nonlocal n
        n += 1
        mid, _ = db.run("INSERT INTO metrics(question, title, kind, company, skill, curated, created_at, unit) VALUES(?,?,?,?,?,1,?,?)",
                        (what + "?", f"{name} · {what}", "direct", name, f"s{n}", "2026-01-01T00:00:00Z", "USD"))
        db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
               (mid, value, "2026-11-28T00:00:00Z", "monitor", f"{what}: {value}", "https://example.com/x"))

    # Subjects with no headline number: a few sets of kinds shared by many (more than KEEP_ALIKE + 1, so ties in the count
    # shared are settled by name and the subject itself falls inside its own set's list), and some sets of their own.
    common = [rng.sample(OTHER, rng.randint(3, 7)) for _ in range(6)]
    for i in range(160):
        kinds = rng.choice(common) if i % 3 else rng.sample(OTHER, rng.randint(1, 8))
        for k in kinds:
            number(f"Place {i:03d}", k, 1.0 + i)
    # Subjects with headline numbers (some also with the other kinds), near and far in size, and a few with a zero value.
    for i in range(140):
        name = f"Co {rng.choice('MNOPQ')}{i:03d}"
        for k in rng.sample(_HEAD, rng.randint(1, 4)):
            number(name, k, 0 if rng.random() < 0.03 else 10 ** rng.uniform(5, 12))
        for k in rng.sample(OTHER, rng.randint(0, 4)):
            number(name, k, 1.0)


class AlikeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()

    def test_same_neighbours_as_comparing_every_pair(self):
        for s in range(3):
            with self.subTest(seed=s):
                db.run("DELETE FROM observations"); db.run("DELETE FROM metrics")
                seed(random.Random(s))
                old, new = alike_every_pair(), main._alike0()
                self.assertTrue(any(len(v) == KEEP_ALIKE for v in old.values()))
                self.assertEqual(list(new), list(old))
                for a in old:
                    self.assertEqual(list(new[a].items()), list(old[a].items()), a)  # the same neighbours, in the same order


if __name__ == "__main__":
    unittest.main()
