"""Numbers read straight from free public APIs: no search, no model, no cost. A metric names its source in `skill`:
  free|gh|<owner/repo>|stargazers_count     GitHub repository API
  free|npm|<package>                        npm downloads, last week
  free|pypi|<package>                       PyPI downloads, last week
  free|yc|<batches|tags|industries|companies>|<slug>   the open Y Combinator directory
  free|jobs|<greenhouse|ashby|lever>|<board>  the company's public job board: how many postings it lists
  free|hf|<owner/model>|<downloads|likes>   Hugging Face model API: downloads over the last 30 days, or likes
  free|crates|<crate>                       crates.io downloads, the last whole week (Monday to Sunday)
  free|docker|<namespace/repo>              Docker Hub pulls, all time
  free|sec|… free|wb|…                      SEC filings, World Bank indicators
  free|bls|… free|bea|… free|frb|… …        US agencies' own series (see AGENCIES below); free|fred|… is no longer read
Each reader returns {"value", "quote", "evidence_url"} or None."""
import csv
import io
import json
import os
import time

import re

import httpx

_cache = {}
CACHE_ENTRIES, CACHE_MAX_BYTES = 8, 1_000_000  # responses kept for the readers that share them; a parsed megabyte is several in memory
SEC_GAP = 0.15
_last_sec = [0.0]
CRATES_GAP = 1.0  # crates.io asks crawlers for at most one request a second
_last_crates = [0.0]


def _get(url, ttl=1800):
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    for attempt in range(5):  # a polite client: wait when asked to, then try again
        if ".sec.gov/" in url:  # the SEC asks for no more than ten requests a second from one client
            time.sleep(max(0.0, _last_sec[0] + SEC_GAP - time.time()))
            _last_sec[0] = time.time()
        if "crates.io/" in url:
            time.sleep(max(0.0, _last_crates[0] + CRATES_GAP - time.time()))
            _last_crates[0] = time.time()
        r = httpx.get(url, timeout=30, headers={"User-Agent": "tally-catalog https://tallycatalog.com", "Accept": "application/json"}, follow_redirects=True)
        if r.status_code != 429:
            break
        time.sleep(min(float(r.headers.get("retry-after") or 0) or 6 * (attempt + 1), 30))
    if "/downloads/range/" in url:
        time.sleep(0.4)
    if r.status_code != 200:
        raise RuntimeError(f"{url} -> {r.status_code}")
    now = time.time()
    for k in [k for k, (at, _) in _cache.items() if now - at > 6 * 3600]:  # nothing is kept past the longest time any caller asks for
        _cache.pop(k, None)
    got = r.json()
    if len(r.content) > CACHE_MAX_BYTES:  # a large filing is read once and let go: kept, 48 of them held the web process past its memory (2026-11-29)
        return got
    while len(_cache) >= CACHE_ENTRIES:
        _cache.pop(min(_cache, key=lambda k: _cache[k][0]), None)
    _cache[url] = (now, got)
    return got


FRED_GAP = 1.0  # FRED turns a burst of downloads away (403) for a while: one a second, as a bulk run of state series needs
_last_fred = [0.0]


def _get_csv(url, ttl=3600):
    """Rows of a CSV file (FRED's downloads), header first. Paced, and asked again after a wait when FRED turns it away."""
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    for attempt in range(4):
        time.sleep(max(0.0, _last_fred[0] + FRED_GAP - time.time()))
        _last_fred[0] = time.time()
        r = httpx.get(url, timeout=60, headers={"User-Agent": "tally-catalog https://tallycatalog.com"}, follow_redirects=True)
        if r.status_code not in (403, 429):
            break
        time.sleep(min(float(r.headers.get("retry-after") or 0) or 20 * (attempt + 1), 60))
    if r.status_code != 200:
        raise RuntimeError(f"{url} -> {r.status_code}")
    rows = [line.split(",") for line in r.text.strip().splitlines()]
    _cache[url] = (time.time(), rows)
    return rows


def fred_points(series):
    """For comparison only, never for the record (FRED's terms forbid keeping its content in a database): setup_demo.py
    resource_macro checks each agency series against its FRED copy with it.
    [(YYYY-MM-DD, value, page, note)] for a FRED series, oldest first. FRED dates a monthly or quarterly value by the first
    day of its period; a missing value (".") is left out."""
    rows = _get_csv(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}")
    page = f"https://fred.stlouisfed.org/series/{series}"
    out = []
    for r in rows[1:]:
        try:
            out.append((r[0], float(r[1]), page, f"FRED series {series}, period beginning {r[0]}"))
        except (ValueError, IndexError):
            continue
    return out


def wb_points(indicator, country):
    """[(YYYY-12-31, value, page, note)] for a World Bank indicator in one country (ISO3 code), oldest first."""
    d = _get(f"https://api.worldbank.org/v2/country/{country}/indicator/{indicator}?format=json&per_page=200", ttl=24 * 3600)
    rows = d[1] if isinstance(d, list) and len(d) > 1 and d[1] else []
    page = f"https://data.worldbank.org/indicator/{indicator}?locations={rows[0]['country']['id'] if rows else country}"
    return sorted((f'{x["date"]}-12-31', float(x["value"]), page, f'World Bank, {x["indicator"]["value"]}, {x["date"]}')
                  for x in rows if x.get("value") is not None and str(x.get("date", "")).isdigit())


SEC = "https://data.sec.gov/api/xbrl/companyconcept/CIK{}/{}/{}.json"
_KIND = {"q": re.compile(r"^CY\d{4}Q\d$"), "a": re.compile(r"^CY\d{4}$"), "i": re.compile(r"I$")}


def sec_points(spec):
    """Every value a listed company has reported to the SEC for one figure: [(period end, value, filing address, note)], oldest first.
    spec: free|sec|<10-digit CIK>|<taxonomy>:<concept>|<q quarterly, a annual, i a level at a date>|<unit>.
    A fourth quarter is rarely filed on its own, so it is taken as the fiscal year minus its first three quarters, and marked as such."""
    p = spec.split("|")
    tax, concepts = p[3].split(":")
    kind, unit = p[4], (p[5] if len(p) > 5 else "USD")
    facts = []  # a company may have reported the same figure under different labels over the years: they are read in order, the later label winning
    for concept in concepts.split("+"):
        try:
            facts += _get(SEC.format(p[2], tax, concept), ttl=6 * 3600)["units"].get(unit, [])
        except Exception:
            continue
    url = lambda x: f'https://www.sec.gov/Archives/edgar/data/{int(p[2])}/{x["accn"].replace("-", "")}/'
    out = {}
    for x in facts:
        if x.get("frame") and _KIND[kind].search(x["frame"]):
            out[x["end"]] = (x["end"], x["val"], url(x), f'{x["form"]} filed {x.get("filed", "")}')
    if kind == "q":
        quarters = [x for x in facts if x.get("frame") and _KIND["q"].search(x["frame"]) and x.get("start")]
        for y in facts:
            if y.get("frame") and _KIND["a"].search(y["frame"]) and y.get("start") and y["end"] not in out:
                three = [q for q in quarters if y["start"] <= q["start"] and q["end"] < y["end"]]
                if len({q["end"] for q in three}) == 3:
                    out[y["end"]] = (y["end"], y["val"] - sum({q["end"]: q["val"] for q in three}.values()), url(y), f'fiscal year minus its first three quarters ({y["form"]} filed {y.get("filed", "")})')
    return [out[k] for k in sorted(out)]


def board(provider, slug):
    """(postings listed, the board's public address) from the job board's own public API."""
    if provider == "greenhouse":
        d = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", ttl=600)
        return len(d["jobs"]), f"https://job-boards.greenhouse.io/{slug}"
    if provider == "ashby":
        d = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", ttl=600)
        return sum(1 for j in d["jobs"] if j.get("isListed", True)), f"https://jobs.ashbyhq.com/{slug}"
    if provider == "lever":
        return len(_get(f"https://api.lever.co/v0/postings/{slug}?mode=json", ttl=600)), f"https://jobs.lever.co/{slug}"
    raise RuntimeError(f"unknown job board {provider}")


def is_free(m):
    return ((m or {}).get("skill") or "").startswith("free|")


def read(spec):
    p = spec.split("|")
    try:
        if p[1] == "gh":
            d = _get(f"https://api.github.com/repos/{p[2]}", ttl=600)
            return {"value": d[p[3]], "quote": f'"{p[3]}": {d[p[3]]}', "evidence_url": d.get("html_url") or f"https://github.com/{p[2]}"}
        if p[1] == "npm":
            d = _get(f"https://api.npmjs.org/downloads/point/last-week/{p[2]}", ttl=600)
            return {"value": d["downloads"], "quote": f'{d["downloads"]} downloads from {d["start"]} to {d["end"]}', "evidence_url": f"https://www.npmjs.com/package/{p[2]}"}
        if p[1] == "pypi":
            d = _get(f"https://pypistats.org/api/packages/{p[2]}/recent", ttl=600)
            return {"value": d["data"]["last_week"], "quote": f'last_week: {d["data"]["last_week"]}', "evidence_url": f"https://pypistats.org/packages/{p[2]}"}
        if p[1] == "hf":
            d = _get(f"https://huggingface.co/api/models/{p[2]}", ttl=600)
            n = d[p[3]]
            what = "downloads in the last 30 days" if p[3] == "downloads" else "likes"
            return {"value": n, "quote": f"{n:,} {what} (Hugging Face model API, {d.get('id') or p[2]})", "evidence_url": f"https://huggingface.co/{p[2]}"}
        if p[1] == "crates":
            weeks = _weekly(crate_days(p[2]))
            if not weeks:
                return None
            end, n = weeks[-1]
            return {"value": n, "as_of": end, "quote": f"{n:,} downloads in the week ending {end} (crates.io daily download counts)", "evidence_url": f"https://crates.io/crates/{p[2]}"}
        if p[1] == "docker":
            d = _get(f"https://hub.docker.com/v2/repositories/{p[2]}/", ttl=600)
            n = d["pull_count"]
            page = f"https://hub.docker.com/_/{p[2][8:]}" if p[2].startswith("library/") else f"https://hub.docker.com/r/{p[2]}"
            return {"value": n, "quote": f'"pull_count": {n} (Docker Hub, {p[2]})', "evidence_url": page}
        if p[1] == "jobs":
            n, url = board(p[2], p[3])
            if not n:  # a board that answers with nothing listed is far more often a moved board than a company with no openings
                return None
            return {"value": n, "quote": f"{n} postings listed on the public job board ({p[2].title()})", "evidence_url": url}
        if p[1] == "tally":
            return own(p[2])
        if p[1] == "sec":
            pts = sec_points(spec)
            if not pts:
                return None
            d, v, url, note = pts[-1]
            return {"value": v, "quote": f'{p[3].split(":")[1]}, period ending {d}: {v:,.0f} ({note})', "evidence_url": url,
                    "as_of": d + "T00:00:00Z"}  # the period the filing reports, not the day it was read
        if p[1] == "wb" or p[1] in AGENCIES:  # FRED is not read for the record (its terms): fred_points is kept to compare, in setup_demo.py resource_macro
            pts = wb_points(p[2], p[3]) if p[1] == "wb" else agency_points(spec, latest=True)
            if not pts:
                return None
            d, v, url, note = pts[-1]
            return {"value": v, "quote": f"{note}: {v:,.0f}" if abs(v) >= 1000 else f"{note}: {v:g}", "evidence_url": url,
                    "as_of": d + "T00:00:00Z"}  # the period the figure is for, not the day it was read
        if p[1] == "yc" and p[2] == "series":  # the newest full batch; its history is every batch before it
            b = [v for v in _get("https://yc-oss.github.io/api/meta.json")["batches"].values() if v["count"] >= 100][0]
            return {"value": b["count"], "quote": f'{b["name"]}: {b["count"]} companies', "evidence_url": "https://www.ycombinator.com/companies"}
        if p[1] == "yc":
            d = _get("https://yc-oss.github.io/api/meta.json")[p[2]][p[3]]
            return {"value": d["count"], "quote": f'{d["name"]}: {d["count"]} companies', "evidence_url": "https://www.ycombinator.com/companies"}
    except Exception as e:  # a source that is down or renamed gives no value, never a guess
        print("free source failed:", spec, str(e)[:100])
    return None


def _weekly(days):
    """[(date, n)] daily -> [(sunday, weekly sum)] for whole Monday-to-Sunday weeks, leading empty weeks dropped."""
    from datetime import date, timedelta
    weeks = {}
    for d, n in days:
        y, m, dd = map(int, d.split("-"))
        dt = date(y, m, dd)
        end = dt + timedelta(days=6 - dt.weekday())
        w = weeks.setdefault(end, [0, 0])
        w[0] += n
        w[1] += 1
    out = [(k.isoformat(), v[0]) for k, v in sorted(weeks.items()) if v[1] == 7]
    while out and out[0][1] == 0:
        out.pop(0)
    return out


