import time
import unittest

import public_pages as pp


class RevenueFinding(unittest.TestCase):
    def rows(self):
        m = lambda i, name, fig: {"id": i, "title": f"{name} · {fig}", "company": name, "unit": "USD", "question": "q"}
        p = lambda d, v: {"at": d + "T00:00:00Z", "value": v}
        return [(m(1, "Acme", "run-rate revenue"), p("2024-01-01", 1e8), p("2026-10-31", 81e9), 810.0),
                (m(2, "Beta", "ARR"), p("2025-01-16", 1e8), p("2026-06-18", 4e9), 40.0)]

    def test_page_keeps_each_figure_name_and_states_both_ends(self):
        h = pp.revenue_page(self.rows(), [])
        for want in ("Acme", "run-rate revenue", "ARR", "×40.0", "Jan 2025", "17 months", "/findings/ai-revenue.csv", "/findings/ai-revenue"):
            self.assertIn(want, h)

    def test_lede_reads_as_a_sentence(self):
        s = pp._revenue_lede(self.rows())
        self.assertIn("Acme reported", s)
        self.assertIn("up from", s)
        self.assertIn("2 years earlier", s)


    def test_agents_page_links_to_the_glama_listing_and_the_server(self):
        h = pp.agents_page()
        self.assertIn('href="https://glama.ai/mcp/connectors/io.github.verkyyi/tally"', h)
        self.assertIn("/mcp", h)


if __name__ == "__main__":
    unittest.main()


class StaleCacheTest(unittest.TestCase):
    def test_stale_rows_served_while_rebuilding(self):
        import threading
        import main
        gate, calls = threading.Event(), []

        def build():
            calls.append(1)
            gate.wait(5)
            cache.update(at=time.time(), rows=["new"])
            return cache["rows"]
        cache = {"at": 0.0, "rows": ["old"]}
        self.assertEqual(main._stale_ok(cache, build), ["old"])   # stale copy returned at once
        self.assertEqual(main._stale_ok(cache, build), ["old"])   # second visitor doesn't start a second rebuild
        gate.set()
        for _ in range(50):
            if cache["rows"] == ["new"] and not cache.get("busy"):
                break
            time.sleep(0.05)
        self.assertEqual((cache["rows"], len(calls)), (["new"], 1))

    def test_first_call_builds_inline(self):
        import main
        cache = {"at": 0.0, "rows": []}
        self.assertEqual(main._stale_ok(cache, lambda: cache.update(rows=["x"]) or cache["rows"]), ["x"])
