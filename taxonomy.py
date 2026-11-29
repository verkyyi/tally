"""What kind of thing each subject is, and what each number measures, worked out from the numbers themselves.

Nothing here is labelled by hand. A subject is a listed company because the SEC files its figures, a US state because its numbers
are state series (free_sources.STATE_SERIES), a country because the World Bank or a US agency (BLS, BEA, the Fed...) reports on it, an AI model maker because its numbers come from Hugging Face, and so on; a number is about
hiring or the economy because of what its title says it measures. When a new kind of source is added, this is where it
gets a place, so search, the catalog, the hubs and the subject pages all describe it the same way.
"""
import re
import threading
import time

import core
import db
import free_sources

# (key, label, short label for a chip, plural for a hub page heading)
TYPES = (("listed", "Listed company", "Listed", "listed companies"),
         ("private", "Private company", "Private", "private companies"),
         ("country", "Country", "Country", "countries"),
         ("state", "US state", "US state", "US states"),
         ("project", "Open-source project", "Project", "open-source projects"),
         ("model", "AI model", "AI model", "AI model makers"),
         ("accelerator", "Accelerator", "Accelerator", "accelerators"),
         ("investor", "Investor", "Investor", "investors"),
         ("sector", "Sector", "Sector", "sectors"))
TYPE_LABEL = {k: label for k, label, _, _ in TYPES}
TYPE_SHORT = {k: short for k, _, short, _ in TYPES}

CATEGORIES = (("financials", "Financials"), ("funding", "Valuation & funding"), ("hiring", "Hiring"), ("pricing", "Pricing & product"),
              ("adoption", "Adoption"), ("economy", "Economy"), ("society", "Population & society"), ("other", "Other"))
CATEGORY_LABEL = dict(CATEGORIES)
GEOGRAPHIC = ("country", "state")  # measured as places are: by their economy and their people (category(country=True))

REGISTRIES = {"gh": "GitHub", "npm": "npm", "pypi": "PyPI", "crates": "crates.io", "docker": "Docker Hub", "hf": "Hugging Face"}
PROJECT_SOURCES = ("gh", "npm", "pypi", "crates", "docker")
_REGISTRY_COUNT = re.compile(r"\bstars?\b|downloads|\blikes\b|\bpulls\b|stargazers", re.I)  # what only a registry counts: a company's customers are not

# What a number measures, tried in this order on the words after " · ". Order matters where words overlap: "latest round size"
# is funding before anything else reads "size"; "GitHub stars" is adoption before "price" could match a package name.
_CAT = (("adoption", re.compile(r"\bstars?\b|downloads|\blikes\b|\bpulls\b|installs|stargazers|customers|\busers\b|subscribers", re.I)),
        ("hiring", re.compile(r"\broles?\b|headcount|employees?\b|hiring|job (openings|posts?)|\bstaff\b", re.I)),
        ("funding", re.compile(r"valuation|funding|\bround|raised|fund size|investments|\bdeals\b|\bipo\b", re.I)),
        ("pricing", re.compile(r"price|\bplans?\b|launch|\brating|\bseats?\b|\btier\b|per million", re.I)),
        ("financials", re.compile(r"revenue|income|profit|cash|earnings per share|\beps\b|assets|equity|research and development|capital expenditure|"
                                  r"shares outstanding|market cap|expense|\bdebt\b|indebted|loss\b|commitments|committed spend", re.I)),
        ("society", re.compile(r"population|life expectancy|fertility|internet users|urban|literacy|birth|death", re.I)),
        ("economy", re.compile(r"\bgdp\b|gross domestic|growth|inflation|unemployment|\brates?\b|consumer price|\bcpi\b|price index|yield|\bdebt\b|"
                               r"exports|imports|payroll|jobless|housing|money supply|saving|retail sales|industrial production|productivity|credit", re.I)))