def crate_days(crate):
    """[(YYYY-MM-DD, downloads)] for the last 90 days of a crate, oldest first. crates.io counts its newest versions one by one
    and the rest together ("extra_downloads"): a day's total is the sum of both. Today (UTC) is still being counted and is left out."""
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    d = _get(f"https://crates.io/api/v1/crates/{crate}/downloads", ttl=3600)
    days = {}
    for x in d.get("version_downloads", []) + (d.get("meta") or {}).get("extra_downloads", []):
        if x["date"] < today:
            days[x["date"]] = days.get(x["date"], 0) + x["downloads"]
    return sorted(days.items())


def pypi_log(package):
    """Weekly downloads of a package for the years the PyPI statistics site no longer keeps: [(sunday, n, url, note)].
    PyPI publishes a log of every download; ClickHouse keeps a public copy of it, counted per day back to 2016. Mirrors
    are left out the way the statistics site leaves them out, and the two agree to within about half a percent on the
    days both have. Empty when the copy cannot be reached: the recent 180 days still come from the statistics site."""
    name = re.sub(r"[-_.]+", "-", package.lower())
    if not re.fullmatch(r"[a-z0-9-]+", name):
        return []
    sql = (f"SELECT date, sum(count) FROM pypi.pypi_downloads_per_day_by_version_by_installer_by_type WHERE project='{name}' "
           "AND installer NOT IN ('bandersnatch','z3c.pypimirror','Artifactory','devpi') GROUP BY date ORDER BY date FORMAT TSV")
    try:
        r = httpx.post("https://sql-clickhouse.clickhouse.com/?user=demo", content=sql, timeout=120, headers={"User-Agent": "tally-catalog"})
        if r.status_code != 200:
            raise RuntimeError(f"answered {r.status_code}")
        days = [(a, int(b)) for a, b in (line.split("\t") for line in r.text.strip().splitlines() if "\t" in line)]
    except Exception as e:
        print("pypi log not read:", package, str(e)[:100])
        return []
    return [(d, n, f"https://clickpy.clickhouse.com/dashboard/{name}", "weekly downloads, from PyPI's public download log (ClickHouse copy)") for d, n in _weekly(days)]


# Tally's own figures, kept in the open like any other number: what the record holds, and who comes to read it.
# The site counts a page view and a distinct visitor per day itself, with no cookies and no stored addresses.
OWN = {"numbers": ("Tally · numbers tracked", "How many numbers does Tally track?", "numbers"),
       "values": ("Tally · dated values on record", "How many dated values, each with its source, does Tally hold?", "values"),
       "subjects": ("Tally · companies and projects covered", "How many companies and projects does Tally cover?", "subjects"),
       "visitors": ("Tally · daily visitors", "How many distinct visitors did tallycatalog.com have in a day? (Visitors not identified as crawlers; some crawlers that do not name themselves are counted.)", "visitors"),
       "clicks": ("Tally · daily clicks from Google Search", "How many times did someone click through to tallycatalog.com from Google Search in a day, as Google Search Console reports it?", "clicks"),
       "impressions": ("Tally · daily Google Search impressions", "How many times did a page of tallycatalog.com appear in Google Search results in a day, as Google Search Console reports it?", "impressions"),
       "google": ("Tally · daily visits carrying a Google referrer", "How many distinct visitors arrived at tallycatalog.com naming Google as the page they came from, in a day? (Many crawlers name Google falsely: Search Console counted about a fifteenth as many clicks. The clicks figure is the one to trust.)", "visitors"),
       "views": ("Tally · daily page views", "How many pages did visitors open on tallycatalog.com in a day? (Crawlers that name themselves are left out.)", "views"),
       "crawls": ("Tally · pages read by crawlers, daily", "How many pages of tallycatalog.com did search and AI crawlers read in a day?", "pages")}
_OWN_DAILY = {"visitors": "path='*visitors' AND ref NOT LIKE 'bot:%'", "google": "path='*visitors' AND ref LIKE '%google.%'",
              "views": "path NOT LIKE '*%' AND ref NOT LIKE 'bot:%'", "crawls": "path NOT LIKE '*%' AND ref LIKE 'bot:%'"}
_GSC = ("clicks", "impressions")  # read from Search Console once a day and written with `setup_demo.py gsc`; Google reports a day about two days late
OWN_URL = "https://tallycatalog.com/growth"
_SUBJECT = "COALESCE(NULLIF(company,''), CASE WHEN instr(title,' · ')>0 THEN substr(title,1,instr(title,' · ')-1) ELSE title END)"


def own(what):
    """One of Tally's own figures, counted from its own database. A daily figure is yesterday's: the last whole day (UTC)."""
    import db
    from datetime import datetime, timedelta, timezone
    if what in _GSC:
        r = db.one("SELECT day, clicks, impressions FROM gsc ORDER BY day DESC LIMIT 1")
        if not r:
            return None
        n = r[what]
        return {"value": n, "as_of": r["day"], "quote": f"{n:,} {what} on {r['day']}, reported by Google Search Console for tallycatalog.com", "evidence_url": OWN_URL}
    if what in _OWN_DAILY:
        day = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        n = db.one(f"SELECT COALESCE(SUM(n),0) n FROM visits WHERE day=? AND {_OWN_DAILY[what]}", (day,))["n"]
        return {"value": n, "as_of": day, "quote": f"{n:,} {OWN[what][2]} on {day} (UTC), counted by the site itself", "evidence_url": OWN_URL}
    n = db.one({"numbers": "SELECT COUNT(*) n FROM metrics WHERE COALESCE(skill,'') NOT LIKE 'free|yc|batches|%'",
                "values": "SELECT COUNT(*) n FROM observations WHERE seeded=0 AND value IS NOT NULL",
                "subjects": f"SELECT COUNT(DISTINCT {_SUBJECT}) n FROM metrics"}[what])["n"]
    return {"value": n, "quote": f"{n:,} {OWN[what][2]}, counted in Tally's own database", "evidence_url": OWN_URL}


def own_history(what):
    """Every whole day before yesterday for a daily figure; for the numbers and subjects, the count at the end of each day since the first."""
    import db
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if what in _GSC:  # every reported day but the newest, which is the live reading
        live = {r["d"] for r in db.q("SELECT substr(o.as_of,1,10) d FROM observations o JOIN metrics m ON m.id=o.metric_id WHERE m.skill=? AND o.origin!='source_history'", (f"free|tally|{what}",))}
        return [(r["day"], r[what], OWN_URL, "reported by Google Search Console") for r in db.q("SELECT day, clicks, impressions FROM gsc ORDER BY day")[:-1] if r["day"] not in live]
    if what in _OWN_DAILY:
        first = (db.one("SELECT MIN(day) d FROM visits WHERE path='*visitors'") or {}).get("d") or today  # distinct visitors are counted from this day on
        rows = db.q(f"SELECT day, SUM(n) n FROM visits WHERE day<? AND day>=? AND {_OWN_DAILY[what]} GROUP BY day ORDER BY day", (today, first))
        return [(r["day"], r["n"], OWN_URL, "counted by the site itself") for r in rows]
    if what == "values":
        # When a value was written has been kept since 2026-11-18, and values are numbered in the order they were written:
        # the count at the end of a day is every value numbered up to the last one written that day.
        days = db.q("SELECT substr(collected_at,1,10) d, MAX(id) last FROM observations WHERE collected_at IS NOT NULL GROUP BY d ORDER BY d")
        return [(r["d"], db.one("SELECT COUNT(*) n FROM observations WHERE seeded=0 AND value IS NOT NULL AND id<=?", (r["last"],))["n"], OWN_URL,
                 "values written up to the end of this day (write times are kept since 2026-11-18)") for r in days if r["d"] < today]
    sql = ("SELECT substr(created_at,1,10) d, COUNT(*) n FROM metrics WHERE created_at IS NOT NULL GROUP BY d ORDER BY d" if what == "numbers" else
           f"SELECT d, COUNT(*) n FROM (SELECT MIN(substr(created_at,1,10)) d FROM metrics WHERE created_at IS NOT NULL GROUP BY {_SUBJECT}) GROUP BY d ORDER BY d")
    out, total = [], 0
    for r in db.q(sql):
        total += r["n"]
        if r["d"] < today:
            out.append((r["d"], total, OWN_URL, "counted from when each number was added (numbers since removed are not counted)"))
    return out


def history(spec):
    """The number's past, from the source's own records: [(YYYY-MM-DD, value, source url, note)]. Empty when the source keeps none."""
    from datetime import date, timedelta
    p = spec.split("|")
    try:
        if p[1] == "npm":  # daily counts back to 2015, in 500-day requests
            days, start, today = [], date(2015, 1, 10), date.today()
            while start < today:
                end = min(start + timedelta(days=499), today - timedelta(days=1))
                d = _get(f"https://api.npmjs.org/downloads/range/{start}:{end}/{p[2]}", ttl=3600)
                days += [(x["day"], x["downloads"]) for x in d["downloads"]]
                start = end + timedelta(days=1)
            return [(d, n, f"https://www.npmjs.com/package/{p[2]}", "weekly downloads, npm registry") for d, n in _weekly(days)]
        if p[1] == "pypi":  # the public statistics keep 180 days; the years before come from the download log itself
            d = _get(f"https://pypistats.org/api/packages/{p[2]}/overall?mirrors=false", ttl=3600)["data"]
            recent = [(d, n, f"https://pypistats.org/packages/{p[2]}", "weekly downloads, PyPI statistics") for d, n in _weekly([(x["date"], x["downloads"]) for x in d])]
            return [o for o in pypi_log(p[2]) if not recent or o[0] < recent[0][0]] + recent
        if p[1] == "crates":  # 90 days of daily counts: the whole weeks before the live one
            weeks = _weekly(crate_days(p[2]))[:-1]
            return [(d, n, f"https://crates.io/crates/{p[2]}", "weekly downloads, crates.io") for d, n in weeks]
        if p[1] == "sec":
            return sec_points(spec)
        if p[1] in AGENCIES:
            return agency_points(spec)
        if p[1] == "wb":
            return wb_points(p[2], p[3])
        if p[1] == "tally":
            return own_history(p[2])
        if p[1] == "yc" and p[2] in ("tags", "industries"):
            # The directory lists every company with the batch it was in (acquired and closed ones too), so the count after
            # each batch can be rebuilt exactly. It uses today's tags: a tag added later counts from the company's batch.
            season = {"winter": "01-01", "spring": "04-01", "summer": "07-01", "fall": "10-01"}
            per = {}
            for c in _get(f"https://yc-oss.github.io/api/{p[2]}/{p[3]}.json", ttl=3600):
                s, _, y = (c.get("batch") or "").lower().partition(" ")
                if s in season and y.isdigit():
                    per[f"{y}-{season[s]}"] = per.get(f"{y}-{season[s]}", 0) + 1
            out, total = [], 0
            for d in sorted(per):
                total += per[d]
                if d <= date.today().isoformat():
                    out.append((d, total, "https://www.ycombinator.com/companies", "counted by batch, using today's tags"))
            return out
        if p[1] == "yc" and p[2] == "series":
            season = {"winter": "01-01", "spring": "04-01", "summer": "07-01", "fall": "10-01"}
            out = []
            for slug, b in _get("https://yc-oss.github.io/api/meta.json")["batches"].items():
                s, _, y = slug.partition("-")
                if s in season and y.isdigit() and b["count"] >= 5:
                    out.append((f"{y}-{season[s]}", b["count"], "https://www.ycombinator.com/companies", b["name"] + " batch"))
            return sorted(o for o in out if o[0] <= date.today().isoformat())
    except Exception as e:
        print("free history failed:", spec, str(e)[:100])
    return []


