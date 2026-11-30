"""The site in Chinese and Spanish (i18n.py): language-prefixed addresses, hreflang alternates, the language site maps, and
the string catalogs (every string the code asks for is in every language)."""
import ast
import json
import os
import re
import string
import tempfile
import unittest
from unittest.mock import patch

os.environ['TALLY_AUTOSYNC'] = '0'

from fastapi.testclient import TestClient

import db
import free_sources
import i18n
import main
import public_pages as pp
import taxonomy

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = {"user-agent": "Mozilla/5.0 (Macintosh) Safari/605"}


def add(title, company, skill, value, as_of="2026-11-20T00:00:00Z", unit="USD"):
    mid, _ = db.run("INSERT INTO metrics(question, title, kind, company, skill, unit, curated, created_at) VALUES(?,?,?,?,?,?,1,?)",
                    (title + "?", title, "direct", company, skill, unit, "2026-01-01T00:00:00Z"))
    for i, v in enumerate((value * 0.8, value)):
        db.run("INSERT INTO observations(metric_id, value, as_of, origin, quote, evidence_url) VALUES(?,?,?,?,?,?)",
               (mid, v, f"202{4 + i}-06-30T00:00:00Z", "monitor", f"Revenues: {v:,.0f}", "https://example.org/10k"))
    return mid


def seed():
    sec = "free|sec|0000320193|us-gaap:{}|a|USD"
    ids = {}
    for name, rev in (("Apple", 4.1e11), ("Microsoft", 2.8e11), ("Nvidia", 1.3e11), ("Intel", 5.3e10)):
        ids[name] = add(f"{name} · annual revenue", name, sec.format("Revenues"), rev)
        add(f"{name} · total assets", name, sec.format("Assets"), rev * 1.5)
    for c, iso, gdp in (("Germany", "DEU", 5.0e12), ("France", "FRA", 3.1e12), ("Japan", "JPN", 4.2e12)):
        ids[c] = add(f"{c} · GDP", c, f"free|wb|NY.GDP.MKTP.CD|{iso}", gdp, "2025-12-31T00:00:00Z")
    for st, code, rate in (("California", "CA", 5.5), ("Texas", "TX", 4.1)):
        ids[st] = add(f"{st} · unemployment rate", st, f"free|fred|{code}UR", rate, unit="percent")
    today = db.now()[:10]
    db.run("INSERT INTO views(day, metric_id, n) VALUES(?,?,?)", (today, ids["Apple"], 50))
    db.run("INSERT INTO gsc_rows(day, query, path, clicks, impressions, position) VALUES(?,?,?,?,?,?)", (today, "microsoft revenue", "/c/microsoft/annual-revenue", 2, 40, 8.0))
    return ids


