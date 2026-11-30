"""The site in languages other than English: which pages have a translation, the reviewed string catalogs (i18n/<lang>.json),
and the few helpers the pages use to speak the reader's language.

A translated page lives under its language's prefix (/zh/top, /es/companies) and is the English page rendered with the
language set for the request (LangPrefix, below). Only some pages are translated (phase 1): the home page, the type hubs,
/top and every ranking, /numbers with its filters, and the number and subject pages of the most read numbers (top_set in
main.py, prebuilt like every other site-wide list). Everything else stays English; a link to it from a translated page goes
to the English page, and an address under a prefix that has no translation leads to the English page.

What is translated: the interface, headings and the sentences the pages generate, figure names ("annual revenue"), units,
subject types and categories, and dates. What never is: values, company, project and model names, sources and quotes (countries and states
are named in the page's language, from the reviewed table i18n/places.json). Values keep
their language-neutral short form ($1.2T, 3.4B, 1,234) in every language, explained once per page; see doc/i18n.md.

Nothing here is translated by a machine at request time: every string comes from the catalogs in the repository, and
tests/test_i18n.py checks that every string the code asks for is in every catalog.
"""
import contextvars
import json
import os
import re
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(HERE, "i18n")
DEFAULT = "en"
SITE = "https://tallycatalog.com"


def _load():
    out = {}
    for name in sorted(os.listdir(DIR)) if os.path.isdir(DIR) else []:
        if name.endswith(".json") and name != "places.json":  # places.json holds place names, not a language
            with open(os.path.join(DIR, name), encoding="utf-8") as f:
                out[name[:-5]] = json.load(f)
    for c in out.values():  # figure names and units are looked up as written first, then whatever their case
        c["terms_exact"] = dict(c.get("terms", {}))
        for part in ("terms", "units"):
            c[part] = {k.lower(): v for k, v in c.get(part, {}).items()}
    return out


CATALOGS = _load()
# The languages, English first, then the others in the order their catalogs ask for. Adding one (ja, de...) is adding its file.
LANGS = (DEFAULT,) + tuple(sorted(CATALOGS, key=lambda k: (CATALOGS[k]["_meta"].get("order", 99), k)))
OTHER = LANGS[1:]
META = {DEFAULT: {"name": "English", "html_lang": "en", "hreflang": "en", "og_locale": "en_US"}} | {k: CATALOGS[k]["_meta"] for k in OTHER}

_lang = contextvars.ContextVar("tally_lang", default=DEFAULT)


def lang():
    """The language the page being built is in."""
    return _lang.get()


class use:
    """with i18n.use("zh"): build a page in that language (tests, prebuild)."""
    def __init__(self, code):
        self.code = code if code in LANGS else DEFAULT

    def __enter__(self):
        self.token = _lang.set(self.code)
        return self

    def __exit__(self, *exc):
        _lang.reset(self.token)


def t(s, **kw):
    """The interface string s (the English text is the key) in the page's language, its {fields} filled in."""
    code = _lang.get()
    out = s if code == DEFAULT else CATALOGS[code]["ui"].get(s, s)
    return out.format(**kw) if kw else out


def term(s):
    """A figure's name, a ranking's, an industry's, a type or a category ('annual revenue', 'banks', 'Valuation & funding')
    in the page's language; unchanged in English or when the catalog has no entry."""
    code = _lang.get()
    if code == DEFAULT or not s:
        return s
    c = CATALOGS[code]
    got = c["terms_exact"].get(s) or c["terms"].get(s.lower().strip())
    if got is None and s.endswith(" (US states)"):  # a ranking among states: 'unemployment rate (US states)'
        return t("{what} (US states)", what=term(s[:-12]))
    return s if got is None else got


def _load_places():
    """i18n/places.json: {'by_en': {English subject name: code}, lang: {code: name}} for the World Bank's countries (ISO3) and
    the states (USPS code). The names a page shows; never its URLs, data or quotes."""
    path = os.path.join(DIR, "places.json")
    if not os.path.exists(path):
        return {"by_en": {}}
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    out = {"by_en": {}, "en": {}, "search": raw.get("search", {})}
    for part in ("countries", "states"):
        for code, row in raw[part].items():
            for en in [row["en"]] + row.get("also", []):
                out["by_en"].setdefault(en, code)
            for k, v in row.items():
                if k != "also":
                    out.setdefault(k, {})[code] = v
    return out