# Listed companies: ticker, the name people use, the SEC's number for the company (its CIK). Their figures come from the filings each makes with the US securities regulator.
STOCKS = [("NVDA", "Nvidia", 1045810), ("MSFT", "Microsoft", 789019), ("AAPL", "Apple", 320193), ("GOOGL", "Alphabet", 1652044),
          ("AMZN", "Amazon", 1018724), ("META", "Meta", 1326801), ("AVGO", "Broadcom", 1730168), ("TSLA", "Tesla", 1318605),
          ("BRK-B", "Berkshire Hathaway", 1067983), ("LLY", "Eli Lilly", 59478), ("JPM", "JPMorgan Chase", 19617), ("WMT", "Walmart", 104169),
          ("V", "Visa", 1403161), ("ORCL", "Oracle", 1341439), ("MA", "Mastercard", 1141391), ("XOM", "ExxonMobil", 2115436),
          ("NFLX", "Netflix", 1065280), ("COST", "Costco", 909832), ("JNJ", "Johnson & Johnson", 200406), ("HD", "Home Depot", 354950),
          ("PLTR", "Palantir", 1321655), ("AMD", "AMD", 2488), ("CRM", "Salesforce", 1108524), ("ADBE", "Adobe", 796343),
          ("INTC", "Intel", 50863), ("CSCO", "Cisco", 858877), ("IBM", "IBM", 51143), ("UBER", "Uber", 1543151),
          ("QCOM", "Qualcomm", 804328), ("MU", "Micron", 723125), ("NOW", "ServiceNow", 1373715), ("SNOW", "Snowflake", 1640147),
          ("DDOG", "Datadog", 1561550), ("NET", "Cloudflare", 1477333), ("CRWD", "CrowdStrike", 1535527), ("SHOP", "Shopify", 1594805),
          ("COIN", "Coinbase", 1679788), ("ABNB", "Airbnb", 1559720), ("DIS", "Disney", 1744489), ("KO", "Coca-Cola", 21344),
          ("CRWV", "CoreWeave", 1769628), ("PEGA", "Pegasystems", 1013857),  # these two: searched for on the site and not found
          ("GTLB", "GitLab", 1653482), ("MDB", "MongoDB", 1441816), ("ESTC", "Elastic", 1707753), ("TEAM", "Atlassian", 1650372),
          ("TWLO", "Twilio", 1447669), ("DOCN", "DigitalOcean", 1582961), ("PATH", "UiPath", 1734722), ("FIG", "Figma", 1579878),
          ("OKTA", "Okta", 1660134), ("ZS", "Zscaler", 1713683),
          ("HUBS", "HubSpot", 1404655), ("IOT", "Samsara", 1642896), ("DT", "Dynatrace", 1773383), ("FSLY", "Fastly", 1517413),
          ("FROG", "JFrog", 1800667), ("SOUN", "SoundHound AI", 1840856), ("ASAN", "Asana", 1477720), ("DBX", "Dropbox", 1467623),
          ("NTNX", "Nutanix", 1618732), ("RBRK", "Rubrik", 1943896)]
ALSO_KNOWN_AS = {"Alphabet": ["google", "goog"], "Meta": ["facebook", "fb"], "Berkshire Hathaway": ["brk", "brk.b", "brkb"], "Anthropic": ["ant"], "JPMorgan Chase": ["jpmorgan", "chase"], "Pegasystems": ["pega"]}
REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "RevenuesNetOfInterestExpense", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax")
TICKERS = "https://www.sec.gov/files/company_tickers.json"
_SUFFIX = {"inc", "inc.", "corp", "corp.", "corporation", "co", "co.", "company", "ltd", "ltd.", "limited", "plc", "llc", "lp", "l.p.", "n.v.", "nv", "s.a.", "sa", "ag", "se", "/de/", "/de", "de", "holdings", "holding", "public", "adr"}
_SMALL = {"of", "and", "the", "&"}
_WORDS = {"eli", "new", "air", "oil", "gas", "car", "one", "bio", "sun", "art", "box", "big", "dr", "st"}  # short words that are words, not abbreviations


def clean_name(title):
    """A company's everyday name from the SEC's register entry: "ATMOS ENERGY CORP" -> "Atmos Energy", "Meta Platforms, Inc." -> "Meta Platforms".
    A short all-capital word stays as written (DTE, CSX, IBM); a word that was already in mixed case is kept."""
    words = [re.split(r"[/\\]", w)[0] for w in title.replace(",", " ").split()]  # "/DE/", "Ltd/cn", "Inc/": the state or country of the filing
    words = [w for w in words if w]
    while len(words) > 1 and (words[-1].lower() in _SUFFIX or words[-1] == "&"):
        words.pop()
    shouting = " ".join(words).upper() == " ".join(words)
    out = []
    for i, w in enumerate(words):
        if not shouting or any(ch.isdigit() for ch in w) or (w.isalpha() and w.lower() not in _SMALL | _WORDS and (len(w) <= 3 or not re.search(r"[AEIOUY]", w))):
            out.append(w)  # mixed case as filed, or an abbreviation (DTE, IBM, HDFC)
        elif w.lower() in _SMALL and i:
            out.append(w.lower())
        elif "&" in w and len(w) <= 5:
            out.append(w)  # AT&T, H&R, S&P: an abbreviation joined by "&" keeps its capitals
        else:
            out.append("-".join(re.sub(r"^Mc(\w)", lambda m: "Mc" + m.group(1).upper(), x[:1].upper() + x[1:].lower()) for x in w.split("-")))
    name = " ".join(out).strip()
    return RENAMED.get(name, name)


# The register files some names surname first, or under a form nobody uses
RENAMED = {"Schwab Charles": "Charles Schwab", "Horton D R": "D.R. Horton", "Berkley W R": "W. R. Berkley", "Price T Rowe Group": "T. Rowe Price",
           "Hunt J B Transport Services": "J.B. Hunt", "J M Smucker": "J.M. Smucker", "Novo Nordisk A S": "Novo Nordisk", "ARM": "Arm", "DOW": "Dow", "Unitedhealth Group": "UnitedHealth Group", "Exxon Mobil": "ExxonMobil",
           "Pepsico": "PepsiCo", "McDonalds": "McDonald's", "Fedex": "FedEx", "Lowes Companies": "Lowe's", "Colgate Palmolive": "Colgate-Palmolive",
           "Booking": "Booking Holdings", "Ebay": "eBay", "Paypal": "PayPal", "Intuit": "Intuit", "Oreilly Automotive": "O'Reilly Automotive",
           "Kimberly Clark": "Kimberly-Clark", "Mondelez International": "Mondelez", "Estee Lauder Companies": "Estee Lauder", "At&t": "AT&T", "H&r Block": "H&R Block", "S&p Global": "S&P Global"}


def universe(top, skip=0):
    """[(ticker, name, cik)] for the largest listed companies, in the SEC's own order (by size), one entry per company. The
    hand-named list wins for the companies on it (its names are the ones the site already uses)."""
    named = {cik: (t, n, cik) for t, n, cik in STOCKS}
    out, seen = [], set()
    for x in _get(TICKERS, ttl=24 * 3600).values():
        cik = int(x["cik_str"])
        if cik in seen:
            continue
        seen.add(cik)
        out.append(named.get(cik) or (x["ticker"], clean_name(x["title"]), cik))
    return out[skip:skip + top]


def sector(cik):
    """(industry code, its name, the SEC office that reviews the company) from the company's own SEC register entry."""
    d = _get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", ttl=3600)
    return str(d.get("sic") or ""), d.get("sicDescription") or "", d.get("ownerOrg") or ""


# US figures, government sources only (BLS, BEA, the Federal Reserve, Census, Treasury, EIA, Labor, Freddie Mac): the FRED
# series id each was first read as (MACRO_AGENCY gives its source at the agency, which is what is read), title after
# "United States · ", question, unit. Series whose owners restrict reuse (S&P, ICE, University of Michigan) are left out.
FRED = (("CPIAUCSL", "consumer price index (CPI-U)", "What is the US consumer price index for all urban consumers (CPI-U, 1982-84=100), seasonally adjusted?", "index"),
        ("CPILFESL", "core consumer price index", "What is the US consumer price index less food and energy (1982-84=100), seasonally adjusted?", "index"),
        ("UNRATE", "unemployment rate", "What is the US unemployment rate, seasonally adjusted?", "percent"),
        ("FEDFUNDS", "federal funds rate", "What is the effective federal funds rate, monthly average?", "percent"),
        ("MORTGAGE30US", "30-year mortgage rate", "What is the average 30-year fixed mortgage rate in the US (Freddie Mac)?", "percent"),
        ("GS10", "10-year Treasury yield", "What is the market yield on 10-year US Treasury securities, monthly average?", "percent"),
        ("GS2", "2-year Treasury yield", "What is the market yield on 2-year US Treasury securities, monthly average?", "percent"),
        ("GDP", "gross domestic product", "What is US gross domestic product, seasonally adjusted annual rate, in billions of dollars?", "USD bn"),
        ("GDPC1", "real gross domestic product", "What is US real gross domestic product, in billions of chained 2017 dollars?", "USD bn"),
        ("PAYEMS", "nonfarm payroll employment", "How many people are on US nonfarm payrolls, in thousands, seasonally adjusted?", "thousand people"),
        ("CIVPART", "labor force participation rate", "What is the US labor force participation rate?", "percent"),
        ("JTSJOL", "job openings", "How many job openings are there in the US (JOLTS), in thousands?", "thousand openings"),
        ("ICSA", "initial jobless claims", "How many initial claims for unemployment insurance were filed in the US in the week?", "claims"),
        ("M2SL", "M2 money supply", "What is the US M2 money stock, in billions of dollars?", "USD bn"),
        ("PCEPI", "PCE price index", "What is the US personal consumption expenditures price index (2017=100)?", "index"),
        ("RSAFS", "retail sales", "What were US retail and food services sales in the month, in millions of dollars?", "USD mn"),
        ("HOUST", "housing starts", "How many new privately owned housing units were started in the US, annual rate in thousands?", "thousand units"),
        ("MSPUS", "median home sale price", "What is the median sales price of houses sold in the US?", "USD"),
        ("INDPRO", "industrial production index", "What is the US industrial production index (2017=100)?", "index"),
        ("PPIACO", "producer price index", "What is the US producer price index for all commodities (1982=100)?", "index"),
        ("MCOILWTICO", "WTI crude oil price", "What is the monthly average spot price of WTI crude oil?", "USD/barrel"),
        ("GASREGW", "regular gasoline price", "What is the US average retail price of regular gasoline, per gallon?", "USD/gallon"),
        ("GFDEBTN", "federal debt", "What is the total public debt of the US federal government, in millions of dollars?", "USD mn"),
        ("WALCL", "Federal Reserve total assets", "What are the Federal Reserve's total assets, in millions of dollars?", "USD mn"),
        ("TOTALSL", "consumer credit outstanding", "How much consumer credit is outstanding in the US, in millions of dollars?", "USD mn"),  # FRED and G.19 both give millions: "billions" was a mislabel
        ("PSAVERT", "personal saving rate", "What is the US personal saving rate?", "percent"))

# The 50 states and the District of Columbia: (name, USPS code). A state's name is its subject; Georgia is named apart from
# the country of that name, which the World Bank reports on, so the two never share a page.
STATES = (("Alabama", "AL"), ("Alaska", "AK"), ("Arizona", "AZ"), ("Arkansas", "AR"), ("California", "CA"), ("Colorado", "CO"),
          ("Connecticut", "CT"), ("Delaware", "DE"), ("District of Columbia", "DC"), ("Florida", "FL"), ("Georgia (US state)", "GA"),
          ("Hawaii", "HI"), ("Idaho", "ID"), ("Illinois", "IL"), ("Indiana", "IN"), ("Iowa", "IA"), ("Kansas", "KS"), ("Kentucky", "KY"),
          ("Louisiana", "LA"), ("Maine", "ME"), ("Maryland", "MD"), ("Massachusetts", "MA"), ("Michigan", "MI"), ("Minnesota", "MN"),
          ("Mississippi", "MS"), ("Missouri", "MO"), ("Montana", "MT"), ("Nebraska", "NE"), ("Nevada", "NV"), ("New Hampshire", "NH"),
          ("New Jersey", "NJ"), ("New Mexico", "NM"), ("New York", "NY"), ("North Carolina", "NC"), ("North Dakota", "ND"), ("Ohio", "OH"),
          ("Oklahoma", "OK"), ("Oregon", "OR"), ("Pennsylvania", "PA"), ("Rhode Island", "RI"), ("South Carolina", "SC"),
          ("South Dakota", "SD"), ("Tennessee", "TN"), ("Texas", "TX"), ("Utah", "UT"), ("Vermont", "VT"), ("Virginia", "VA"),
          ("Washington", "WA"), ("West Virginia", "WV"), ("Wisconsin", "WI"), ("Wyoming", "WY"))
STATE_NAME = dict((code, name) for name, code in STATES)

# Each state's series, government sources only (BLS, BEA, Census, FHFA): the FRED series id it was first read as ({} is the
# state's code; STATE_AGENCY gives its source at the agency, which is what is read), title after "<State> · ", question ({} is
# the state's name), unit, and whether states are ranked by it. Each id was read for all 51 on 2026-11-29. A house price index is set to 100 in 1980 in every state, so its level says how far
# prices have come, not how high they are: it is kept, not ranked.
STATE_SERIES = (("{}UR", "unemployment rate", "What is the unemployment rate in {}, seasonally adjusted (BLS)?", "percent", True),
                ("{}NA", "nonfarm payroll employment", "How many people are on nonfarm payrolls in {}, in thousands, seasonally adjusted (BLS)?", "thousand people", True),
                ("{}POP", "population", "What is the resident population of {}, in thousands (Census Bureau)?", "thousand people", True),
                ("{}RGSP", "real GDP", "What is the real gross domestic product of {}, in millions of chained 2017 dollars (BEA)?", "USD mn (chained 2017)", True),
                ("{}PCPI", "per capita personal income", "What is per capita personal income in {}, in dollars (BEA)?", "USD", True),
                ("MEHOINUS{}A672N", "median household income", "What is real median household income in {}, in 2025 dollars (Census Bureau)?", "USD (2025 C-CPI-U dollars)", True),
                ("{}STHPI", "house price index", "What is the all-transactions house price index for {} (FHFA, 1980 Q1=100)?", "index (1980 Q1=100)", False))