# The World Bank's regions, as its country list (api.worldbank.org/v2/country) gives them, by ISO 3166 alpha-3 code. Its
# countries keep their region for years; read once on 2026-11-29 rather than on every start. The Bank's own name for the
# Middle East region also lists Afghanistan and Pakistan; the shorter one reads better beside a country.
_REGION_CODES = {
    'East Asia & Pacific': "ASM AUS BRN CHN FJI FSM GUM HKG IDN JPN KHM KIR KOR LAO MAC MHL MMR MNG MNP MYS NCL NRU NZL PHL PLW PNG PRK PYF SGP SLB THA TLS TON TUV VNM VUT WSM",
    'Europe & Central Asia': "ALB AND ARM AUT AZE BEL BGR BIH BLR CHE CHI CYP CZE DEU DNK ESP EST FIN FRA FRO GBR GEO GIB GRC GRL HRV HUN IMN IRL ISL ITA KAZ KGZ LIE LTU LUX LVA MCO MDA MKD MNE NLD NOR POL PRT ROU RUS SMR SRB SVK SVN SWE TJK TKM TUR UKR UZB XKX",
    'Latin America & Caribbean': "ABW ARG ATG BHS BLZ BOL BRA BRB CHL COL CRI CUB CUW CYM DMA DOM ECU GRD GTM GUY HND HTI JAM KNA LCA MAF MEX NIC PAN PER PRI PRY SLV SUR SXM TCA TTO URY VCT VEN VGB VIR",
    'Middle East & North Africa': "AFG ARE BHR DJI DZA EGY IRN IRQ ISR JOR KWT LBN LBY MAR MLT OMN PAK PSE QAT SAU SYR TUN YEM",
    'North America': "BMU CAN USA",
    'South Asia': "BGD BTN IND LKA MDV NPL",
    'Sub-Saharan Africa': "AGO BDI BEN BFA BWA CAF CIV CMR COD COG COM CPV ERI ETH GAB GHA GIN GMB GNB GNQ KEN LBR LSO MDG MLI MOZ MRT MUS MWI NAM NER NGA RWA SDN SEN SLE SOM SSD STP SWZ SYC TCD TGO TZA UGA ZAF ZMB ZWE",
}
REGIONS = {code: region for region, codes in _REGION_CODES.items() for code in codes.split()}

def source(skill):
    """The public source a number is read from, from its skill: 'free|sec|0000320193|…' -> 'sec'. None for a researched number."""
    parts = (skill or "").split("|")
    return parts[1] if len(parts) > 1 and parts[0] == "free" else None


def category(title, country=False):
    """Which part of the record a number belongs to, from what it measures (the title after ' · ').
    For a country everything is the economy unless it is about its people: a country's 'job openings' or 'total assets' of
    its central bank are economic series, not hiring or a balance sheet."""
    what = (title or "").split(" · ")[-1]
    if country:
        return "society" if _CAT[5][1].search(what) else "economy"
    return next((k for k, rx in _CAT[:5] if rx.search(what)), "other")  # the economy and society are what countries are measured by: a YC "productivity companies" count is neither


def subject_type(numbers):
    """A subject's type from its numbers: [(skill, template_id, title)].

    The SEC files only for listed companies; the state series (free_sources.STATE_SERIES) are only about a US state; the
    World Bank and the US agencies' national series (free_sources.MACRO) report only on countries. One such number decides.
    A template pack (accelerator, sector, investor) decides next. Then any number from company research (a valuation, open
    roles, a price) makes it a private company, even when it also has GitHub stars. What is left is measured only by
    registries: an AI model maker when Hugging Face holds most of its numbers and it has no GitHub repository, otherwise an
    open-source project."""
    srcs = [source(s) for s, _, _ in numbers]
    if "sec" in srcs:
        return "listed"
    if any(free_sources.state_of(s) for s, _, _ in numbers):  # before the country: "United States" is measured by national series only
        return "state"
    if "wb" in srcs or any(s in free_sources.MACRO for s in srcs):
        return "country"
    for _, tid, _ in numbers:
        tid = tid or ""
        if tid.startswith("acc_") or tid.startswith("yc_"):
            return "accelerator"
        if tid.startswith("sector_"):
            return "sector"
        if tid.startswith("inv_"):
            return "investor"
    if "yc" in srcs:
        return "accelerator"
    hf = sum(1 for s in srcs if s == "hf")
    registry = sum(1 for (s, _, t), src in zip(numbers, srcs) if src in PROJECT_SOURCES or (src is None and _REGISTRY_COUNT.search(t.split(" · ")[-1])))
    if len(numbers) - hf - registry > 0:  # something only research or a company's own pages give: a company
        return "private"
    if hf and hf >= registry and not any(x == "gh" for x in srcs):  # a GitHub repository makes it a project that also hosts models (Qdrant)
        return "model"
    return "project" if registry else "private"