class Pages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        p = patch.dict(os.environ, {"TALLY_PREBUILT_DIR": ""}); p.start(); self.addCleanup(p.stop)
        for c in (main._ranks, main._sectors_cache, main._catalog_cache):
            c.update({k: type(v)() for k, v in c.items() if k in ("rows",)}, at=0.0)
        main._i18n_top.update(set=None, at=0.0, db=None)
        main._sitemap.update(files={}, at=0.0)
        db.init()
        self.ids = seed()
        self.c = TestClient(main.app)

    def test_top_set_is_the_most_read_and_google_shown_numbers_and_their_subjects(self):
        ids, slugs = main.top_set()
        places = {self.ids[n] for n in ("Germany", "France", "Japan", "California", "Texas")}  # every country and state, with all its numbers
        self.assertEqual(ids, {self.ids["Apple"], self.ids["Microsoft"]} | places)
        self.assertEqual(slugs, {"apple", "microsoft", "germany", "france", "japan", "california", "texas"})

    def test_translated_page_is_served_under_its_prefix_in_its_language(self):
        r = self.c.get("/zh/top", headers=H)
        self.assertEqual(r.status_code, 200)
        self.assertIn('<html lang="zh-Hans">', r.text)
        self.assertIn('<link rel="canonical" href="https://tallycatalog.com/zh/top">', r.text)
        self.assertIn('<meta property="og:locale" content="zh_CN">', r.text)
        self.assertIn('placeholder="搜索数字"', r.text)
        r = self.c.get("/es/companies", headers=H)
        self.assertIn('<html lang="es">', r.text)
        self.assertIn('href="https://tallycatalog.com/es/companies"', r.text)

    def test_hreflang_alternates_on_every_version(self):
        for path in ("/top", "/zh/top", "/es/top"):
            t = self.c.get(path, headers=H).text
            for lang, href in (("en", "/top"), ("zh", "/zh/top"), ("es", "/es/top"), ("x-default", "/top")):
                self.assertIn(f'<link rel="alternate" hreflang="{lang}" href="https://tallycatalog.com{href}">', t, (path, lang))
        t = self.c.get("/changes", headers=H).text  # a page with no translations names none
        self.assertFalse('hreflang="zh"' in t.split("</head>")[0])

    def test_home_page_in_each_language(self):
        r = self.c.get("/zh/", headers=H)
        self.assertEqual(r.status_code, 200)
        self.assertIn('<html lang="zh-Hans">', r.text)
        self.assertIn('<link rel="canonical" href="https://tallycatalog.com/zh/">', r.text)
        self.assertIn('hreflang="es" href="https://tallycatalog.com/es/"', r.text)
        self.assertIn('hreflang="x-default" href="https://tallycatalog.com/"', r.text)
        self.assertIn('window.TALLY_T=', r.text)
        r = self.c.get("/zh", headers=H, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (301, "/zh/"))

    def test_no_redirect_by_accept_language(self):
        r = self.c.get("/", headers=H | {"accept-language": "zh-CN,zh;q=0.9"}, follow_redirects=False)
        self.assertEqual(r.status_code, 200)
        self.assertIn('<html lang="en">', r.text)

    def test_number_and_subject_pages_are_translated_only_for_the_top_set(self):
        r = self.c.get("/zh/c/apple/annual-revenue", headers=H)
        self.assertEqual(r.status_code, 200)
        self.assertIn('<link rel="canonical" href="https://tallycatalog.com/zh/c/apple/annual-revenue">', r.text)
        self.assertEqual(self.c.get("/es/c/microsoft", headers=H).status_code, 200)
        r = self.c.get("/zh/c/intel/annual-revenue", headers=H, follow_redirects=False)  # not among the most read: the English page
        self.assertEqual((r.status_code, r.headers["location"]), (302, "/c/intel/annual-revenue"))
        r = self.c.get("/zh/changes", headers=H, follow_redirects=False)  # a page that is only in English
        self.assertEqual((r.status_code, r.headers["location"]), (302, "/changes"))
        t = self.c.get("/c/intel/annual-revenue", headers=H).text
        self.assertFalse('<link rel="alternate" hreflang="zh"' in t)

    def test_links_point_at_the_same_language_where_the_target_has_one(self):
        t = self.c.get("/zh/top", headers=H).text
        self.assertIn('href="/zh/top/annual-revenue"', t)
        self.assertIn('href="/zh/companies"', t)
        self.assertIn('href="/changes"', t)  # only in English
        self.assertNotIn('href="/zh/changes"', t)
        rank = self.c.get("/zh/top/annual-revenue", headers=H).text
        self.assertIn('href="/zh/c/apple/annual-revenue"', rank)
        self.assertIn('href="/c/intel/annual-revenue"', rank)

    def test_language_switcher_names_each_version(self):
        t = self.c.get("/es/top", headers=H).text
        self.assertIn('<a href="/top" hreflang="en" lang="en" data-lang>English</a>', t)
        self.assertIn('<a href="/zh/top" hreflang="zh" lang="zh-Hans" data-lang>中文</a>', t)
        self.assertIn('<b aria-current="true" lang="es">Español</b>', t)
        t = self.c.get("/changes", headers=H).text  # no translation: the switcher leads to each language's home page
        self.assertIn('<a href="/zh/" hreflang="zh"', t)

    def test_redirects_made_by_an_english_route_keep_the_language(self):
        db.run("INSERT INTO paths(path, metric_id) VALUES(?,?)", ("/c/apple/old-revenue", self.ids["Apple"]))
        r = self.c.get(f"/n/{self.ids['Apple']}", headers=H, follow_redirects=False)
        self.assertEqual(r.headers["location"], "/c/apple/annual-revenue")

    def test_rankings_hubs_catalog_and_home_in_each_language(self):
        t = self.c.get("/zh/top/annual-revenue", headers=H).text
        self.assertIn("<title>按年度营收排名的公司 | Tally</title>", t)
        self.assertIn("Apple 以 $410B 居首", t)  # names and values stay as they are
        t = self.c.get("/es/top/annual-revenue", headers=H).text
        self.assertIn("<title>Clasificación de empresas por ingresos anuales | Tally</title>", t)
        self.assertIn("<h1>Clasificación por ingresos anuales</h1>", t)
        self.assertIn("<title>Company rankings: funding, valuation, headcount, open roles | Tally</title>", self.c.get("/top", headers=H).text)
        t = self.c.get("/es/companies?sort=assets", headers=H).text
        self.assertIn("<title>Empresas por ingresos, valoración y más (por activos totales) | Tally</title>", t)
        self.assertIn("Activos totales ↓", t)
        t = self.c.get("/zh/numbers?type=listed&cat=financials", headers=H).text
        self.assertIn("<h1 style=\"margin-top:6px\">上市公司：财务</h1>", t)
        self.assertIn("年度营收", t)
        self.assertIn("2025年6月30日", t)
        t = self.c.get("/zh/", headers=H).text
        self.assertIn("<h1>每个数字，都附带它的历史和来源。</h1>", t)
        self.assertIn("年度营收 <span>Apple 居首</span>", t)
        self.assertIn('href="/zh/top/annual-revenue"', t)
        t = self.c.get("/", headers=H).text
        self.assertIn("<h1>Any number, with its history and its source.</h1>", t)

    def test_number_and_subject_pages_in_each_language(self):
        t = self.c.get("/zh/c/apple/annual-revenue", headers=H).text
        self.assertIn("<title>Apple 年度营收历史：$410B（2025年6月）| Tally</title>", t)
        self.assertIn("<h1>Apple · 年度营收</h1>", t)
        self.assertIn("Apple 最新的年度营收是多少？", t)  # generated from the figure's name, not machine-translated
        self.assertIn("Apple 年度营收在2024年6月为 $328B，在2025年6月为 $410B，增长 25%。", t)
        self.assertIn('<blockquote lang="en" translate="no">Revenues: 410,000,000,000</blockquote>', t)  # quotes stay verbatim
        self.assertIn('"inLanguage": "zh-Hans"', t)
        self.assertIn('"item": "https://tallycatalog.com/zh/c/apple/annual-revenue"', t)
        self.assertIn('href="/zh/c/apple"', t)
        self.assertIn('href="/c/apple/annual-revenue/2024"', t)  # year pages stay English
        t = self.c.get("/es/c/apple/annual-revenue", headers=H).text
        self.assertIn("Ingresos anuales de Apple: $328B en junio de 2024 y $410B en junio de 2025, un 25 % más.", t)
        self.assertIn("Fuente: example.org, vía Tally, https://tallycatalog.com/es/c/apple/annual-revenue", t)
        t = self.c.get("/es/c/microsoft", headers=H).text
        self.assertIn("Microsoft en cifras", t)
        self.assertIn("Empresa cotizada", t)
        t = self.c.get("/c/apple/annual-revenue", headers=H).text  # the English page is as it was
        self.assertIn("<blockquote>Revenues: 410,000,000,000</blockquote>", t)
        self.assertIn("Apple annual revenue was $328B in June 2024 and $410B in June 2025, up 25%.", t)
        self.assertNotIn("inLanguage", t)

    def test_place_names_in_each_language(self):
        t = self.c.get("/zh/c/germany/gdp", headers=H).text
        self.assertIn("<h1>德国 · GDP</h1>", t)
        self.assertIn("<title>德国 GDP历史", t)
        self.assertIn('<a href="/zh/c/germany">德国</a>', t)  # breadcrumb: the name localized, the address English
        self.assertIn('"name": ' + json.dumps("德国"), t)  # breadcrumb structured data
        self.assertIn("德国 最新的GDP是多少？", t)
        self.assertNotIn(">Germany<", t)
        t = self.c.get("/es/c/germany/gdp", headers=H).text
        self.assertIn("Alemania", t)
        self.assertNotIn("de Germany", t)
        t = self.c.get("/zh/c/germany", headers=H).text
        self.assertIn("德国 · GDP", t)
        self.assertIn("德国的数字</h1>", t)
        self.assertIn('href="/zh/top/gdp"', t)  # the country block: its place in the rankings
        t = self.c.get("/zh/c/california/unemployment-rate", headers=H).text
        self.assertIn("<h1>加利福尼亚州 · 失业率</h1>", t)
        t = self.c.get("/es/c/texas", headers=H).text
        self.assertIn("Texas", t)
        t = self.c.get("/zh/countries", headers=H).text
        for name in ("德国", "法国", "日本"):
            self.assertIn(f">{name}</a>", t)
        self.assertIn('href="/zh/c/germany"', t)
        t = self.c.get("/es/states", headers=H).text
        self.assertIn(">California</a>", t)
        t = self.c.get("/zh/top/gdp", headers=H).text
        self.assertIn(">德国</a>", t)
        self.assertIn("德国", t.split("<title>")[1].split("</head>")[0])  # the description names the leader
        t = self.c.get("/es/top/gdp", headers=H).text
        self.assertIn(">Alemania</a>", t)
        self.assertIn(">Japón</a>", t)
        t = self.c.get("/zh/numbers?type=country", headers=H).text
        self.assertIn(">德国</a>", t)
        t = self.c.get("/es/c/apple", headers=H).text  # a company keeps its name
        self.assertIn("Apple en cifras", t)
        # never on an English page, never in an address, never in the data
        for path in ("/c/germany/gdp", "/c/germany", "/countries", "/top/gdp", "/states", "/c/california/unemployment-rate", "/numbers?type=country", "/"):
            t = self.c.get(path, headers=H).text
            for name in ("德国", "Alemania", "加利福尼亚州", "日本", "Japón"):
                self.assertNotIn(name, t, (path, name))
        for path in ("/zh/c/germany/gdp", "/zh/countries"):
            hrefs = re.findall(r'href="([^"]*)"', self.c.get(path, headers=H).text)
            self.assertFalse([h for h in hrefs if re.search(r"[\u4e00-\u9fff]", h)], path)
        self.assertNotIn("德国", self.c.get(f"/n/{self.ids['Germany']}.json").text)

    def test_search_finds_places_by_their_local_names(self):
        for q in ("德国", "德国GDP", "Alemania", "PIB de Alemania"):
            r = main.suggest(q)
            self.assertEqual([n["title"] for n in r["numbers"]], ["Germany · GDP"], q)
        self.assertEqual([n["title"] for n in main.suggest("加利福尼亚州失业率")["numbers"]], ["California · unemployment rate"])
        self.assertEqual([n["title"] for n in main.suggest("加州失业率")["numbers"]], ["California · unemployment rate"])
        self.assertEqual([n["title"] for n in main.suggest("desempleo en California")["numbers"]], ["California · unemployment rate"])
        self.assertEqual(main.suggest("apple revenue")["numbers"][0]["title"], "Apple · annual revenue")  # an English search as it was
        r = self.c.get("/api/suggest", params={"q": "德国", "lang": "zh"}).json()
        self.assertEqual((r["numbers"][0]["title"], r["numbers"][0]["path"]), ("德国 · GDP", "/zh/c/germany/gdp"))
        r = self.c.get("/api/suggest", params={"q": "germany", "lang": "es"}).json()
        self.assertEqual(r["numbers"][0]["title"], "Alemania · PIB")
        self.assertEqual(self.c.get("/api/suggest", params={"q": "德国"}).json()["numbers"][0]["title"], "Germany · GDP")

    def test_language_site_maps(self):
        index = self.c.get("/sitemap.xml").text
        for name in ("pages-zh-1", "pages-es-1", "numbers-zh-1", "subjects-es-1"):
            self.assertIn(f"/sitemaps/{name}.xml", index)
        zh = self.c.get("/sitemaps/numbers-zh-1.xml").text
        self.assertIn("<loc>https://tallycatalog.com/zh/c/apple/annual-revenue</loc>", zh)
        self.assertNotIn("intel", zh)
        self.assertIn("<loc>https://tallycatalog.com/zh/c/germany/gdp</loc>", zh)  # every country's and state's numbers
        self.assertIn("<loc>https://tallycatalog.com/zh/c/california/unemployment-rate</loc>", zh)
        self.assertIn("<loc>https://tallycatalog.com/es/c/texas</loc>", self.c.get("/sitemaps/subjects-es-1.xml").text)
        self.assertIn('<xhtml:link rel="alternate" hreflang="es" href="https://tallycatalog.com/es/c/apple/annual-revenue"/>', zh)
        pages = self.c.get("/sitemaps/pages-es-1.xml").text
        self.assertIn("<loc>https://tallycatalog.com/es/</loc>", pages)
        self.assertIn("<loc>https://tallycatalog.com/es/top/annual-revenue</loc>", pages)
        self.assertNotIn("/es/changes", pages)
        en = self.c.get("/sitemaps/pages-1.xml").text  # the English addresses name their translations too
        self.assertIn('<url><loc>https://tallycatalog.com/top</loc>', en)
        self.assertIn('hreflang="zh" href="https://tallycatalog.com/zh/top"/>', en)
        self.assertIn('xmlns:xhtml="http://www.w3.org/1999/xhtml"', en)