STATE_OF = {pat.format(code): code for _, code in STATES for pat, *_ in STATE_SERIES}  # FRED series id -> the state it is about (numbers not yet re-sourced)


def state_of(skill):
    """The state a number is about, from its skill: 'free|fred|CAUR' or 'free|bls|LASST060000000000003' -> 'CA'. None for
    anything else, the national series too."""
    p = (skill or "").split("|")
    if len(p) > 2 and p[0] == "free" and p[1] == "fred":
        return STATE_OF.get(p[2])
    return STATE_OF_SKILL.get(skill) if skill else None


# World Bank indicators for every country: indicator, title after "<Country> · ", question ({} is the country), unit
WORLD_BANK = (("NY.GDP.MKTP.CD", "GDP", "What was {}'s GDP in current US dollars, in the latest year the World Bank reports?", "USD"),
              ("NY.GDP.PCAP.CD", "GDP per capita", "What was {}'s GDP per person in current US dollars, in the latest year the World Bank reports?", "USD"),
              ("NY.GDP.MKTP.KD.ZG", "GDP growth", "How much did {}'s real GDP grow, in the latest year the World Bank reports?", "percent"),
              ("SP.POP.TOTL", "population", "What was {}'s population, in the latest year the World Bank reports?", "people"),
              ("FP.CPI.TOTL.ZG", "inflation rate", "What was {}'s consumer price inflation, in the latest year the World Bank reports?", "percent"),
              ("SL.UEM.TOTL.ZS", "unemployment rate", "What was {}'s unemployment rate (ILO estimate), in the latest year the World Bank reports?", "percent"),
              ("SP.DYN.LE00.IN", "life expectancy", "What was life expectancy at birth in {}, in the latest year the World Bank reports?", "years"),
              ("SP.DYN.TFRT.IN", "fertility rate", "What was {}'s fertility rate (births per woman), in the latest year the World Bank reports?", "births per woman"),
              ("NE.EXP.GNFS.CD", "exports", "What were {}'s exports of goods and services in current US dollars, in the latest year the World Bank reports?", "USD"),
              ("BX.KLT.DVLP.CD.WD", "foreign direct investment inflows", "What were net foreign direct investment inflows to {}, in current US dollars, in the latest year the World Bank reports?", "USD"),
              ("IT.NET.USER.ZS", "internet users", "What share of {}'s population used the internet, in the latest year the World Bank reports?", "percent"),
              ("SP.URB.TOTL.IN.ZS", "urban population share", "What share of {}'s population lived in cities, in the latest year the World Bank reports?", "percent"))


COUNTRY_NAMES = {"Bahamas, The": "Bahamas", "Brunei Darussalam": "Brunei", "Congo, Dem. Rep.": "DR Congo", "Congo, Rep.": "Republic of the Congo",
                 "Egypt, Arab Rep.": "Egypt", "Micronesia, Fed. Sts.": "Micronesia", "Gambia, The": "Gambia", "Hong Kong SAR, China": "Hong Kong",
                 "Iran, Islamic Rep.": "Iran", "Kyrgyz Republic": "Kyrgyzstan", "Korea, Rep.": "South Korea", "Lao PDR": "Laos", "Macao SAR, China": "Macao",
                 "Korea, Dem. People's Rep.": "North Korea", "Russian Federation": "Russia", "Somalia, Fed. Rep.": "Somalia", "Slovak Republic": "Slovakia",
                 "Syrian Arab Republic": "Syria", "Turkiye": "Turkey", "Venezuela, RB": "Venezuela", "Viet Nam": "Vietnam", "Yemen, Rep.": "Yemen",
                 "Cote d'Ivoire": "Ivory Coast", "St. Martin (French part)": "Saint Martin", "St. Kitts and Nevis": "Saint Kitts and Nevis",
                 "St. Lucia": "Saint Lucia", "St. Vincent and the Grenadines": "Saint Vincent and the Grenadines"}


def countries():
    """[(ISO3 code, everyday name)] of the World Bank's countries and economies, without its regional and income aggregates."""
    d = _get("https://api.worldbank.org/v2/country?format=json&per_page=400", ttl=24 * 3600)[1]
    return [(x["id"], COUNTRY_NAMES.get(x["name"], x["name"])) for x in d if x["region"]["value"] != "Aggregates"]


# Industries people rank companies within, by the SEC's industry codes: (plural name for a title, slug, codes)
SECTORS = (("banks", "banks", ("6021", "6022", "6029", "6035", "6036")), ("semiconductor companies", "semiconductors", ("3674",)),
           ("pharmaceutical companies", "pharma", ("2834", "2836")), ("software companies", "software", ("7372", "7371", "7370", "7374")),
           ("oil and gas companies", "oil-and-gas", ("1311", "2911", "1381", "1389")), ("insurance companies", "insurance", ("6311", "6331", "6411", "6321", "6399")),
           ("REITs", "reits", ("6798",)), ("retailers", "retail", ("5311", "5331", "5399", "5411", "5961", "5900", "5912", "5700", "5651", "5211", "5200", "5531", "5990")),
           ("utilities", "utilities", ("4911", "4931", "4991", "4924", "4932")), ("aerospace and defense companies", "aerospace-defense", ("3721", "3724", "3728", "3760", "3812")),
           ("automakers", "automakers", ("3711", "3714")), ("telecom companies", "telecom", ("4812", "4813", "4899")),
           ("medical device companies", "medical-devices", ("3841", "3845", "3842")), ("asset managers and brokers", "asset-managers", ("6282", "6211", "6199")),
           ("biotech companies", "biotech", ("2836", "8731")), ("restaurants", "restaurants", ("5812", "5810")), ("railroads", "railroads", ("4011",)),
           ("beverage companies", "beverages", ("2080", "2082", "2086")), ("airlines", "airlines", ("4512", "4513", "4522")),
           ("media and entertainment companies", "media", ("4841", "4833", "7812", "7841", "7990", "2711")),
           ("household and personal products companies", "household-products", ("2840", "2844", "2670")),
           ("transport and logistics companies", "logistics", ("4210", "4213", "4731", "4400")),
           ("food companies", "food", ("2000", "2011", "2020", "2030", "2040", "2050", "2060", "2070", "2090")))


# what is tracked for each: name after the dot (one definition per figure: a label with a different scope, such as cash with
# restricted cash or profit with minority interests, is not a fallback, since it would splice two figures into one history), question, candidate concepts, kind, unit, shown unit
STOCK_NUMBERS = [("quarterly revenue", "What was {}'s revenue in its most recently reported quarter?", REVENUE, "q", "USD", "USD"),
                 ("annual revenue", "What was {}'s revenue in its most recent full fiscal year?", REVENUE, "a", "USD", "USD"),
                 ("quarterly net income", "What was {}'s net income in its most recently reported quarter?", ("NetIncomeLoss",), "q", "USD", "USD"),
                 ("quarterly operating income (loss)", "What was {}'s operating income or loss in its most recently reported quarter?", ("OperatingIncomeLoss",), "q", "USD", "USD"),
                 ("shares outstanding", "How many shares of {} are outstanding?", ("dei:EntityCommonStockSharesOutstanding",), "i", "shares", "shares"),
                 ("annual net income", "What was {}'s net income in its most recent full fiscal year?", ("NetIncomeLoss",), "a", "USD", "USD"),
                 ("annual operating income (loss)", "What was {}'s operating income or loss in its most recent full fiscal year?", ("OperatingIncomeLoss",), "a", "USD", "USD"),
                 ("annual gross profit", "What was {}'s gross profit in its most recent full fiscal year?", ("GrossProfit",), "a", "USD", "USD"),
                 ("annual research and development expense", "How much did {} spend on research and development in its most recent full fiscal year?",
                  ("ResearchAndDevelopmentExpense",), "a", "USD", "USD"),
                 ("annual operating cash flow", "How much cash did {}'s operations provide in its most recent full fiscal year?", ("NetCashProvidedByUsedInOperatingActivities",), "a", "USD", "USD"),
                 ("annual capital expenditure", "How much did {} pay for property, plant and equipment in its most recent full fiscal year?", ("PaymentsToAcquirePropertyPlantAndEquipment",), "a", "USD", "USD"),
                 ("annual diluted earnings per share", "What were {}'s diluted earnings per share in its most recent full fiscal year?", ("EarningsPerShareDiluted",), "a", "USD/shares", "USD/share"),
                 ("cash and cash equivalents", "How much cash and cash equivalents did {} hold at the end of its most recent reported period?",
                  ("CashAndCashEquivalentsAtCarryingValue",), "i", "USD", "USD"),
                 ("total assets", "What were {}'s total assets at the end of its most recent reported period?", ("Assets",), "i", "USD", "USD"),
                 ("stockholders' equity", "What was {}'s stockholders' equity at the end of its most recent reported period?", ("StockholdersEquity",), "i", "USD", "USD")]

# Companies whose public job board answers without a key: the name the record uses, the board's provider, the board's name there.
JOBS = [("Anduril", "greenhouse", "andurilindustries"), ("Brex", "greenhouse", "brex"), ("Cognition", "ashby", "cognition"), ("Cohere", "ashby", "cohere"),
        ("Databricks", "greenhouse", "databricks"), ("Decagon", "ashby", "decagon"), ("ElevenLabs", "ashby", "elevenlabs"), ("Figma", "greenhouse", "figma"),
        ("Gamma", "ashby", "gamma"), ("Glean", "greenhouse", "gleanwork"), ("Linear", "ashby", "linear"), ("LlamaIndex", "ashby", "llamaindex"),
        ("Mercor", "ashby", "mercor"), ("N8N", "ashby", "n8n"), ("Notion", "ashby", "notion"), ("Perplexity", "ashby", "perplexity"),
        ("Physical Intelligence", "ashby", "physicalintelligence"), ("Replit", "ashby", "replit"), ("Scale AI", "greenhouse", "scaleai"),
        ("Stripe", "greenhouse", "stripe"), ("Tailscale", "greenhouse", "tailscale"), ("Vercel", "greenhouse", "vercel"), ("Zapier", "ashby", "zapier"),
        ("Cloudflare", "greenhouse", "cloudflare"), ("Datadog", "greenhouse", "datadog"), ("Coinbase", "greenhouse", "coinbase"), ("Airbnb", "greenhouse", "airbnb"),
        ("Palantir", "lever", "palantir"), ("Snowflake", "ashby", "snowflake"),
        ("Supabase", "ashby", "supabase"), ("PostHog", "ashby", "posthog"), ("ClickHouse", "ashby", "clickhouse"), ("Grafana Labs", "greenhouse", "grafanalabs"),
        ("Redis", "ashby", "redis"), ("Firecrawl", "ashby", "firecrawl"), ("Exa", "ashby", "exa"), ("Ollama", "ashby", "ollama"),
        # added 2026-11-24: boards whose own name matches the company (probed, ambiguous names left out)
        ("Miro", "ashby", "miro"), ("OpenAI", "ashby", "openai"), ("Profound", "ashby", "profound"), ("Midjourney", "ashby", "midjourney"),
        ("Suno", "ashby", "suno"), ("Together AI", "greenhouse", "togetherai"), ("Fireworks AI", "ashby", "fireworks"), ("Baseten", "ashby", "baseten"),
        ("Figure AI", "greenhouse", "figureai"), ("Synthesia", "ashby", "synthesia"), ("CodeRabbit", "ashby", "coderabbit"), ("HeyGen", "greenhouse", "heygen"),
        ("Snyk", "ashby", "snyk"), ("Abridge", "ashby", "abridge"), ("Wayve", "ashby", "wayve"), ("Crusoe", "ashby", "crusoe"),
        ("Reflection AI", "ashby", "reflectionai"), ("Etched", "ashby", "etched"), ("Saronic", "ashby", "saronic"), ("Legora", "ashby", "legora"),
        ("TypeSafe AI", "ashby", "typesafe-ai"), ("Fractile", "ashby", "fractile"), ("Tenstorrent", "greenhouse", "tenstorrent"), ("Lumilens", "ashby", "lumilens"),
        ("Higgsfield", "ashby", "higgsfieldai"), ("Apptronik", "greenhouse", "apptronik"), ("Skydio", "ashby", "skydio"), ("Bedrock Robotics", "ashby", "bedrock-robotics"),
        ("EliseAI", "ashby", "eliseai"), ("Chai Discovery", "ashby", "chaidiscovery"), ("Wispr Flow", "ashby", "wispr-flow"), ("TensorWave", "ashby", "tensorwave"),
        ("Sarvam AI", "ashby", "sarvam"), ("Blitzy", "ashby", "blitzy"), ("Assort Health", "ashby", "assorthealth"), ("Fluidstack", "ashby", "fluidstack"),
        ("Helsing", "greenhouse", "helsing"), ("OpenEvidence", "ashby", "openevidence"), ("Thinking Machines Lab", "ashby", "thinkingmachines"), ("Cribl", "greenhouse", "cribl"),
        ("Mind Robotics", "ashby", "mindrobotics"), ("Black Forest Labs", "ashby", "black-forest-labs"), ("Genspark", "ashby", "genspark"), ("CuspAI", "ashby", "cuspai"),
        ("Armadin", "ashby", "armadin"), ("webAI", "ashby", "webai"), ("PhysicsX", "greenhouse", "physicsx"), ("Rhoda AI", "ashby", "rhoda-ai"),
        ("Periodic Labs", "ashby", "periodic-labs"), ("Deepgram", "ashby", "deepgram"), ("Goodfire", "greenhouse", "goodfire"), ("Code Metal", "ashby", "code-metal"),
        ("Dash0", "ashby", "dash0"), ("Poolside", "ashby", "poolside"), ("Snorkel AI", "greenhouse", "snorkelai"), ("Braintrust", "ashby", "braintrust"),
        ("Luma AI", "ashby", "lumaai"), ("Vanta", "ashby", "vanta"), ("Chainguard", "greenhouse", "chainguard"), ("Dataiku", "greenhouse", "dataiku"),
        ("Cockroach Labs", "greenhouse", "cockroachlabs"), ("Webflow", "ashby", "webflow"), ("Docker", "ashby", "docker"), ("The Bot Company", "ashby", "thebotcompany"),
        ("Resolve AI", "ashby", "resolveai"), ("Ambience Healthcare", "ashby", "ambiencehealthcare"), ("Pinecone", "ashby", "pinecone"), ("Tennr", "ashby", "tennr"),
        ("Mirendil", "ashby", "mirendil"), ("Runpod", "ashby", "runpod"), ("Prime Intellect", "ashby", "primeintellect"), ("Gravis Robotics", "lever", "gravisrobotics"),
        ("Otter.ai", "greenhouse", "otterai"), ("Inferact", "ashby", "inferact"), ("GMI Cloud", "ashby", "gmi-cloud"), ("Salience Labs", "ashby", "salience-labs"),
        ("Labelbox", "greenhouse", "labelbox"), ("Scaled Cognition", "ashby", "scaled-cognition"), ("MatX", "ashby", "matx"), ("DensityAI", "greenhouse", "densityai"),
        # common-word names, each confirmed by the website its board names
        ("Fundamental", "ashby", "fundamental"), ("Vinci", "ashby", "vinci"), ("Simile", "ashby", "simile"), ("Wonderful", "ashby", "wonderful"),
        ("Factory", "ashby", "factory"), ("Humanoid", "ashby", "humanoid"), ("Shield AI", "ashby", "shield"), ("AMI Labs", "ashby", "ami"),
        ("Norm AI", "ashby", "norm"), ("Serval", "ashby", "serval"), ("Blacksmith", "ashby", "blacksmith"), ("Parallel", "ashby", "parallel"),
        ("Lambda", "ashby", "lambda"), ("Render", "ashby", "render"), ("Railway", "ashby", "railway"), ("Writer", "ashby", "writer"),
        ("Socket", "ashby", "socket"), ("Sentry", "ashby", "sentry"), ("Temporal", "ashby", "temporal"), ("Modal", "ashby", "modal"),
        ("Clay", "ashby", "claylabs"), ("Sierra", "ashby", "sierra"), ("Harvey", "ashby", "harvey"), ("Ramp", "ashby", "ramp"),
        ("Pika", "ashby", "pika"), ("Handshake", "ashby", "handshake"), ("Avoca", "ashby", "avoca"), ("Rogo", "ashby", "rogo"),
        ("Halter", "ashby", "halter"), ("Hume AI", "ashby", "hume-ai"), ("Granola", "ashby", "granola"), ("Venice", "greenhouse", "veniceai"),
        ("River AI", "greenhouse", "riverai"), ("Upscale AI", "lever", "upscale-ai")]