def _attributes(kind, numbers, ticker=None, sector=None):
    """What identifies a subject of this type at a glance: a ticker and industry, an ISO code, a registry and repository."""
    out = {}
    if kind == "listed":
        if ticker:
            out["ticker"] = ticker
        if sector:
            out["industry"] = sector
    elif kind == "country":
        iso = next((s.split("|")[3] for s, _, _ in numbers if source(s) == "wb" and len(s.split("|")) > 3), None)
        if iso:
            out["iso"] = iso
            if iso in REGIONS:
                out["region"] = REGIONS[iso]
    elif kind == "state":
        code = next((c for s, _, _ in numbers if (c := free_sources.state_of(s))), None)
        if code:
            out["code"] = code
    elif kind in ("project", "model"):
        seen = {}
        for s, _, _ in numbers:
            src = source(s)
            if src in REGISTRIES:
                seen.setdefault(src, s.split("|")[2] if len(s.split("|")) > 2 else "")
        if seen:
            src = max(seen, key=lambda k: (k == "gh", sum(1 for x, _, _ in numbers if source(x) == k)))  # a GitHub repository names a project best
            out["registry"] = REGISTRIES[src]
            if seen[src]:
                out["repo"] = seen[src]
            if kind == "model" and seen.get("hf"):  # a model maker is its Hugging Face organisation, not its first model
                out["repo"] = seen["hf"].split("/")[0]
            others = [REGISTRIES[k] for k in seen if k != src]
            if others:
                out["also"] = others
    return out


def build():
    """{'subjects': {name: {'type', 'n', attributes…}}, 'cats': {number id: category}, 'counts': {(type, category): numbers}}.
    One read of the numbers' titles and skills; the tickers and industries from their own small tables."""
    import public_pages as pp  # the subject of a number is worked out the one way the pages do
    by = {}
    rows = db.q(f"SELECT id, title, company, skill, template_id FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id")
    for m in rows:
        by.setdefault(pp.subject(m), []).append(m)
    ticker = {r["subject"]: r["alias"].upper() for r in db.q("SELECT alias, subject FROM aliases WHERE kind='ticker'")}
    sector = {r["subject"]: r["label"] for r in db.q("SELECT subject, label FROM sectors") if r["label"]}
    subjects, cats, counts = {}, {}, {}
    for name, ms in by.items():
        numbers = [(m["skill"] or "", m["template_id"] or "", m["title"] or "") for m in ms]
        kind = subject_type(numbers)
        subjects[name] = {"type": kind, "n": len(ms)} | _attributes(kind, numbers, ticker.get(name), sector.get(name))
        for m in ms:
            c = category(m["title"], kind in GEOGRAPHIC)
            cats[m["id"]] = c
            counts[(kind, c)] = counts.get((kind, c), 0) + 1
    return {"subjects": subjects, "cats": cats, "counts": counts}


_cache = {"key": None, "v": None, "checked": 0.0}
_lock = threading.Lock()


