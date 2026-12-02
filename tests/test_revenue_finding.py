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