def jobs_number(name, provider, slug):
    """The arguments core.create_free takes for a company's open roles."""
    return (f"{name} · open roles, all teams", f"How many open roles does {name} have across all teams?", "roles", f"free|jobs|{provider}|{slug}", name, "all_roles")


# name, GitHub repository, npm package, PyPI package
OSS = [
    ("LangChain", "langchain-ai/langchain", "langchain", "langchain"), ("LlamaIndex", "run-llama/llama_index", "llamaindex", "llama-index"),
    ("Ollama", "ollama/ollama", "ollama", "ollama"), ("n8n", "n8n-io/n8n", "n8n", None), ("Dify", "langgenius/dify", None, None),
    ("Open WebUI", "open-webui/open-webui", None, "open-webui"), ("AutoGPT", "Significant-Gravitas/AutoGPT", None, None),
    ("CrewAI", "crewAIInc/crewAI", None, "crewai"), ("LangGraph", "langchain-ai/langgraph", "@langchain/langgraph", "langgraph"),
    ("Vercel AI SDK", "vercel/ai", "ai", None), ("Supabase", "supabase/supabase", "@supabase/supabase-js", "supabase"),
    ("Next.js", "vercel/next.js", "next", None), ("Transformers", "huggingface/transformers", None, "transformers"),
    ("vLLM", "vllm-project/vllm", None, "vllm"), ("llama.cpp", "ggml-org/llama.cpp", None, None), ("Qdrant", "qdrant/qdrant", None, "qdrant-client"),
    ("Chroma", "chroma-core/chroma", "chromadb", "chromadb"), ("Weaviate", "weaviate/weaviate", "weaviate-client", "weaviate-client"),
    ("Milvus", "milvus-io/milvus", None, "pymilvus"), ("LiteLLM", "BerriAI/litellm", None, "litellm"),
    ("Langfuse", "langfuse/langfuse", "langfuse", "langfuse"), ("Browser Use", "browser-use/browser-use", None, "browser-use"),
    ("Firecrawl", "firecrawl/firecrawl", "@mendable/firecrawl-js", "firecrawl-py"), ("Playwright", "microsoft/playwright", "playwright", "playwright"),
    ("Zed", "zed-industries/zed", None, None), ("PostHog", "PostHog/posthog", "posthog-js", "posthog"), ("Cal.com", "calcom/cal.com", None, None),
    ("Excalidraw", "excalidraw/excalidraw", "@excalidraw/excalidraw", None), ("Mastra", "mastra-ai/mastra", "@mastra/core", None),
    ("Pydantic AI", "pydantic/pydantic-ai", None, "pydantic-ai"), ("DSPy", "stanfordnlp/dspy", None, "dspy"), ("Haystack", "deepset-ai/haystack", None, "haystack-ai"),
    ("Continue", "continuedev/continue", None, None), ("Cline", "cline/cline", None, None), ("Aider", "Aider-AI/aider", None, "aider-chat"),
    ("OpenHands", "All-Hands-AI/OpenHands", None, None), ("Mem0", "mem0ai/mem0", "mem0ai", "mem0ai"), ("Unsloth", "unslothai/unsloth", None, "unsloth"),
    ("ComfyUI", "comfyanonymous/ComfyUI", None, None), ("Stagehand", "browserbase/stagehand", "@browserbasehq/stagehand", None),
    ("Tavily", "tavily-ai/tavily-python", "@tavily/core", "tavily-python"), ("Exa", "exa-labs/exa-py", "exa-js", "exa-py"),
    ("Anthropic SDK", "anthropics/anthropic-sdk-python", "@anthropic-ai/sdk", "anthropic"), ("OpenAI SDK", "openai/openai-python", "openai", "openai"),
    ("Model Context Protocol", "modelcontextprotocol/servers", "@modelcontextprotocol/sdk", "mcp"),
    # added 2026-11-20: widely used projects whose stars and downloads have a long public past
    ("PyTorch", "pytorch/pytorch", None, "torch"), ("TensorFlow", "tensorflow/tensorflow", None, "tensorflow"), ("React", "facebook/react", "react", None),
    ("Vue", "vuejs/core", "vue", None), ("Svelte", "sveltejs/svelte", "svelte", None), ("Astro", "withastro/astro", "astro", None),
    ("Vite", "vitejs/vite", "vite", None), ("Tailwind CSS", "tailwindlabs/tailwindcss", "tailwindcss", None), ("shadcn/ui", "shadcn-ui/ui", None, None),
    ("Bun", "oven-sh/bun", None, None), ("Deno", "denoland/deno", None, None), ("Rust", "rust-lang/rust", None, None),
    ("uv", "astral-sh/uv", None, "uv"), ("Ruff", "astral-sh/ruff", None, "ruff"), ("FastAPI", "fastapi/fastapi", None, "fastapi"),
    ("Django", "django/django", None, "django"), ("Flask", "pallets/flask", None, "flask"), ("Pydantic", "pydantic/pydantic", None, "pydantic"),
    ("Streamlit", "streamlit/streamlit", None, "streamlit"), ("Gradio", "gradio-app/gradio", None, "gradio"), ("AutoGen", "microsoft/autogen", None, "autogen-agentchat"),
    ("Semantic Kernel", "microsoft/semantic-kernel", None, "semantic-kernel"), ("Stable Diffusion WebUI", "AUTOMATIC1111/stable-diffusion-webui", None, None), ("Whisper", "openai/whisper", None, "openai-whisper"),
    ("pgvector", "pgvector/pgvector", None, "pgvector"), ("DuckDB", "duckdb/duckdb", None, "duckdb"), ("Polars", "pola-rs/polars", None, "polars"),
    ("pandas", "pandas-dev/pandas", None, "pandas"), ("NumPy", "numpy/numpy", None, "numpy"), ("scikit-learn", "scikit-learn/scikit-learn", None, "scikit-learn"),
    ("Ray", "ray-project/ray", None, "ray"), ("MLflow", "mlflow/mlflow", None, "mlflow"), ("Airflow", "apache/airflow", None, "apache-airflow"),
    ("dbt", "dbt-labs/dbt-core", None, "dbt-core"), ("Prisma", "prisma/prisma", "prisma", None), ("Drizzle", "drizzle-team/drizzle-orm", "drizzle-orm", None),
    ("tRPC", "trpc/trpc", "@trpc/server", None), ("Zod", "colinhacks/zod", "zod", None), ("Express", "expressjs/express", "express", None),
    ("NestJS", "nestjs/nest", "@nestjs/core", None), ("Electron", "electron/electron", "electron", None), ("Tauri", "tauri-apps/tauri", None, None),
    ("Kubernetes", "kubernetes/kubernetes", None, None), ("Terraform", "hashicorp/terraform", None, None), ("Grafana Labs", "grafana/grafana", None, None),
    ("Prometheus", "prometheus/prometheus", None, None), ("Redis", "redis/redis", "redis", "redis"), ("ClickHouse", "ClickHouse/ClickHouse", None, None),
    ("Meilisearch", "meilisearch/meilisearch", "meilisearch", "meilisearch"), ("Appwrite", "appwrite/appwrite", "appwrite", None), ("PocketBase", "pocketbase/pocketbase", None, None),
    ("Neovim", "neovim/neovim", None, None), ("VS Code", "microsoft/vscode", None, None), ("Godot", "godotengine/godot", None, None),
    ("Home Assistant", "home-assistant/core", None, None), ("Hono", "honojs/hono", "hono", None), ("Gemini CLI", "google-gemini/gemini-cli", None, None),
    ("LocalAI", "mudler/LocalAI", None, None), ("Jan", "janhq/jan", None, None), ("LibreChat", "danny-avila/LibreChat", None, None),
    ("Flowise", "FlowiseAI/Flowise", "flowise", None), ("Langflow", "langflow-ai/langflow", None, "langflow"),
]


def hf_top(n=1000):
    """The n most downloaded Hugging Face models (downloads over the last 30 days): [model id], most downloaded first."""
    return [m["id"] for m in _get(f"https://huggingface.co/api/models?sort=downloads&direction=-1&limit={min(n, 1000)}", ttl=3600)][:n]