def get():
    """build(), kept like public_pages.groups(): one thread at a time looks, at most every five seconds, whether the numbers have
    changed (their count and newest id, and the minute's turn for a rename), and the others serve the copy in hand.
    prebuild.py's copy is used when the web process has one (main._prebuilt('taxonomy'))."""
    have = _cache["key"] is not None and _cache["key"][0] == db.DB_PATH
    if have and time.time() - _cache["checked"] < 5:
        return _cache["v"]
    if have and not _lock.acquire(blocking=False):
        return _cache["v"]
    if not have:
        _lock.acquire()
    try:
        if _cache["key"] is not None and _cache["key"][0] == db.DB_PATH and time.time() - _cache["checked"] < 5:
            return _cache["v"]
        sig = db.one("SELECT COUNT(*) n, MAX(id) top FROM metrics")
        _cache["checked"] = time.time()
        key = (db.DB_PATH, sig["n"], sig["top"], int(time.time() // 60))
        if _cache["key"] != key:
            _cache.update(key=key, v=_prebuilt() or build())
    finally:
        _lock.release()
    return _cache["v"]


def _prebuilt():
    """prebuild.py's copy, when it is for the numbers in the database now (the same count): a fresh import is never hidden."""
    import sys
    main = sys.modules.get("main")
    got = main._prebuilt("taxonomy") if main else None
    if got and len(got.get("cats", {})) == db.one(f"SELECT COUNT(*) n FROM metrics WHERE NOT ({core.FOLDED})")["n"]:
        return got
    return None


def of(name):
    """{'type', 'n', attributes…} for a subject, or None when nothing is tracked under that name."""
    return get()["subjects"].get(name)


def type_of(name):
    return (of(name) or {}).get("type")


def category_of(mid):
    return get()["cats"].get(mid, "other")


def chips(info):
    """The few words that place a subject: ['Listed', 'AAPL', 'Electronic Computers'], ['Country', 'DEU'], ['Project', 'GitHub']."""
    if not info:
        return []
    k = info["type"]
    out = [TYPE_SHORT[k]]
    if k == "listed":
        out += [x for x in (info.get("ticker"), info.get("industry")) if x]
    elif k == "country" and info.get("iso"):
        out.append(info["iso"])
    elif k == "state" and info.get("code"):
        out.append(info["code"])
    elif k in ("project", "model") and info.get("registry"):
        out.append(info["registry"])
    return out


_PERIOD = re.compile(r"period (?:ending|beginning) (\d{4})-(\d\d)")
_YEAR = re.compile(r",\s*((?:19|20)\d\d)\b")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_EVERY = {"npm": "npm weekly", "pypi": "PyPI weekly", "crates": "crates.io weekly", "hf": "Hugging Face 30 days", "docker": "Docker Hub total", "gh": "GitHub now",
          "jobs": "job board now", "yc": "YC directory"}


def provenance(skill, quote=None, as_of=None, source_url=None):
    """Where and when a value comes from, in a few words for a search row: '10-K Sep 2026', 'World Bank 2025', 'FRED Oct 2026',
    'npm weekly'. A researched number names the site it was read from and the month."""
    src = source(skill)
    month = lambda y, mo: f"{_MONTHS[int(mo) - 1]} {y}" if 1 <= int(mo) <= 12 else y
    p = _PERIOD.search(quote or "")
    if src == "sec":
        import public_pages as pp
        form = pp.filing(quote) or "SEC"
        return f"{form} {month(p.group(1), p.group(2))}" if p else (f"{form} {month(as_of[:4], as_of[5:7])}" if as_of else form)
    if src == "wb":
        y = _YEAR.search(quote or "")
        return f"World Bank {y.group(1) if y else (as_of or '')[:4]}".strip()
    if src in free_sources.MACRO:  # 'BLS Oct 2026', 'Federal Reserve Oct 2026'
        who = free_sources.AGENCY_NAME[src]
        return f"{who} {month(p.group(1), p.group(2))}" if p else (f"{who} {month(as_of[:4], as_of[5:7])}" if as_of else who)
    if src == "hf" and (skill or "").endswith("|likes"):
        return "Hugging Face total"
    if src in _EVERY:
        return _EVERY[src]
    host = core.domain(source_url) if source_url else ""
    when = month(as_of[:4], as_of[5:7]) if as_of and len(as_of) >= 7 else ""
    return " ".join(x for x in (host, when) if x) or None