PLACES = _load_places()


def place_code(name):
    """The ISO3 code of a country or the USPS code of a state named so on Tally ('Germany' -> 'DEU', 'California' -> 'CA');
    None for anything else. A country the table knows by another English name is found by its ISO code (taxonomy)."""
    code = PLACES["by_en"].get(name)
    if code is None and name:
        import taxonomy
        info = taxonomy.of(name) or {}
        if info.get("type") in taxonomy.GEOGRAPHIC:
            code = info.get("iso") or info.get("code")
    return code


def place(name):
    """A country's or a state's name in the page's language ('Germany' -> '德国', 'Alemania'); any other subject (a company,
    a project, a model) and every name on an English page unchanged."""
    code = _lang.get()
    if code == DEFAULT or not name:
        return name
    got = PLACES.get(code, {}).get(place_code(name))
    return got or name


def _fold(s):
    """Lower case without accents, for matching what was typed: 'México' and 'mexico' alike."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if not unicodedata.combining(c))


_HAN = re.compile(r"[\u4e00-\u9fff]")
_FIND = {}


def _finders():
    """Two patterns over folded text, built once: names in Chinese characters (matched anywhere: Chinese has no spaces) and
    names in Latin letters (matched as whole words), longest first, each to its English words. Places and figure words apart;
    a place spelt as in English (California, Chile) is kept, so that it still counts as a place named."""
    if _FIND:
        return _FIND
    places, words = {}, {}
    for code in OTHER:
        for c, name in PLACES.get(code, {}).items():
            en = PLACES["en"][c]
            places[_fold(name)] = en
            if code == "zh" and name.endswith("州") and len(name) > 2:
                places.setdefault(name[:-1], en)  # 加利福尼亚 as well as 加利福尼亚州
        extra = PLACES["search"].get(code, {})
        for k, c in extra.get("places", {}).items():
            places[_fold(k)] = PLACES["en"][c]
        for en, there in CATALOGS.get(code, {}).get("terms_exact", {}).items():  # the catalog's figure names, read back
            if isinstance(there, str) and there.strip() and _fold(there) != _fold(en):
                words.setdefault(_fold(there), en.lower())
        for k, en in extra.get("words", {}).items():
            words[_fold(k)] = en
    for part, table in (("places", places), ("words", words)):
        for script in ("han", "latin"):
            keys = sorted((k for k in table if bool(_HAN.search(k)) == (script == "han") and (part == "places" or _fold(table[k]) != k)), key=len, reverse=True)
            alt = "|".join(re.escape(k) for k in keys) or "(?!)"
            _FIND[(part, script)] = (re.compile(alt if script == "han" else rf"(?<![\w.])(?:{alt})(?![\w])"), table)
    return _FIND


def search_words(q):
    """What was typed in the search box with the names of countries and states in Chinese or Spanish read as their English
    names ('德国' -> 'germany', 'Alemania' -> 'germany', '加州' -> 'california'), and, once a place is found, the figure words
    and little words around it too ('PIB de Alemania' -> 'gdp germany', '德国GDP' -> 'germany gdp'). Unchanged when no place
    is named. Two regular expressions over a short string: microseconds."""
    if not q or not PLACES["by_en"]:
        return q
    f = _finders()
    low, hit = _fold(q), False

    def sub(part, script, text):
        nonlocal hit
        rx, table = f[(part, script)]

        def one(mt):
            nonlocal hit
            hit = hit or part == "places"
            return " " + table[mt.group(0)].lower() + " "
        return rx.sub(one, text)
    out = sub("places", "latin", sub("places", "han", low))
    if not hit:
        return q
    out = sub("words", "latin", sub("words", "han", out))
    return " ".join(out.split())


def unit(u):
    """A unit as shown after a value ('employees', 'mn (chained 2017)', '/share')."""
    code = _lang.get()
    if code == DEFAULT or not u:
        return u
    return CATALOGS[code]["units"].get(u.lower().strip(), u)


def value_text(s):
    """A value already formatted with its unit ('1,234 employees') with the unit in the page's language. The value itself
    ($3.37B, 1,234) never has a space in it."""
    if _lang.get() == DEFAULT or not s or " " not in s:
        return s
    v, u = s.split(" ", 1)
    return f"{v} {unit(u)}"


def title(s):
    """A number's title, 'Microsoft · annual revenue', with the figure's name translated, and the subject's too when it is a
    country or a state ('德国 · GDP'); a company's name never is."""
    if _lang.get() == DEFAULT or " · " not in (s or ""):
        return s
    who, what = s.rsplit(" · ", 1)
    return f"{place(who)} · {term(what)}"