def crates_top(n=500):
    """The n crates downloaded most of all time on crates.io: [crate name], most downloaded first."""
    out = []
    for page in range(1, (n + 99) // 100 + 1):
        out += [c["id"] for c in _get(f"https://crates.io/api/v1/crates?sort=downloads&per_page=100&page={page}", ttl=3600)["crates"]]
    return out[:n]


# Docker Hub namespaces of companies and projects already in the catalog, with the name the catalog knows them by.
DOCKER_COMPANIES = {"grafana": "Grafana Labs", "prom": "Prometheus", "hashicorp": "HashiCorp", "datadog": "Datadog", "gitlab": "GitLab",
                    "cloudflare": "Cloudflare", "mongodb": "MongoDB", "elastic": "Elastic", "dynatrace": "Dynatrace", "clickhouse": "ClickHouse",
                    "confluentinc": "Confluent", "temporalio": "Temporal", "airbyte": "Airbyte", "nvidia": "Nvidia", "amazon": "Amazon",
                    "redis": "Redis", "supabase": "Supabase", "posthog": "PostHog", "n8nio": "n8n", "ollama": "Ollama", "langgenius": "Dify",
                    "langfuse": "Langfuse", "qdrant": "Qdrant", "chromadb": "Chroma", "semitechnologies": "Weaviate", "milvusdb": "Milvus",
                    "getmeili": "Meilisearch", "appwrite": "Appwrite", "vllm": "vLLM", "flowiseai": "Flowise", "langflowai": "Langflow",
                    "localai": "LocalAI", "calcom": "Cal.com", "browserless": "Browserless", "mintplexlabs": "AnythingLLM",
                    "pytorch": "PyTorch", "tensorflow": "TensorFlow", "rayproject": "Ray", "bitnami": "Bitnami", "jenkins": "Jenkins",
                    "portainer": "Portainer", "kong": "Kong", "jupyter": "Jupyter", "apache": "Apache", "rancher": "Rancher",
                    "localstack": "LocalStack", "selenium": "Selenium"}
DOCKER_MIN_PULLS = 1_000_000  # a company's image pulled fewer times than this is an internal or test image, not one people use


def docker_images(n=300, per_company=6):
    """[(namespace/repo, subject)]: the most pulled images of each company in DOCKER_COMPANIES, then the Docker official images
    (namespace "library"; the subject is the image itself) by pulls, up to n in all."""
    out = []
    for ns, name in DOCKER_COMPANIES.items():
        try:
            rs = _get(f"https://hub.docker.com/v2/repositories/{ns}/?page_size={per_company}&ordering=pull_count", ttl=3600).get("results", [])
        except Exception as e:
            print("docker namespace not read:", ns, str(e)[:80])
            continue
        out += [(f"{ns}/{r['name']}", name) for r in rs if (r.get("pull_count") or 0) >= DOCKER_MIN_PULLS]
    known = {k.lower(): k for k in list(DOCKER_COMPANIES.values()) + [o[0] for o in OSS]}  # "redis" is the catalog's Redis
    url = "https://hub.docker.com/v2/repositories/library/?page_size=50&ordering=pull_count"
    while url and len(out) < n:
        try:
            d = _get(url, ttl=3600)
        except Exception as e:  # Docker Hub lets an anonymous client page only through the first 150 or so: the most pulled ones
            print("docker official images: stopped paging,", str(e)[:80])
            break
        out += [(f"library/{r['name']}", known.get(r["name"].lower(), r["name"])) for r in d.get("results", [])]
        url = d.get("next")
    return out[:n]


# ---------- US figures from the agencies that make them ----------
# FRED's terms forbid commercial use without consent and keeping its content "in any database" (doc/revenue-research.md §1).
# The series it republishes are public domain at the agencies that produce them, so they are read from there. FRED is read
# only to compare the two (setup_demo.py resource_macro). A key, where an agency asks for one, is read from the environment.
#   free|bls|<series id>                                    Bureau of Labor Statistics public API (BLS_API_KEY raises its limits)
#   free|bea|NIPA|<table>|<A|Q|M>|<series code>             Bureau of Economic Analysis, national accounts (BEA_API_KEY)
#   free|bea|Regional|<table>|<line>|<ST>                   BEA, state accounts (BEA_API_KEY)
#   free|census|pop|<ST>                                    Census population estimates (July 1), in thousands
#   free|census|h08|<ST>                                    Census CPS table H-8: real median household income
#   free|census|eits|<program>|<category>|<data type>|<yes|no>  Census economic indicators (CENSUS_API_KEY)
#   free|fhfa|state|<ST>                                    FHFA all-transactions house price index
#   free|frb|<package>|<series>[|scale]                     Federal Reserve Board Data Download Program (FRB_PACKAGES)
#   free|treasury|yield|<column>                            Treasury daily par yield curve, as a monthly average
#   free|treasury|debt                                      Treasury Debt to the Penny on the last day of each quarter, in millions
#   free|eia|<route>|<series>|<monthly|weekly>              Energy Information Administration API v2 (EIA_API_KEY)
#   free|dol|claims                                         Department of Labor initial jobless claims, seasonally adjusted
#   free|freddie|pmms30                                     Freddie Mac 30-year mortgage rate: its licence covers showing it on a
#                                                           website only, so its points stay out of the open data (sources.PAGES)
AGENCIES = ("bls", "bea", "census", "fhfa", "frb", "treasury", "eia", "dol", "freddie")
MACRO = ("fred",) + AGENCIES  # the sources of national and state series: a subject measured by them is a country or a state
AGENCY_NAME = {"fred": "FRED", "bls": "BLS", "bea": "BEA", "census": "Census", "fhfa": "FHFA", "frb": "Federal Reserve", "treasury": "Treasury",
               "eia": "EIA", "dol": "Labor Dept", "freddie": "Freddie Mac"}
STATE_FIPS = {"AL": "01", "AK": "02", "AZ": "04", "AR": "05", "CA": "06", "CO": "08", "CT": "09", "DE": "10", "DC": "11", "FL": "12", "GA": "13",
              "HI": "15", "ID": "16", "IL": "17", "IN": "18", "IA": "19", "KS": "20", "KY": "21", "LA": "22", "ME": "23", "MD": "24", "MA": "25",
              "MI": "26", "MN": "27", "MS": "28", "MO": "29", "MT": "30", "NE": "31", "NV": "32", "NH": "33", "NJ": "34", "NM": "35", "NY": "36",
              "NC": "37", "ND": "38", "OH": "39", "OK": "40", "OR": "41", "PA": "42", "RI": "44", "SC": "45", "SD": "46", "TN": "47", "TX": "48",
              "UT": "49", "VT": "50", "VA": "51", "WA": "53", "WV": "54", "WI": "55", "WY": "56"}
_BY_FIPS = {v: k for k, v in STATE_FIPS.items()}
UA = {"User-Agent": "tally-catalog https://tallycatalog.com"}


class NeedsKey(RuntimeError):
    """The agency asks for a key and none is set: the number is skipped, never guessed."""


class DailyLimit(RuntimeError):
    """The agency's daily allowance of requests is used up."""


_SECRET = re.compile(r"((?:UserID|api_key|key|registrationkey)=)[^&\s]+", re.I)


def redact(text):
    """A message or address with any key in it blanked, so that no key reaches a log."""
    return _SECRET.sub(r"\1…", str(text))


def _key(name, who):
    k = os.environ.get(name, "").strip()
    if not k:
        raise NeedsKey(f"{who} needs {name} in the environment: skipped")
    return k


_memo_store = {}


def _memo(key, ttl, fn):
    """fn() kept for ttl seconds under key: the parsed form of a large file, small enough to keep."""
    now = time.time()
    for k in [k for k, (at, _) in _memo_store.items() if now - at > 6 * 3600]:
        _memo_store.pop(k, None)
    hit = _memo_store.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    v = fn()
    _memo_store[key] = (time.time(), v)
    return v


def _fetch(url, ttl=3600, form=None, body=None, binary=False):
    """The body of an agency's page (text, or bytes): asked again after a wait when the server is busy or answers empty.
    A small body is kept for ttl in the shared cache; an error names the address with its key blanked."""
    ck = url + (json.dumps(body, sort_keys=True) if body is not None else "") + (json.dumps(form, sort_keys=True) if form is not None else "")
    hit = _cache.get(ck)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    r = None
    for attempt in range(4):
        if form is not None or body is not None:
            r = httpx.post(url, data=form, json=body, timeout=120, headers=UA, follow_redirects=True)
        else:
            r = httpx.get(url, timeout=120, headers=UA, follow_redirects=True)
        if r.status_code == 200 and r.content:
            break
        if r.status_code not in (200, 403, 429, 500, 502, 503, 504):
            break
        time.sleep(min(float(r.headers.get("retry-after") or 0) or 5 * (attempt + 1), 30))
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"{redact(url)} -> {r.status_code}{' (empty)' if r.status_code == 200 else ''}")
    got = r.content if binary else r.text
    if len(r.content) <= CACHE_MAX_BYTES:
        while len(_cache) >= CACHE_ENTRIES:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]), None)
        _cache[ck] = (time.time(), got)
    return got


def _num(s):
    return float(str(s).replace(",", "").strip())


def _period_day(p):
    """'2026Q2' -> '2026-04-01', '2026M10' or '2026-10' -> '2026-10-01', '2026' -> '2026-01-01', a day stays a day.
    A month, quarter or year is dated by its first day, as the series' FRED copies were."""
    p = p.strip()
    if re.fullmatch(r"\d{4}Q[1-4]", p):
        return f"{p[:4]}-{(int(p[5]) - 1) * 3 + 1:02d}-01"
    if re.fullmatch(r"\d{4}M\d\d", p):
        return f"{p[:4]}-{p[5:]}-01"
    if re.fullmatch(r"\d{4}-\d\d", p):
        return p + "-01"
    if re.fullmatch(r"\d{4}", p):
        return p + "-01-01"
    return p[:10]


def _mdy(s):
    """'11/27/2026' -> '2026-11-27'."""
    m, d, y = s.strip().strip('"').split("/")
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


# --- Bureau of Labor Statistics ---
BLS = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
# the first year each kind of series has values: a request for years before it is wasted
BLS_START = (("CES0000000001", 1939), ("WPU", 1913), ("CUSR0000SA0L1E", 1957), ("CUSR", 1947), ("LNS", 1948), ("JTS", 2000), ("LASST", 1976), ("SMS", 1990))
_bls_used = ["", 0]  # (day, requests this process made that day)
_bls_hist = {}  # series id -> (read at, [(YYYY-MM-01, value)])


def bls_limits():
    """(key, series a request, years a request, requests a day): with a registration key 50, 20 and 500; without, 25, 10 and 25."""
    k = os.environ.get("BLS_API_KEY", "").strip()
    return (k, 50, 20, 500) if k else (None, 25, 10, 25)


def bls_start(sid):
    return next((y for pre, y in BLS_START if sid.startswith(pre)), 1990)


def _bls_post(ids, y0, y1):
    """{series id: [(YYYY-MM-01, value)]} for up to a request's worth of series and years. Monthly values only (M13, the
    annual average, is left out); a value BLS marks as missing is left out."""
    key, per, years, daily = bls_limits()
    assert len(ids) <= per and y1 - y0 < years, (len(ids), y0, y1)
    day = time.strftime("%Y-%m-%d")
    if _bls_used[0] != day:
        _bls_used[:] = [day, 0]
    if _bls_used[1] >= daily:
        raise DailyLimit(f"BLS allows {daily} requests a day {'with this key' if key else 'without a key (set BLS_API_KEY for 500)'}: used up")
    _bls_used[1] += 1
    body = {"seriesid": list(ids), "startyear": str(y0), "endyear": str(y1)} | ({"registrationkey": key} if key else {})
    d = json.loads(_fetch(BLS, ttl=6 * 3600, body=body))
    if d.get("status") != "REQUEST_SUCCEEDED":
        msg = redact(" ".join(d.get("message") or []))[:200]
        if "threshold" in msg.lower():
            _bls_used[1] = daily  # BLS counts every client of this address or key: once it says so, ask no more today
            raise DailyLimit(f"BLS {d.get('status')}: {msg}")
        raise RuntimeError(f"BLS {d.get('status')}: {msg}")
    out = {}
    for s in (d.get("Results") or {}).get("series", []):
        pts = out.setdefault(s["seriesID"], [])
        for x in s.get("data", []):
            if re.fullmatch(r"M(0[1-9]|1[0-2])", x.get("period", "")):
                try:
                    pts.append((f'{x["year"]}-{x["period"][1:]}-01', _num(x["value"])))
                except ValueError:
                    continue
    return out


def bls_history(ids):
    """{series id: [(YYYY-MM-01, value)], oldest first} over each series' whole past, in as few requests as BLS allows: the
    series are taken in batches (50 a request with a key, 25 without), each batch over its years in steps (20 years, or 10).
    A batch is kept only when all its requests answered: a series is read whole or not at all. Kept for six hours."""
    _, per, years, _ = bls_limits()
    this, now = int(time.strftime("%Y")), time.time()
    want = sorted((s for s in dict.fromkeys(ids) if not (s in _bls_hist and now - _bls_hist[s][0] < 6 * 3600)), key=bls_start)
    for i in range(0, len(want), per):
        batch, got = want[i:i + per], {}
        for a in range(min(bls_start(s) for s in batch), this + 1, years):
            for sid, pts in _bls_post(batch, a, min(a + years - 1, this)).items():
                got.setdefault(sid, []).extend(pts)
        for sid in batch:
            _bls_hist[sid] = (time.time(), sorted(set(got.get(sid, []))))
    return {s: _bls_hist[s][1] for s in ids if s in _bls_hist}


def prefetch(specs):
    """Read the BLS series among these skills together, in as few requests as BLS allows, before they are read one by one."""
    ids = [s.split("|")[2] for s in specs if s.startswith("free|bls|")]
    if ids:
        try:
            bls_history(ids)
        except Exception as e:
            print("BLS not read in one go:", redact(e)[:200], flush=True)