class Places(unittest.TestCase):
    """i18n/places.json: every country and state has its name in every language."""

    def setUp(self):
        with open(os.path.join(HERE, "i18n", "places.json"), encoding="utf-8") as f:
            self.raw = json.load(f)

    def test_every_place_has_every_language(self):
        countries, states = self.raw["countries"], self.raw["states"]
        self.assertEqual(len(countries), 217)  # the World Bank's countries and economies (free_sources.countries())
        self.assertEqual(set(states), {code for _, code in free_sources.STATES})
        self.assertEqual({states[c]["en"] for c in states}, {n for n, _ in free_sources.STATES})
        self.assertTrue(set(taxonomy.REGIONS) <= set(countries))
        for rows in (countries, states):
            for code, row in rows.items():
                self.assertTrue(re.fullmatch(r"[A-Z]{3}" if rows is countries else r"[A-Z]{2}", code), code)
                for lang in i18n.OTHER:
                    self.assertTrue((row.get(lang) or "").strip(), (code, lang))
        for lang in i18n.OTHER:  # no two places share a name in one language
            names = [r[lang] for r in list(countries.values()) + list(states.values())]
            self.assertEqual(len(names), len(set(names)), lang)
        self.assertNotIn("places", i18n.LANGS)

    def test_reviewed_names(self):
        with i18n.use("zh"):
            got = [i18n.place(n) for n in ("Germany", "United States", "South Korea", "California", "Georgia", "Georgia (US state)", "Hong Kong", "Apple")]
            self.assertEqual(got, ["德国", "美国", "韩国", "加利福尼亚州", "格鲁吉亚", "佐治亚州", "中国香港", "Apple"])
            self.assertEqual(i18n.title("Germany · population"), "德国 · 人口")
        with i18n.use("es"):
            got = [i18n.place(n) for n in ("Germany", "United States", "South Korea", "California", "Georgia", "Georgia (US state)", "New York", "Ivory Coast")]
            self.assertEqual(got, ["Alemania", "Estados Unidos", "Corea del Sur", "California", "Georgia", "Georgia (EE. UU.)", "Nueva York", "Costa de Marfil"])
        self.assertEqual(i18n.place("Germany"), "Germany")  # English pages: unchanged
        self.assertEqual(i18n.title("Germany · GDP"), "Germany · GDP")

    def test_search_words(self):
        self.assertEqual(i18n.search_words("德国GDP"), "germany gdp")
        self.assertEqual(i18n.search_words("PIB de Alemania"), "gdp germany")
        self.assertEqual(i18n.search_words("Nuevo México población"), "new mexico population")
        self.assertEqual(i18n.search_words("anthropic valuation"), "anthropic valuation")
        self.assertEqual(i18n.search_words("la de en"), "la de en")  # nothing is changed without a place