def cap(s):
    return s[:1].upper() + s[1:] if s else s


_EN = {"long": "%B %-d, %Y", "month": "%B %Y", "short": "%b %-d, %Y", "mon": "%b %Y", "md": "%b %-d", "span": "%B %-d", "b": "%b"}


def date(d, style="long"):
    """A day in the page's language. style: long (November 29, 2026), month (November 2026), short (Nov 29, 2026), mon (Nov 2026),
    md (Nov 29), span (November 29), b (Nov)."""
    code = _lang.get()
    if code == DEFAULT:
        return d.strftime(_EN[style])
    f = CATALOGS[code]["_dates"]
    return f[style].format(y=d.year, m=d.month, d=d.day, B=f["months"][d.month - 1], b=f["months_short"][d.month - 1])


# ---------- addresses ----------

HUBS = ("/companies", "/countries", "/states", "/projects", "/models")
PAGES = ("/", "/top", "/numbers") + HUBS  # translated whatever their query (?sort=, ?type=, ?page=)
_TOP = {"get": lambda: (frozenset(), frozenset())}  # main.py sets it: (number ids, subject slugs) whose pages are translated


def set_top(get):
    """get() -> (number ids, subject slugs): the numbers and subjects whose pages have translations (main.top_set)."""
    _TOP.update(get=get, at=0)


def top():
    """(number ids, subject slugs) with translations, looked at again at most every few seconds: a page asks for every link."""
    import db
    now = time.monotonic()
    if _TOP.get("db") != db.DB_PATH or now - _TOP.get("at", 0) > 5:
        _TOP.update(v=_TOP["get"](), at=now, db=db.DB_PATH)
    return _TOP["v"]


def split(path):
    """('zh', '/top') for '/zh/top'; ('en', path) for an address with no language prefix. '/zh' and '/zh/' are the home page."""
    for code in OTHER:
        p = "/" + code
        if path == p or path.startswith(p + "/") or path.startswith(p + "?"):
            rest = path[len(p):]
            return code, (rest if rest.startswith("/") else "/" + rest)
    return DEFAULT, path


def prefixed(path, code=None):
    """The address of path's version in a language: '/top' -> '/zh/top', '/' -> '/zh/'. English addresses have no prefix."""
    code = code or _lang.get()
    if code == DEFAULT:
        return path
    return f"/{code}{path}" if path != "/" and not path.startswith("/?") else f"/{code}/{path[1:]}"


def translated(path):
    """True when the English page at path has translations. Addresses only: a page that does not exist is still 'translated'
    if its kind is (its translation is a 404 like the English one)."""
    base = path.split("#", 1)[0].split("?", 1)[0]
    if base in PAGES:
        return True
    parts = base.strip("/").split("/")
    if parts[0] == "top":
        return len(parts) <= 3
    if parts[0] == "c" and len(parts) in (2, 3) and all(parts):
        ids, slugs = top()
        if len(parts) == 2:
            return parts[1] in slugs
        import public_pages as pp
        return pp.paths()["by_path"].get(base) in ids
    return False


def alternates(path):
    """The <link rel="alternate" hreflang> tags of a translated page, the same on every language version, with x-default the
    English page. Empty for a page with no translations."""
    if not translated(path):
        return ""
    tags = [f'<link rel="alternate" hreflang="{META[c]["hreflang"]}" href="{SITE}{_attr(prefixed(path, c))}">' for c in LANGS]
    return "".join(tags) + f'<link rel="alternate" hreflang="x-default" href="{SITE}{_attr(path)}">'