def _bls_latest(sid):
    """The last two years of a BLS series. Every BLS series Tally maps is asked for at once (a request per 50), so the weekly
    round of a hundred BLS numbers costs a few requests, not one each."""
    if sid in _bls_hist and time.time() - _bls_hist[sid][0] < 6 * 3600:
        return _bls_hist[sid][1]
    _, per, _, _ = bls_limits()
    this = int(time.strftime("%Y"))

    def fetch(ids):
        out = {}
        for i in range(0, len(ids), per):
            out |= _bls_post(ids[i:i + per], this - 1, this)
        return out
    got = _memo(("bls-latest",), 6 * 3600, lambda: fetch(bls_known()))
    if sid not in got:
        got[sid] = fetch([sid]).get(sid, [])
    return sorted(got[sid])


def bls_known():
    """Every BLS series id the agency mapping uses, national and state."""
    out = [s.split("|")[2] for s, _ in MACRO_AGENCY.values() if s.startswith("free|bls|")]
    out += [state_spec(pat, code).split("|")[2] for pat in STATE_AGENCY for _, code in STATES if STATE_AGENCY[pat][0].startswith("free|bls|")]
    return list(dict.fromkeys(out))


# --- Bureau of Economic Analysis ---
BEA = "https://apps.bea.gov/api/data"


def _bea(params):
    key = _key("BEA_API_KEY", "BEA")
    q = "&".join(f"{k}={v}" for k, v in params.items())
    d = json.loads(_fetch(f"{BEA}?UserID={key}&method=GetData&ResultFormat=JSON&{q}", ttl=6 * 3600))["BEAAPI"]
    res = d.get("Results") or {}
    res = res[0] if isinstance(res, list) and res else res
    err = d.get("Error") or (res.get("Error") if isinstance(res, dict) else None)
    if err:
        raise RuntimeError(f"BEA: {redact(json.dumps(err))[:200]}")
    return res.get("Data") or []


def _bea_regional(table, line):
    """{USPS code: [(YYYY-01-01, value)]} for one line of a BEA state table, every state at once. BEA has renamed tables
    with and without a trailing N (SAGDP9N, SAGDP9): the other name is tried when the first is refused."""
    def fetch():
        try:
            rows = _bea({"datasetname": "Regional", "TableName": table, "LineCode": line, "GeoFips": "STATE", "Year": "ALL"})
        except RuntimeError:
            rows = _bea({"datasetname": "Regional", "TableName": table[:-1] if table.endswith("N") else table + "N", "LineCode": line, "GeoFips": "STATE", "Year": "ALL"})
        out = {}
        for x in rows:
            st = _BY_FIPS.get(str(x.get("GeoFips", ""))[:2]) if str(x.get("GeoFips", "")).endswith("000") else None
            try:
                v = _num(x["DataValue"])
            except (ValueError, KeyError):
                continue
            if st:
                out.setdefault(st, []).append((_period_day(x["TimePeriod"]), v))
        return {k: sorted(v) for k, v in out.items()}
    return _memo(("bea-reg", table, line), 6 * 3600, fetch)


def _bea_nipa(table, freq):
    """{series code: [(date, value)]} for a national accounts table at one frequency."""
    def fetch():
        out = {}
        for x in _bea({"datasetname": "NIPA", "TableName": table, "Frequency": freq, "Year": "ALL"}):
            try:
                out.setdefault(x["SeriesCode"], []).append((_period_day(x["TimePeriod"]), _num(x["DataValue"])))
            except (ValueError, KeyError):
                continue
        return {k: sorted(set(v)) for k, v in out.items()}
    return _memo(("bea-nipa", table, freq), 6 * 3600, fetch)


BEA_PAGES = {"T10105": "https://apps.bea.gov/iTable/?reqid=19&step=2&isuri=1&categories=survey#eyJhcHBpZCI6MTksInN0ZXBzIjpbMSwyLDNdLCJkYXRhIjpbWyJjYXRlZ29yaWVzIiwiU3VydmV5Il0sWyJOSVBBX1RhYmxlX0xpc3QiLCI1Il1dfQ==",
             "T10106": "https://apps.bea.gov/iTable/?reqid=19&step=2&isuri=1&categories=survey#eyJhcHBpZCI6MTksInN0ZXBzIjpbMSwyLDNdLCJkYXRhIjpbWyJjYXRlZ29yaWVzIiwiU3VydmV5Il0sWyJOSVBBX1RhYmxlX0xpc3QiLCI2Il1dfQ=="}
BEA_PAGE = {"NIPA": "https://www.bea.gov/data/gdp/gross-domestic-product", "T20600": "https://www.bea.gov/data/income-saving/personal-saving-rate",
            "T20804": "https://www.bea.gov/data/personal-consumption-expenditures-price-index", "SAGDP9": "https://www.bea.gov/data/gdp/gdp-state",
            "SAINC1": "https://www.bea.gov/data/income-saving/personal-income-by-state"}


# --- Census Bureau ---
POP_FILES = ("https://www2.census.gov/programs-surveys/popest/datasets/2000-2010/intercensal/state/st-est00int-alldata.csv",
             "https://www2.census.gov/programs-surveys/popest/datasets/2010-2020/state/totals/nst-est2020-alldata.csv",
             "https://www2.census.gov/programs-surveys/popest/datasets/2020-{v}/state/totals/NST-EST{v}-ALLDATA.csv")
H08 = "https://www2.census.gov/programs-surveys/cps/tables/time-series/historical-income-households/h08.xlsx"
CENSUS_PAGE = {"pop": "https://www.census.gov/programs-surveys/popest/data/tables.html",
               "h08": "https://www.census.gov/data/tables/time-series/demo/income-poverty/historical-income-households.html",
               "eits": "https://www.census.gov/econ/currentdata/"}


def census_population():
    """{USPS code or 'US': {year: people in thousands}}, July 1 of each year from 2000: the 2000s from the intercensal
    estimates, the 2010s from the Vintage 2020 estimates, and since 2020 from the newest vintage. FRED's copy reaches back
    to 1900 from older tables that have no machine-readable file: those years are not carried over."""
    def rows(url):
        return list(csv.DictReader(io.StringIO(_fetch(url, ttl=24 * 3600))))

    def fetch():
        out = {}

        def put(fips, row, years):
            code = "US" if fips == "00" else _BY_FIPS.get(fips)
            for y in years:
                v = row.get(f"POPESTIMATE{y}")
                if code and v not in (None, "", "X"):
                    out.setdefault(code, {})[y] = int(v) / 1000
        for r in rows(POP_FILES[0]):
            if (r.get("SEX"), r.get("ORIGIN"), r.get("RACE"), r.get("AGEGRP")) == ("0", "0", "0", "0"):
                put(r["STATE"].zfill(2), r, range(2000, 2010))
        for r in rows(POP_FILES[1]):
            if r.get("SUMLEV") in ("010", "040"):
                put(r["STATE"].zfill(2), r, range(2010, 2020))
        this = int(time.strftime("%Y"))
        for v in range(this, 2023, -1):  # the newest vintage there is: Vintage N comes out each December
            try:
                latest = rows(POP_FILES[2].format(v=v))
            except RuntimeError:
                continue
            for r in latest:
                if r.get("SUMLEV") in ("010", "040"):
                    put(r["STATE"].zfill(2), r, range(2020, v + 1))
            break
        return out
    return _memo(("census-pop",), 24 * 3600, fetch)