class Catalogs(unittest.TestCase):
    """Every string the code asks for is in every language, with the same {fields}."""

    @staticmethod
    def _asked(path, names=("tr", "t")):
        with open(os.path.join(HERE, path), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        out = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if name in names and (isinstance(f, ast.Name) or (isinstance(f.value, ast.Name) and f.value.id in ("i18n", "pp"))):
                    out.add(node.args[0].value)
        return out

    @staticmethod
    def _fields(s):
        return {f for _, f, _, _ in string.Formatter().parse(s) if f}

    def test_languages(self):
        self.assertEqual(i18n.LANGS, ("en", "zh", "es"))
        for code in i18n.OTHER:
            meta = i18n.META[code]
            self.assertTrue({"name", "html_lang", "hreflang", "og_locale"} <= set(meta))

    def test_every_string_the_code_asks_for_is_in_every_catalog(self):
        asked = set()
        for f in ("public_pages.py", "main.py", "i18n.py"):
            asked |= self._asked(f)
        asked |= {x for h in pp.HUB_TEXT.values() for x in h[:3]} | {"Pending verification", "about ", "read by Tally"}  # handed to tr() from a table, or as a number's label
        asked |= set(pp.FORMS.values()) | set(pp.KINDS.values()) | {lab for _, lab, _ in pp.RANGES}
        asked |= {x for row in pp.ALT_TEXT.values() for x in row}  # the alternatives pages' title, description and name heading, by subject type
        self.assertGreater(len(asked), 5)
        for code in i18n.OTHER:
            ui = i18n.CATALOGS[code]["ui"]
            missing = sorted(asked - set(ui))
            self.assertEqual(missing, [], f"{code}: missing {missing[:5]}")

    def test_every_language_has_the_same_keys_and_fields(self):
        cats = {c: i18n.CATALOGS[c] for c in i18n.OTHER}
        for part in ("ui", "units", "landing", "js"):
            keys = [set(c[part]) for c in cats.values()]
            self.assertTrue(all(k == keys[0] for k in keys), part)
        terms = [set(k.lower() for k in c["terms_exact"]) for c in cats.values()]
        self.assertTrue(all(k == terms[0] for k in terms), "terms")
        for code, c in cats.items():
            for part in ("ui", "js"):
                for en, there in c[part].items():
                    self.assertEqual(self._fields(en), self._fields(there), f"{code} {part}: {en!r}")
                    self.assertTrue(there.strip(), f"{code} {part}: {en!r} is empty")
            d = c["_dates"]
            self.assertEqual((len(d["months"]), len(d["months_short"])), (12, 12))
            for style in ("long", "month", "short", "mon", "md", "span", "b"):
                self.assertIn(style, d)

    def test_script_strings(self):
        js = ""
        for name in ("pub.js", "race.js"):
            with open(os.path.join(HERE, "static", name), encoding="utf-8") as f:
                js += f.read()
        asked = set(re.findall(r'\bT\("((?:[^"\\]|\\.)*)"\)', js)) | set(re.findall(r"\bT\('((?:[^'\\]|\\.)*)'\)", js)) | {"Pause", "Replay"}
        self.assertGreater(len(asked), 10)
        for code in i18n.OTHER:
            self.assertEqual(sorted(asked - set(i18n.CATALOGS[code]["js"])), [], code)

    def test_landing_entries_are_in_the_page(self):
        with open(os.path.join(HERE, "static", "landing.html"), encoding="utf-8") as f:
            html = f.read()
        for code in i18n.OTHER:
            for en in i18n.CATALOGS[code]["landing"]:
                self.assertIn(en, html, f"{code}: {en!r} is no longer on the home page")

    def test_every_figure_type_category_and_industry_has_its_name(self):
        with open(os.path.join(HERE, "templates.json"), encoding="utf-8") as f:
            tpl = json.load(f)
        tpl = tpl if isinstance(tpl, list) else tpl.get("templates", [])
        names = {t["title"].replace("{company} · ", "") for t in tpl}
        names |= {w for w, *_ in free_sources.STOCK_NUMBERS} | {"market capitalization"}
        names |= {w for _, w, *_ in free_sources.WORLD_BANK} | {w for _, w, *_ in free_sources.STATE_SERIES}
        names |= {n for n, _ in main.REGISTRY.values()} | {"npm downloads, weekly", "PyPI downloads, weekly"}
        names |= {s[0] for s in free_sources.SECTORS} | set(taxonomy.REGIONS.values())
        names |= {x for row in taxonomy.TYPES for x in row[1:]} | set(taxonomy.CATEGORY_LABEL.values())
        names |= {h for _, cols in main.HUBS.values() for _, h, _, _ in cols}
        names |= {h for h, _, _ in main.ALT_COLS.values()} | {"Market value"} | set(pp.ALT_SAY.values())
        for code in i18n.OTHER:
            c = i18n.CATALOGS[code]
            missing = sorted(n for n in names if n not in c["terms_exact"] and n.lower() not in c["terms"])
            self.assertEqual(missing, [], code)

    def test_dates_and_units(self):
        from datetime import datetime
        d = datetime(2026, 11, 29)
        self.assertEqual(i18n.date(d), "November 29, 2026")
        with i18n.use("zh"):
            self.assertEqual((i18n.date(d), i18n.date(d, "month"), i18n.date(d, "md")), ("2026年11月29日", "2026年11月", "11月29日"))
            self.assertEqual(pp.fmt(3.37e9, "USD"), ("$3.37B", ""))  # values keep their short form
            self.assertEqual(pp.fmt(1234, "employees"), ("1,234", "名员工"))
            self.assertEqual(i18n.term("unemployment rate (US states)"), "失业率（美国各州）")
        with i18n.use("es"):
            self.assertEqual((i18n.date(d), i18n.date(d, "short")), ("29 de noviembre de 2026", "29 nov 2026"))
            self.assertEqual(i18n.term("Population"), "Población")
            self.assertEqual(i18n.term("population"), "población")
            self.assertEqual(i18n.title("Apple · annual revenue"), "Apple · ingresos anuales")


if __name__ == "__main__":
    unittest.main()