def sitemap_links(path):
    """The xhtml:link alternates of an address in a site map file (path with or without its language prefix)."""
    base = split(path)[1]
    if not translated(base):
        return ""
    return "".join(f'<xhtml:link rel="alternate" hreflang="{META[c]["hreflang"]}" href="{SITE}{_attr(prefixed(base, c))}"/>' for c in LANGS) + \
        f'<xhtml:link rel="alternate" hreflang="x-default" href="{SITE}{_attr(base)}"/>'


def _attr(s):
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def switcher(path):
    """The language links in a page's header: each language's version of this page, or its home page where this page has none."""
    has = translated(path)
    here = _lang.get()
    out = []
    for c in LANGS:
        href = prefixed(path if has else "/", c)
        name = META[c]["name"]
        if c == here:
            out.append(f'<b aria-current="true" lang="{META[c]["html_lang"]}">{name}</b>')
        else:
            out.append(f'<a href="{_attr(href)}" hreflang="{META[c]["hreflang"]}" lang="{META[c]["html_lang"]}" data-lang>{name}</a>')
    return '<span class="langs" style="display:inline-flex;gap:8px;font-size:13px">' + "".join(out) + "</span>"


_LINK = re.compile(r'(\b(?:href|action)=")(/(?!/)[^"]*)(")')


def localize(html, code=None):
    """Point a page's own links at their version in its language, where they have one. The page stays a reader's way round
    one language; a link to a page that is only in English goes to the English page."""
    code = code or _lang.get()
    if code == DEFAULT:
        return html

    def one(mt):
        p = mt.group(2).replace("&amp;", "&")
        if p.startswith("/" + code + "/") or p == "/" + code or not translated(p):
            return mt.group(0)
        return mt.group(1) + prefixed(mt.group(2), code) + mt.group(3)
    return _LINK.sub(one, html)


def js():
    """The few strings the page's script shows (pub.js), for a page not in English: a script tag setting window.TALLY_T."""
    code = _lang.get()
    if code == DEFAULT:
        return ""
    data = json.dumps(CATALOGS[code].get("js", {}), ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f'<script>window.TALLY_T={data};window.TALLY_LANG="{code}";</script>'


# ---------- routing ----------

class LangPrefix:
    """ASGI middleware: a request for /zh/<page> is served by the English route for /<page>, with the language set for the
    request, when that page has a translation. /zh redirects to /zh/; an address under a prefix with no translation leads
    to the English page (302: the page may join the translated set later). Redirects the English route makes keep the prefix.
    There is no redirect by Accept-Language: every version is reachable by its own address, for readers and crawlers alike."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        code, rest = split(scope["path"])
        if code == DEFAULT:
            token = _lang.set(DEFAULT)
            try:
                return await self.app(scope, receive, send)
            finally:
                _lang.reset(token)
        query = scope.get("query_string", b"").decode("latin-1")
        if scope["path"] == "/" + code:
            return await _redirect(send, f"/{code}/" + ("?" + query if query else ""), 301)
        if not translated(rest + ("?" + query if query else "")):
            return await _redirect(send, rest + ("?" + query if query else ""), 302)
        raw = scope.get("raw_path") or scope["path"].encode("utf-8")
        inner = dict(scope, path=rest, raw_path=raw[len(code) + 1:] or b"/", tally_lang=code, tally_path=scope["path"])

        async def send_prefixed(msg):  # a redirect made by the English route (a renamed number) stays in the language
            if msg["type"] == "http.response.start" and 300 <= msg["status"] < 400:
                hs = []
                for k, v in msg.get("headers", []):
                    if k.lower() == b"location":
                        loc = v.decode("latin-1")
                        if loc.startswith("/") and not loc.startswith("//") and split(loc)[0] == DEFAULT and translated(loc):
                            v = prefixed(loc, code).encode("latin-1")
                    hs.append((k, v))
                msg = dict(msg, headers=hs)
            await send(msg)
        token = _lang.set(code)
        try:
            await self.app(inner, receive, send_prefixed)
        finally:
            _lang.reset(token)


async def _redirect(send, location, status):
    await send({"type": "http.response.start", "status": status, "headers": [(b"location", location.encode("latin-1")), (b"content-length", b"0")]})
    await send({"type": "http.response.body", "body": b""})