def _xlsx_rows(data):
    """The first sheet of an Excel file as rows of text cells, by column position (standard library only)."""
    import zipfile
    import xml.etree.ElementTree as ET
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        shared = ["".join(t.text or "" for t in si.iter(ns + "t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(ns + "si")]
    sheet = next(n for n in sorted(z.namelist()) if n.startswith("xl/worksheets/sheet"))
    out = []
    for row in ET.fromstring(z.read(sheet)).iter(ns + "row"):
        cells = {}
        for c in row.iter(ns + "c"):
            col = 0
            for ch in re.match(r"[A-Z]+", c.get("r", "A")).group(0):
                col = col * 26 + ord(ch) - 64
            v, t = c.find(ns + "v"), c.get("t")
            if t == "inlineStr":
                cells[col - 1] = "".join(x.text or "" for x in c.iter(ns + "t"))
            elif v is not None:
                cells[col - 1] = shared[int(v.text)] if t == "s" else v.text
        out.append([cells.get(i) for i in range(max(cells) + 1)] if cells else [])
    return out


def census_h08():
    """{USPS code or 'US': {year: real median household income}} from Census table H-8 (CPS ASEC), the block in constant
    dollars. Where a year has two estimates (2013 and 2017, from a change in the survey), the first listed, the newer one, is kept."""
    def fetch():
        rows, out, block, years = _xlsx_rows(_fetch(H08, ttl=24 * 3600, binary=True)), {}, False, {}
        names = {name.split(" (")[0]: code for name, code in STATES} | {"United States": "US"}
        for r in rows:
            first = (r[0] or "").strip() if r else ""
            if re.fullmatch(r"\d{4} Dollars", first):  # the block in constant dollars follows the one in current dollars
                block, years = True, {}
                continue
            if not block:
                continue
            if first == "State":
                for i, c in enumerate(r):
                    m = re.match(r"(\d{4})", (c or "").strip())
                    if i and m and int(m.group(1)) not in years.values():
                        years[i] = int(m.group(1))
                continue
            if first in names and years:
                for i, y in years.items():
                    try:
                        out.setdefault(names[first], {})[y] = _num(r[i])
                    except (ValueError, TypeError, IndexError):
                        continue
        return out
    return _memo(("census-h08",), 24 * 3600, fetch)


def census_eits(program, category, dtype, adjusted):
    """[(YYYY-MM-01, value)] from the Census economic indicators time series (CENSUS_API_KEY)."""
    key = _key("CENSUS_API_KEY", "Census economic indicators")
    url = (f"https://api.census.gov/data/timeseries/eits/{program}?get=cell_value,time_slot_id&for=us:*&time=from+1959"
           f"&category_code={category}&data_type_code={dtype}&seasonally_adj={adjusted}&key={key}")
    rows = json.loads(_fetch(url, ttl=6 * 3600))
    head = rows[0]
    out = []
    for r in rows[1:]:
        x = dict(zip(head, r))
        try:
            out.append((_period_day(x["time"]), _num(x["cell_value"])))
        except (ValueError, KeyError):
            continue
    return sorted(set(out))


# --- Federal Housing Finance Agency ---
FHFA_STATE = "https://www.fhfa.gov/hpi/download/quarterly_datasets/hpi_at_state.csv"
FHFA_PAGE = "https://www.fhfa.gov/data/hpi/datasets?tab=quarterly-data"


def fhfa_states():
    """{USPS code: [(quarter's first day, index)]} from FHFA's all-transactions state index (1980 Q1=100, not seasonally adjusted)."""
    def fetch():
        out = {}
        for r in csv.reader(io.StringIO(_fetch(FHFA_STATE, ttl=24 * 3600))):
            try:
                out.setdefault(r[0].strip(), []).append((f"{int(r[1])}-{(int(r[2]) - 1) * 3 + 1:02d}-01", _num(r[3])))
            except (ValueError, IndexError):
                continue
        return {k: sorted(v) for k, v in out.items()}
    return _memo(("fhfa",), 24 * 3600, fetch)


# --- Federal Reserve Board: Data Download Program packages (release, package id, how many observations to ask for) ---
FRB_PACKAGES = {"H15": ("H15", "d7e27b7b09a3a7feae95b9c61781fcd8", ""),  # selected interest rates, monthly averages
                "H6": ("H6", "798e2796917702a5f8423426ba7e6b42", ""),  # money stock, monthly
                "G19": ("G19", "696245eb361e0a8bc89b8e5b01cc971b", ""),  # consumer credit outstanding, seasonally adjusted
                "H41": ("H41", "ccfdc0c8cb86be87af324da79a6f8826", "1500"),  # H.4.1 table 5 (whole history is refused; 1,500 weeks reach 1998)
                "G17": ("G17", "403cc340ea3a19566b30770b9e4793ab", "")}  # industrial production, major aggregates


def frb_points(package, series):
    """[(date, value)] for one series of a Board package: a month is dated by its first day, a week by its own day."""
    def fetch():
        rel, pid, last = FRB_PACKAGES[package]
        url = (f"https://www.federalreserve.gov/datadownload/Output.aspx?rel={rel}&series={pid}&lastobs={last}&from=&to="
               "&filetype=csv&label=include&layout=seriescolumn&type=package")
        rows = list(csv.reader(io.StringIO(_fetch(url, ttl=6 * 3600))))
        head = next((r for r in rows if r and r[0] == "Time Period"), None)
        if not head or series not in head:
            raise RuntimeError(f"Federal Reserve {package}: no series {series}")
        i, out = head.index(series), []
        for r in rows[rows.index(head) + 1:]:
            try:
                out.append((_period_day(r[0]), _num(r[i])))
            except (ValueError, IndexError):
                continue  # ND, NA: no value that period
        return out
    return _memo(("frb", package, series), 6 * 3600, fetch)


# --- US Treasury ---
TREASURY_YIELDS = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{y}/all"
                   "?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv")
TREASURY_YIELD_PAGE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve"
DEBT = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny?fields=record_date,tot_pub_debt_out_amt&sort=record_date&page%5Bsize%5D=10000"
DEBT_PAGE = "https://fiscaldata.treasury.gov/datasets/debt-to-the-penny/"


def treasury_yield(col):
    """[(YYYY-MM-01, average)] of one maturity of the daily par yield curve ('10 Yr'), month by month since 1990, rounded to
    two decimals as the Board's H.15 rounds it. The month still under way is left out. Treasury's site takes about 20 seconds
    a year to answer (2026-11-29), so the whole history takes about twelve minutes; past years are kept for 30 days."""
    def fetch():
        this, month, days = int(time.strftime("%Y")), time.strftime("%Y-%m"), {}
        for y in range(1990, this + 1):
            rows = list(csv.reader(io.StringIO(_fetch(TREASURY_YIELDS.format(y=y), ttl=(30 if y < this else 1) * 24 * 3600))))
            if not rows or col not in rows[0]:
                continue
            i = rows[0].index(col)
            for r in rows[1:]:
                try:
                    d, v = _mdy(r[0]), _num(r[i])
                except (ValueError, IndexError):
                    continue
                if d[:7] < month:
                    days.setdefault(d[:7], []).append(v)
        return [(m + "-01", round(sum(v) / len(v) + 1e-9, 2)) for m, v in sorted(days.items())]
    return _memo(("treasury", col), 6 * 3600, fetch)


def treasury_debt():
    """[(quarter's first day, total public debt outstanding in millions)] from the last day each quarter has a value, since
    1993 (Debt to the Penny). The quarter still under way is left out."""
    def fetch():
        d = json.loads(_fetch(DEBT, ttl=6 * 3600))
        last = {}
        for x in d.get("data", []):
            y, m = int(x["record_date"][:4]), int(x["record_date"][5:7])
            last[f"{y}-{(m - 1) // 3 * 3 + 1:02d}-01"] = round(_num(x["tot_pub_debt_out_amt"]) / 1e6)
        now = time.strftime("%Y-%m")
        current = f"{now[:4]}-{(int(now[5:]) - 1) // 3 * 3 + 1:02d}-01"
        return sorted((k, v) for k, v in last.items() if k < current)
    return _memo(("debt",), 6 * 3600, fetch)


# --- Energy Information Administration ---
def eia_points(route, series, freq):
    key = _key("EIA_API_KEY", "EIA")
    url = (f"https://api.eia.gov/v2/{route}/data/?api_key={key}&frequency={freq}&data%5B0%5D=value&facets%5Bseries%5D%5B%5D={series}"
           "&sort%5B0%5D%5Bcolumn%5D=period&sort%5B0%5D%5Bdirection%5D=asc&length=5000")
    out = []
    for x in json.loads(_fetch(url, ttl=6 * 3600)).get("response", {}).get("data", []):
        try:
            out.append((_period_day(x["period"]), _num(x["value"])))
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(set(out))


# --- Department of Labor ---
DOL_CLAIMS = "https://oui.doleta.gov/unemploy/wkclaims/report.asp"
DOL_PAGE = "https://oui.doleta.gov/unemploy/claims.asp"


def dol_claims():
    """[(week ending, initial claims, seasonally adjusted)] for the nation, weekly since 1967."""
    def fetch():
        import xml.etree.ElementTree as ET
        this = int(time.strftime("%Y"))
        text = _fetch(DOL_CLAIMS, ttl=6 * 3600, form={"level": "us", "final_yr": str(this + 1), "strtdate": "1967", "enddate": str(this), "filetype": "xml", "submit": "Submit"})
        out = []
        for w in ET.fromstring(text.replace("&#160;", "")).iter("week"):
            try:
                out.append((_mdy(w.findtext("weekEnded")), _num(w.find("InitialClaims").findtext("SA"))))
            except (ValueError, AttributeError, TypeError):
                continue
        return sorted(out)
    return _memo(("dol",), 6 * 3600, fetch)


# --- Freddie Mac (shown on pages only: sources.PAGES) ---
PMMS = "https://www.freddiemac.com/pmms/docs/PMMS_history.csv"
PMMS_PAGE = "https://www.freddiemac.com/pmms"


def pmms(col="pmms30"):
    """[(the Thursday of the survey, rate)] from Freddie Mac's Primary Mortgage Market Survey history."""
    def fetch():
        out = []
        for r in csv.DictReader(io.StringIO(_fetch(PMMS, ttl=6 * 3600))):
            try:
                out.append((_mdy(r["date"]), _num(r[col])))
            except (ValueError, KeyError, AttributeError):
                continue
        return sorted(out)
    return _memo(("pmms", col), 6 * 3600, fetch)


def agency_points(spec, latest=False):
    """[(YYYY-MM-DD, value, the agency's own page, note)], oldest first, for a free|<agency>|… skill. latest=True asks only
    for what the newest value needs (for BLS: the last two years, shared by every BLS number)."""
    p = spec.split("|")
    src, page, what, scale = p[1], "", spec, 1.0
    weekly = False
    if src == "bls":
        pts, page, what = (_bls_latest(p[2]) if latest else bls_history([p[2]]).get(p[2], [])), f"https://data.bls.gov/timeseries/{p[2]}", f"series {p[2]}"
    elif src == "bea" and p[2] == "NIPA":
        pts, page, what = _bea_nipa(p[3], p[4]).get(p[5], []), BEA_PAGE.get(p[3], BEA_PAGE["NIPA"]), f"table {p[3]}, series {p[5]}"
    elif src == "bea":
        pts, page, what = _bea_regional(p[3], p[4]).get(p[5], []), BEA_PAGE.get(p[3].rstrip("N"), "https://apps.bea.gov/regional/"), f"table {p[3]}, line {p[4]}, {p[5]}"
    elif src == "census" and p[2] in ("pop", "h08"):
        d = (census_population() if p[2] == "pop" else census_h08()).get(p[3], {})
        pts, page = [(f"{y}-01-01", v) for y, v in sorted(d.items())], CENSUS_PAGE[p[2]]
        what = ("population estimates (July 1), " if p[2] == "pop" else "table H-8, ") + p[3]
    elif src == "census":
        pts, page, what = census_eits(*p[3:7]), CENSUS_PAGE["eits"], f"{p[3]} {p[4]} {p[5]}"
    elif src == "fhfa":
        pts, page, what = fhfa_states().get(p[3], []), FHFA_PAGE, f"all-transactions house price index, {p[3]}"
    elif src == "frb":
        pts, page, what = frb_points(p[2], p[3]), f"https://www.federalreserve.gov/datadownload/Choose.aspx?rel={FRB_PACKAGES[p[2]][0]}", f"{p[2]} series {p[3]}"
        scale, weekly = (float(p[4]) if len(p) > 4 else 1.0), p[3].endswith(".WW")
    elif src == "treasury" and p[2] == "yield":
        pts, page, what = treasury_yield(p[3]), TREASURY_YIELD_PAGE, f"par yield curve, {p[3]}, monthly average"
    elif src == "treasury":
        pts, page, what = treasury_debt(), DEBT_PAGE, "Debt to the Penny, total public debt outstanding, last day of the quarter"
    elif src == "eia":
        pts, page, what = eia_points(p[2], p[3], p[4]), f"https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={p[3]}&f={'W' if p[4] == 'weekly' else 'M'}", f"series {p[3]}"
        weekly = p[4] == "weekly"
    elif src == "dol":
        pts, page, what, weekly = dol_claims(), DOL_PAGE, "initial claims, seasonally adjusted", True
    elif src == "freddie":
        pts, page, what, weekly = pmms(p[2]), PMMS_PAGE, "Primary Mortgage Market Survey, 30-year fixed", True
    else:
        raise RuntimeError(f"unknown agency source {spec}")
    when = "period ending" if weekly else "period beginning"
    return [(d, round(v * scale, 6) if scale != 1.0 else v, page, f"{AGENCY_NAME[src]} {what}, {when} {d}") for d, v in pts]


# Each national FRED series (FRED above) and its source at the agency that makes it, with how the two differ ("" when they
# are the same definition, units and seasonal adjustment).
MACRO_AGENCY = {
    "CPIAUCSL": ("free|bls|CUSR0000SA0", ""),
    "CPILFESL": ("free|bls|CUSR0000SA0L1E", ""),
    "UNRATE": ("free|bls|LNS14000000", ""),
    "CIVPART": ("free|bls|LNS11300000", ""),
    "PAYEMS": ("free|bls|CES0000000001", ""),
    "JTSJOL": ("free|bls|JTS000000000000000JOL", ""),
    "PPIACO": ("free|bls|WPU00000000", ""),
    "FEDFUNDS": ("free|frb|H15|RIFSPFF_N.M", ""),
    "GS10": ("free|frb|H15|RIFLGFCY10_N.M", "the Board's H.15 monthly average of Treasury's daily yields, the series FRED copies (back to 1953); "
                                             "free|treasury|yield|10 Yr gives the same averages from Treasury itself, but only since 1990"),
    "GS2": ("free|frb|H15|RIFLGFCY02_N.M", "as GS10 (H.15, back to 1976); free|treasury|yield|2 Yr from 1990"),
    "M2SL": ("free|frb|H6|M2.M", ""),
    "TOTALSL": ("free|frb|G19|DTCTL.M", "same values (millions); the number was labelled billions, which resource_macro corrects"),
    "WALCL": ("free|frb|H41|RESPPMA_N.WW", ""),
    "INDPRO": ("free|frb|G17|IP.B50001.S", ""),
    "GDP": ("free|bea|NIPA|T10105|Q|A191RC", ""),
    "GDPC1": ("free|bea|NIPA|T10106|Q|A191RX", ""),
    "PCEPI": ("free|bea|NIPA|T20804|M|DPCERG", ""),
    "PSAVERT": ("free|bea|NIPA|T20600|M|A072RC", ""),
    "RSAFS": ("free|census|eits|marts|44X72|SM|yes", "Census codes not yet read with a key: confirm in the dry run"),
    "HOUST": ("free|census|eits|resconst|STARTS|TOTAL|yes", "Census codes not yet read with a key: confirm in the dry run"),
    "GFDEBTN": ("free|treasury|debt", "Debt to the Penny begins in 1993 (FRED's copy in 1966); the value on the quarter's last day, rounded to millions; "
                                      "3 of 133 quarters differed from FRED's on 2026-11-29 (2020 Q1 by 2%)"),
    "MCOILWTICO": ("free|eia|petroleum/pri/spt|RWTC|monthly", ""),
    "GASREGW": ("free|eia|petroleum/pri/gnd|EMM_EPMR_PTE_NUS_DPG|weekly", ""),
    "ICSA": ("free|dol|claims", "same values; Labor's claims database runs about three weeks behind its Thursday press release, which FRED copies"),
    "MORTGAGE30US": ("free|freddie|pmms30", "Freddie Mac's own file; its licence covers showing it on a website, so it stays on its page and out of the open data"),
    # MSPUS (median sales price of houses sold, quarterly) has no reader yet: Census publishes it only in quarterly tables
}

# Each state series (STATE_SERIES above): its source at the agency, {code} the state's USPS code and {fips} its FIPS code,
# and how the two differ.
STATE_AGENCY = {
    "{}UR": ("free|bls|LASST{fips}0000000000003", ""),
    "{}NA": ("free|bls|SMS{fips}000000000000001", ""),
    "{}POP": ("free|census|pop|{code}", "Census files begin in 2000 (FRED's copy in 1900); the 2010s are the Vintage 2020 estimates"),
    "{}RGSP": ("free|bea|Regional|SAGDP9|1|{code}", ""),
    "{}PCPI": ("free|bea|Regional|SAINC1|3|{code}", ""),
    "MEHOINUS{}A672N": ("free|census|h08|{code}", ""),
    "{}STHPI": ("free|fhfa|state|{code}", ""),
}


def state_spec(pat, code):
    return STATE_AGENCY[pat][0].format(code=code, fips=STATE_FIPS[code])


STATE_OF_SKILL = {state_spec(pat, code): code for _, code in STATES for pat in STATE_AGENCY}


def agency_for(fred_id):
    """(agency skill, how it differs) for a FRED series id, national or state; None when there is no agency source for it."""
    if fred_id in MACRO_AGENCY:
        return MACRO_AGENCY[fred_id]
    code = STATE_OF.get(fred_id)
    for pat, (_, diff) in STATE_AGENCY.items():
        if code and pat.format(code) == fred_id:
            return state_spec(pat, code), diff
    return None


def definition(fred_id):
    """(question, unit) a national number should carry, from FRED above; None for a state series (their wording is unchanged)."""
    return next(((q, unit) for sid, _, q, unit in FRED if sid == fred_id), None)


def needs_key(spec):
    """The environment variable an agency skill needs ('' when none; BLS works without one, within smaller limits)."""
    p = (spec or "").split("|")
    return {"bea": "BEA_API_KEY", "eia": "EIA_API_KEY"}.get(p[1] if len(p) > 1 else "") or ("CENSUS_API_KEY" if p[1:3] == ["census", "eits"] else "")
