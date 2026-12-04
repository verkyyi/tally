"""Tally flows: create, run now, sync from Telem monitors, feedback."""
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import db
import publication
import evidence
import lessons
import llm
import telem
import free_sources


def norm_url(u):
    """Ledger key: host + path, no scheme, no tracking params, no trailing slash."""
    try:
        s = urlsplit(u.strip())
    except ValueError:
        return u.strip().lower()
    host = s.netloc.lower().removeprefix("www.")
    qs = "&".join(p for p in s.query.split("&") if p and not p.lower().startswith(("utm_", "ref=", "source=")))
    return (host + s.path.rstrip("/") + ("?" + qs if qs else "")) or u.strip().lower()


def domain(u):
    return urlsplit(u or "").netloc.lower().removeprefix("www.")


SKILLS = os.path.join(os.path.dirname(__file__), "skills")


def skill_text(m):
    """The reading instructions for a number: its live recipe's, else the stock ones for its kind of source, else None (general method)."""
    if (m or {}).get("instructions"):
        return m["instructions"]
    name = (m or {}).get("skill")
    path = os.path.join(SKILLS, f"{name}.md") if name and name.replace("_", "").isalnum() else None
    return open(path).read() if path and os.path.exists(path) else None


def metric(mid):
    return db.one("SELECT * FROM metrics WHERE id=?", (mid,))


AGG = ("sum", "avg", "max")


def reduce_rows(reducer, rows):
    """The recipe's last step: turn ledger entries into one number."""
    if reducer not in AGG:
        return len(rows)
    vals = [r["value"] for r in rows if r["value"] is not None]
    if not vals:
        return 0
    return sum(vals) if reducer == "sum" else max(vals) if reducer == "max" else round(sum(vals) / len(vals), 2)


# ---------- numbers counted per period ----------
# "Funding this month" is one lasting number, not a new number every month: its entries carry their own dates, its value is
# counted inside the current month, each finished month is kept as one point of its history, and the page can show any month.

def period_span(period, start=None):
    """(first day, first day of the next period) as 'YYYY-MM-DD', for the period holding `start` (default: today)."""
    d = datetime.strptime(start[:10], "%Y-%m-%d") if start else datetime.now(timezone.utc)
    n = 3 if period == "quarter" else 1
    m0 = (d.month - 1) // n * n + 1
    a = d.replace(month=m0, day=1)
    b = (a.replace(year=a.year + 1, month=m0 + n - 12) if m0 + n > 12 else a.replace(month=m0 + n))
    return a.strftime("%Y-%m-%d"), b.strftime("%Y-%m-%d")


def period_label(period, start, short=False):
    d = datetime.strptime(start[:10], "%Y-%m-%d")
    return f"Q{(d.month - 1) // 3 + 1} {d.year}" if period == "quarter" else d.strftime("%b %Y" if short else "%B %Y")


def period_sql(m, start=None):
    """An SQL condition (and its values) keeping only the entries dated inside the period; empty for ordinary numbers.
    An entry with no date of its own counts in the period it was first seen."""
    if not (m or {}).get("period"):
        return "", ()
    a, b = period_span(m["period"], start)
    return " AND COALESCE(date, substr(first_seen_at,1,10))>=? AND COALESCE(date, substr(first_seen_at,1,10))<?", (a, b)


def count_value(mid, start=None):
    """The value of a ledger metric: its reducer (count by default) applied to the entries (of the period, when it has one)."""
    m = db.one("SELECT reducer, period FROM metrics WHERE id=?", (mid,)) or {}
    cond, vals = period_sql(m, start)
    return reduce_rows(m.get("reducer"), db.q("SELECT value FROM entries WHERE metric_id=? AND held_out=0" + cond, (mid,) + vals))


def retext(m, old_start, new_start):
    """The number's question and searches, with the period they name moved from one period to another."""
    out = {}
    for k in ("question", "search_query", "monitor_query"):
        t = m.get(k) or ""
        if m["period"] == "month":
            for short in (False, True):
                t = t.replace(period_label("month", old_start, short), period_label("month", new_start, short))
        else:
            o, n = datetime.strptime(old_start, "%Y-%m-%d"), datetime.strptime(new_start, "%Y-%m-%d")
            t = t.replace(o.strftime("since %B %-d, %Y"), n.strftime("since %B %-d, %Y"))
        out[k] = t
    return out


def reported_by_period(m):
    """True for a figure that is a total for a quarter or a year (quarterly revenue), as opposed to a level that carries on."""
    return (m.get("title") or "").split(" · ")[-1].lower().startswith(("quarterly ", "annual "))


def by_period(m, pts):
    """True when this number's history is one point per period (so it is drawn as bars)."""
    if reported_by_period(m or {}):
        return len(pts) >= 2
    return bool((m or {}).get("period")) and len({period_span(m["period"], p["at"])[0] for p in pts}) == len(pts) >= 2


def periods(m):
    """Period starts this number has a value for, newest first: the current one, then every finished one kept in its history."""
    cur = period_span(m["period"])[0]
    past = {period_span(m["period"], r["as_of"])[0] for r in db.q("SELECT as_of FROM observations WHERE metric_id=? AND origin IN ('period','source_history') AND value IS NOT NULL", (m["id"],))}
    return [cur] + sorted(past - {cur}, reverse=True)


def roll_periods():
    """When a new month or quarter starts: keep the finished period's total as one point, and point the number at the new period."""
    n = 0
    for m in db.q("SELECT * FROM metrics WHERE period IS NOT NULL"):
        cur = period_span(m["period"])[0]
        old = m.get("period_at") or cur
        if old == cur:
            if not m.get("period_at"):
                db.run("UPDATE metrics SET period_at=? WHERE id=?", (cur, m["id"]))
            continue
        end = (datetime.strptime(period_span(m["period"], old)[1], "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%dT23:59:00Z")
        db.run("DELETE FROM observations WHERE metric_id=? AND as_of=? AND origin='period'", (m["id"], end))
        db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded,quote) VALUES(?,?,?,?,?,0,?)",
               (m["id"], count_value(m["id"], old), end, None, "period", f"total for {period_label(m['period'], old)}"))
        t = retext(m, old, cur)
        db.run("UPDATE metrics SET question=?, search_query=?, monitor_query=?, period_at=? WHERE id=?", (t["question"], t["search_query"], t["monitor_query"], cur, m["id"]))
        record_count_obs(m["id"], "period")
        n += 1
    return n


ROUND_KINDS = {"total funding raised": "funding", "latest round size": "latest_round", "latest valuation": "valuation",
               "valuation at ipo": "valuation", "valuation at acquisition": "valuation"}  # a listed company has no "latest" valuation: its record ends at the price it went public at


def round_kind(m):
    """'funding', 'latest_round' or 'valuation' for a number that only moves when a round is announced, else None."""
    t = (m.get("title") or "").lower()
    return next((k for suffix, k in ROUND_KINDS.items() if t.endswith(suffix)), None)


def stepped(m):
    """True for a number that holds its value until an event changes it (a round, a price change): drawn as steps, not slopes."""
    return bool(round_kind(m)) or (m.get("title") or "").lower().endswith("plan price") or bool(update_plan(m).get("holds"))


def latest_obs(mid):
    return db.one("SELECT * FROM observations WHERE metric_id=? AND value IS NOT NULL ORDER BY as_of DESC, id DESC LIMIT 1", (mid,))


def follow(user, mid):
    db.run("INSERT OR IGNORE INTO board_items(user,metric_id,muted) VALUES(?,?,0)", (user, mid))


SITE = os.environ.get("TALLY_SITE", "https://tallycatalog.com")
WEBHOOK_HOSTS = ("https://hooks.slack.com/", "https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")


def same_value(before, after):
    if before is None or after is None:
        return before is after
    try:
        return float(before) == float(after)
    except (ValueError, TypeError):
        return str(before) == str(after)


def is_major(kind, before, after, metric_kind):
    """A change that moved the number, as opposed to a small edit to one entry."""
    if kind in ("entity_added", "value_changed") and (before is None or after is None or same_value(before, after)):
        return False
    if kind == "entity_added":
        return before is not None
    if kind == "value_changed" and metric_kind == "direct":
        return not (isinstance(after, str) and after.strip().startswith("{")) and not (isinstance(before, str) and before.strip().startswith("{"))
    return kind == "source_changed"


def post_webhook(url, text):
    import httpx
    if not url or not url.startswith(WEBHOOK_HOSTS):
        return False
    try:
        r = httpx.post(url, json={"content": text} if "discord" in url else {"text": text}, timeout=8)
        return r.status_code < 300
    except httpx.HTTPError:
        return False


def notify(mid, before, after, kind, note):
    """Tell everyone who follows this number and has alerts on. Runs off the request thread; a failed post is dropped."""
    if publication.pending(mid):
        return
    m = metric(mid)
    hooks = [r["webhook_url"] for r in db.q("SELECT u.webhook_url FROM users u JOIN board_items b ON b.user=u.id WHERE b.metric_id=? AND b.muted=0 AND u.webhook_url IS NOT NULL", (mid,))]
    if not m or not hooks or not is_major(kind, before, after, m["kind"]):
        return
    text = f"{m['title']}: {before} → {after}" + (f" · {note}" if note else "") + f"\n{SITE}/n/{mid}"
    import threading
    for h in set(hooks):
        threading.Thread(target=post_webhook, args=(h, text), daemon=True).start()


def add_change(mid, before, after, origin, kind, note=None, entry_id=None, url=None, at=None):
    if kind in ("entity_added", "value_changed") and before is not None and same_value(before, after):
        return
    db.run("INSERT INTO changes(metric_id,before,after,entry_id,at,origin,kind,note,url) VALUES(?,?,?,?,?,?,?,?,?)",
           (mid, None if before is None else str(before), None if after is None else str(after),
            entry_id, at or db.now(), origin, kind, note, url))
    try:
        notify(mid, None if before is None else str(before), None if after is None else str(after), kind, note)
    except Exception as e:  # an alert must never break recording the change
        print("notify failed:", str(e)[:120])


def fmt(v):
    return None if v is None else (str(int(v)) if float(v).is_integer() else str(v))


# ---------- direct ----------

# ---------- never guess: a number must be readable in the text it was taken from ----------
def _renderings(v):
    """The ways a number is usually written: 3370000000 -> 3.37 (billion), 3370 (million), 3,370,000,000; 1.25e12 -> 1.25 (trillion) ..."""
    out = set()
    for div in (1, 1e3, 1e6, 1e9, 1e12):  # as written, in thousands, millions, billions, trillions
        x = v / div
        if abs(x) < 0.001:
            continue
        for f in ("%.0f", "%.1f", "%.2f", "%.3f"):
            t = f % x
            if "." in t:
                t = t.rstrip("0").rstrip(".")
            if abs(float(t) * div - v) <= abs(v) * 0.006:  # a rendering that rounds the value away is not evidence
                out.add(t)
    return {t for t in out if t not in ("", "0", "-0")}


def supported(value, text):
    """True if the value can be read in the text. Commas are ignored; 4.77 matches 4.77432; 25 does not match 250 or 1.25."""
    if not isinstance(value, (int, float)) or not text:
        return False
    hay = text.replace(",", "")
    for t in _renderings(abs(float(value))):  # a loss is written "(567)" or "a loss of $567 million": the sign is in the words, not the digits
        tail = r"\d*" if "." in t else ""
        if re.search(r"(?<![\d.])" + re.escape(t) + tail + r"(?![\d])", hay):
            return True
    return False


def read_every(m):
    """How often a number is read, for its card: 'week' or 'month' when its pace is that slow, else None (daily or so)."""
    days = 0 if telem.monitors() and m.get("telem_monitor_id") else (m.get("check_interval_s") or 0) / 86400
    plan = update_plan(m).get("every")
    return "month" if plan == "month" or days >= 30 else "week" if plan == "week" or days >= 4 else None


def update_plan(m):
    """The machine-readable plan the creating agent left for keeping this number current, or {}."""
    try:
        p = json.loads((m or {}).get("update_json") or "{}")
        return p if isinstance(p, dict) else {}
    except ValueError:
        return {}


def read_json_path(url, path):
    """Read one value from a public JSON API by a dotted path with [index] steps ("data.items[0].count"). None when it is not there."""
    import httpx
    try:
        r = httpx.get(url, timeout=20, headers={"User-Agent": "tally-catalog", "Accept": "application/json"}, follow_redirects=True)
        v = r.json() if r.status_code == 200 else None
        for part in re.findall(r"[^.\[\]]+", path):
            v = v[int(part)] if isinstance(v, list) else v[part]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return None
    return {"value": float(v), "evidence_url": url, "quote": f"{path}: {v}", "_structured": True} if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def resolve_direct(m, exclude_domain=None, fresh=False):
    """Search, fetch the top pages, extract. Returns the extraction dict or None."""
    if free_sources.is_free(m):  # read straight from a free public API: no search, no model
        return free_sources.read(m["skill"])
    plan = update_plan(m)
    if plan.get("method") == "json" and plan.get("url") and plan.get("json_path"):  # the creating agent found an API that states it: no search, no model
        ex = read_json_path(plan["url"], plan["json_path"])
        if ex:
            return ex
    urls, results = [], None
    if m.get("source_url") and domain(m["source_url"]) != exclude_domain:
        urls.append(m["source_url"])
    # Compare the pinned page with newly discovered evidence on each text read.
    results, _ = telem.search(m["search_query"] or m["question"], m["id"], auto=True, num_results=5)
    hint = (m.get("source_hint") or "").lower()
    results.sort(key=lambda r: (0 if hint and hint in domain(r["url"]) else 1, r.get("rank") or 99))
    results = lessons.rank(lessons.kind_of(m.get("title")), results)
    for r in results:
        if domain(r["url"]) != exclude_domain and r["url"] not in urls:
            urls.append(r["url"])
    pages = [p for p in telem.fetch(urls[:5], m["id"], fresh=True) if p["ok"]]  # always the live page: a cached copy gave a stale count once
    ex = llm.extract_direct(m["question"], m.get("unit") or "", pages, skill_text(m)) if pages else None
    plain = [p["url"] for p in pages if p.get("provider") == "direct"]
    if plain and (not ex or not isinstance(ex.get("value"), (int, float))):
        # The site's own text did not hold the value (often a page filled in by script): read those pages through the reading service once.
        again = [p for p in telem.fetch(plain[:5], m["id"], fresh=True, direct=False) if p["ok"]]
        if again:
            pages = [p for p in pages if p["url"] not in plain] + again
            ex = llm.extract_direct(m["question"], m.get("unit") or "", pages, skill_text(m))
    if not ex or not isinstance(ex.get("value"), (int, float)):
        # The page text had no value (often a script-rendered page). Try what search providers read from it.
        if results is None:
            results, _ = telem.search(m["search_query"] or m["question"], m["id"], auto=True, num_results=5)
        snips = [{"url": r["url"], "content": r["title"] + "\n" + r["summary"]} for r in results
                 if r["summary"] and domain(r["url"]) != exclude_domain][:8]
        ex = llm.extract_direct(m["question"], m.get("unit") or "", snips, skill_text(m)) if snips else None
    if not ex or not isinstance(ex.get("value"), (int, float)):
        return None
    page = next((p["content"] for p in pages if p["url"] == ex.get("evidence_url")), "")
    if not page and ex.get("evidence_url") and telem.may_read(ex["evidence_url"]):
        # The value came from what a search provider said about a page that was not among those read. A summary cannot be
        # checked against its page, so the page is read now and the value taken from its own words, or not at all.
        got = [p for p in telem.fetch([ex["evidence_url"]], m["id"], fresh=True) if p["ok"]]
        again = llm.extract_direct(m["question"], m.get("unit") or "", got, skill_text(m)) if got else None
        if again and isinstance(again.get("value"), (int, float)):
            ex, page = again, next((p["content"] for p in got if p["url"] == again.get("evidence_url")), got[0]["content"])
            ex["evidence_url"] = ex.get("evidence_url") if any(p["url"] == ex.get("evidence_url") for p in got) else got[0]["url"]
    m["_read"] = ex["value"]  # what this read found, whether or not it passes the review: run_now uses it to tell "unchanged" from "nothing found"
    passed = evidence.assess(m, ex, page)
    lessons.note(lessons.kind_of(m.get("title")), ex.get("evidence_url"), passed, (ex.get("_review") or {}).get("reason"))  # how this page did for this kind of number
    if not passed:
        return None

    return ex


JUMP = 3.0  # a reading more than 3x away from the last one is not taken on one source's word


def jump_held(m, ex):
    """True if this reading is more than 3x away from the last one and no second source agrees with it.
    Such a reading is not recorded: the number keeps its last value until two sources say the same."""
    prev = latest_obs(m["id"])
    if not prev or prev["value"] == ex.get("value") or free_sources.is_free(m):
        return False
    if prev["value"] and 1 / JUMP <= ex["value"] / prev["value"] <= JUMP:
        return False
    try:
        second = resolve_direct(m, exclude_domain=domain(ex["evidence_url"]))
    except telem.TelemError:
        second = None
    if second and domain(second.get("evidence_url")) != domain(ex.get("evidence_url")) and (second.get("value") == ex["value"] or (ex["value"] and second.get("value") and 0.8 <= second["value"] / ex["value"] <= 1.25)):
        return False
    print("held jump:", m["id"], prev["value"], "->", ex["value"], "second source:", (second or {}).get("value"))
    return True


APPROX = "approximate figure"  # the label of a value its source gave as "about": the page then says "about" as well


def record_direct(m, ex, origin):
    if publication.pending(m["id"]):
        evidence.hold(m, ex, publication.LABEL)
        return False
    if not evidence.finite(ex.get("value")):
        evidence.hold(m, ex, "Invalid numeric value")
        return False
    trusted = free_sources.is_free(m) or ex.get("_structured") is True
    if not trusted:
        reason = evidence.rejection(m, ex)
        if reason or not (ex.get("_review") or {}).get("accepted"):
            evidence.hold(m, ex, reason or "Evidence was not verified")
            return False
        if jump_held(m, ex):
            evidence.hold(m, ex, "Unexplained jump")
            return False
    prev = latest_obs(m["id"])
    review = ex.get("_review") or {}
    at = review.get("effective_date") or (ex.get("as_of") if trusted else None) or db.now()
    if len(at) == 10:
        at += "T00:00:00Z"
    db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded,quote,recipe_version,collected_at,evidence_json,label) VALUES(?,?,?,?,?,0,?,?,?,?,?)",
           (m["id"], ex["value"], at, ex["evidence_url"], origin, ex.get("quote"), m.get("recipe_version"), db.now(), json.dumps(review), APPROX if review.get("approximate") else None))
    changed = prev is not None and prev["value"] != ex["value"]
    if changed:
        add_change(m["id"], fmt(prev["value"]), fmt(ex["value"]), origin, "value_changed", url=ex["evidence_url"])
    return changed


# ---------- count ----------

def find_entries(m):
    """Search (tavily pinned, plus auto-routed providers), fetch listing pages, extract entries."""
    query = m["search_query"] or m["question"]
    r1, _ = telem.search(query, m["id"], include=["tavily"], auto=False, num_results=10)
    r2, _ = telem.search(query, m["id"], auto=True, num_results=10)
    seen, results = set(), []
    for r in r1 + r2:
        k = norm_url(r["url"])
        if k not in seen:
            seen.add(k)
            results.append(r)
    urls = [m["source_url"]] if m.get("source_url") else []
    hint = (m.get("source_hint") or "").lower()
    urls += [r["url"] for r in results if hint and hint in domain(r["url"])][:2]
    pages = [p for p in telem.fetch(urls[:3], m["id"], fresh=True)] if urls else []
    pages = [p for p in pages if p["ok"]]
    entries = llm.extract_count(m["question"], results, pages, skill_text(m), m.get("field") if m.get("reducer") in AGG else None)
    page_text = " ".join(p["content"] for p in pages)
    by_url = {}
    for r in results:
        by_url.setdefault(norm_url(r["url"]), []).append(r["title"] + " " + r["summary"])
    for e in entries:
        e["found_via"] = "fetch" if e.get("url") and e["url"] in page_text else "search"
        if isinstance(e.get("value"), (int, float)):
            own = " ".join(by_url.get(norm_url(e["url"]), [])) if e.get("url") else ""
            if not supported(e["value"], e["title"] + " " + own) and not (e["found_via"] == "fetch" and supported(e["value"], page_text)):
                print("entry amount not in its text, left out of the total:", m["id"], e["title"][:60], e["value"])
                e["value"] = None
    return entries


_ROUND = re.compile(r"\s*(.+?)\s+(raises|raised|secures|secured|closes|closed|lands|landed|bags|nabs|gets|announces|pulls in)\b", re.I)


def round_key(title):
    """'Nebuly raises $21M Series A' -> 'nebuly'. The same round reported by two sites must be one entry."""
    mt = _ROUND.match(title or "")
    return re.sub(r"[^a-z0-9]+", "", mt.group(1).lower()) if mt else None


def upsert_entries(m, entries, origin, record_changes=True):
    """Insert new entries by key. Returns the new entry ids. The count is always COUNT(entries)."""
    new_ids = []
    rounds = (m.get("reducer") in AGG) or m.get("skill") == "funding_rounds"  # entries are funding rounds: one per company, whatever the URL
    seen = {round_key(r["title"]): r for r in db.q("SELECT id, title, value FROM entries WHERE metric_id=? AND held_out=0", (m["id"],))} if rounds else {}
    for e in entries:
        key = norm_url(e["url"]) if e.get("url") else e["title"].strip().lower()
        row = db.one("SELECT id, held_out FROM entries WHERE metric_id=? AND key=?", (m["id"], key))
        if row and not row["held_out"]:
            continue
        rk = round_key(e["title"]) if rounds else None
        if rk and rk in seen:
            if seen[rk]["value"] is None and isinstance(e.get("value"), (int, float)):  # the first report had no amount; this one does
                db.run("UPDATE entries SET value=? WHERE id=?", (e["value"], seen[rk]["id"]))
                seen[rk]["value"] = e["value"]
            continue
        before = count_value(m["id"])
        if row:  # held out of the seeded ledger; this run found it for real
            db.run("UPDATE entries SET held_out=0, seeded=0, first_seen_at=? WHERE id=?", (db.now(), row["id"]))
            eid = row["id"]
        else:
            eid, _ = db.run("INSERT INTO entries(metric_id,key,title,url,first_seen_at,seeded,held_out,found_via,date) VALUES(?,?,?,?,?,0,0,?,?)",
                            (m["id"], key, e["title"].strip(), e.get("url"), db.now(), e.get("found_via"), _date(e.get("date"))))
            if isinstance(e.get("value"), (int, float)):
                db.run("UPDATE entries SET value=? WHERE id=?", (e["value"], eid))
            if rk:
                seen[rk] = {"id": eid, "title": e["title"], "value": e.get("value")}
        new_ids.append(eid)
        if record_changes and before != count_value(m["id"]):
            add_change(m["id"], fmt(before), fmt(count_value(m["id"])), origin, "entity_added", note=e["title"].strip(), entry_id=eid, url=e.get("url"))
    return new_ids


def _date(x):
    return x if isinstance(x, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", x) else None


def backfill(mid, days=7):
    """History from real dates only: the count on each of the last days, from the entries' own dates.
    Entries with no date count from the day they were first seen. Skipped when too few entries are dated."""
    es = db.q("SELECT date, first_seen_at, value FROM entries WHERE metric_id=? AND held_out=0", (mid,))
    red = (db.one("SELECT reducer FROM metrics WHERE id=?", (mid,)) or {}).get("reducer")
    dated = [e for e in es if e["date"]]
    if not es or len(dated) * 2 < len(es) or db.one("SELECT 1 x FROM observations WHERE metric_id=? AND seeded=1", (mid,)):
        return 0
    db.run("DELETE FROM observations WHERE metric_id=? AND origin='backfill'", (mid,))
    today = datetime.now(timezone.utc).date()
    for back in range(days, 0, -1):
        day = (today - timedelta(days=back)).isoformat()
        n = reduce_rows(red, [e for e in es if (e["date"] or e["first_seen_at"][:10]) <= day])
        db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded) VALUES(?,?,?,?,?,0)", (mid, n, day + "T23:59:00Z", None, "backfill"))
    return days


def record_count_obs(mid, origin):
    db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded) VALUES(?,?,?,?,?,0)",
           (mid, count_value(mid), db.now(), None, origin))


# ---------- flows ----------

# Questions about a known data source go straight to its curated skill: no cold start, no guessing from search.
SKILL_ROUTES = [
    (re.compile(r"\b(yc|y ?combinator)\b", re.I), {"skill": "yc_directory", "source_url": "https://yc-oss.github.io/api/meta.json",
                                                   "kind": "direct", "curated": 1}),
]


def route_skill(question):
    for rx, o in SKILL_ROUTES:
        if rx.search(question):
            return dict(o)
    return {}


MATCH_AMONG = 150  # numbers the model is asked to compare a question with
_WORD = re.compile(r"[a-z0-9]+")
_COMMON = {"the", "of", "a", "an", "and", "or", "for", "in", "on", "at", "to", "by", "per", "is", "are", "was", "does", "do", "did", "has", "have", "how", "many", "much",
           "what", "which", "its", "it", "s", "as", "with", "from", "this", "that", "most", "recent", "latest", "current", "total", "number", "count"}


def _words(text):
    """The words of a question that say whose number it is and what kind, with each neighbouring pair also joined
    ("open ai" also counts as "openai", and the other way round is covered by the record's own titles)."""
    w = [x for x in _WORD.findall((text or "").lower()) if x not in _COMMON and (len(x) > 1 or x.isdigit())]
    return set(w) | {a + b for a, b in zip(w, w[1:])}


def match_candidates(question, limit=MATCH_AMONG):
    """The numbers in the record that share the question's words, the most telling words first: [{id, question}].
    A word few numbers carry (a company's name) counts for more than one most of them carry ("revenue")."""
    asked = _words(question)
    if not asked:
        return []
    rows = db.q("SELECT id, question, title FROM metrics")
    seen, shared = {}, []
    for r in rows:
        own = _words((r["title"] or "") + " " + (r["question"] or "")) & asked
        if own:
            shared.append((r, own))
            for w in own:
                seen[w] = seen.get(w, 0) + 1
    weight = {w: math.log(1 + len(rows) / n) for w, n in seen.items()}
    shared.sort(key=lambda x: (-sum(weight[w] for w in x[1]), x[0]["id"]))
    return [{"id": r["id"], "question": r["question"]} for r, _ in shared[:limit]]


def match_metric(question):
    """The number already in the record that answers this question, if there is one. The model compares the question
    with the numbers that share its words, not with the whole record: at 73,000 numbers the full list was 2.3 million
    tokens, the API refused every call, and nothing new could be created (2026-11-30 to 2026-12-04)."""
    return llm.match(question, match_candidates(question))


def create_metric(user, question, overrides=None, skip_match=False):
    """Match the question to the shared catalog, or create a new metric. Returns (metric, matched)."""
    overrides = route_skill(question) | (overrides or {})
    mid = None if skip_match else match_metric(question)
    if mid:
        follow(user, mid)
        return metric(mid), True

    d = llm.define(question)
    d.update({k: v for k, v in overrides.items() if v and k not in ("no_monitor", "curated", "template_id", "skill", "company")})
    d["kind"] = "count" if d.get("kind") == "count" else "direct"
    mid, _ = db.run(
        "INSERT INTO metrics(question,title,kind,unit,source_url,search_query,monitor_query,telem_monitor_id,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (question, d.get("title") or question[:40], d["kind"], d.get("unit"), d.get("source_url"),
         d.get("search_query") or question, d.get("monitor_query") or question, d.get("telem_monitor_id"), user, db.now()))
    follow(user, mid)
    m = metric(mid)
    m["source_hint"] = d.get("source_hint")
    extra = {k: overrides.get(k) for k in ("curated", "template_id", "skill", "company") if overrides.get(k)}
    if d["kind"] == "count" and d.get("reducer") in AGG:
        extra |= {"reducer": d["reducer"], "field": d.get("field") or "value"}
    if extra:
        db.run("UPDATE metrics SET " + ",".join(f"{k}=?" for k in extra) + " WHERE id=?", (*extra.values(), mid))
        m.update(extra)

    if m["kind"] == "direct":
        ex = resolve_direct(m)
        if ex:
            unit = (ex.get("unit") or "").strip().replace("€", "EUR ").replace("$", "USD ").replace("£", "GBP ").strip()
            # The page decides the currency, not the guess made before reading it.
            if unit and unit[:3].upper() in ("USD", "EUR", "GBP") and unit[:3].upper() != (m["unit"] or "")[:3].upper():
                db.run("UPDATE metrics SET unit=? WHERE id=?", (unit[:3].upper() + (m["unit"] or "")[3:] if (m["unit"] or "")[:3].upper() in ("USD", "EUR", "GBP") else unit, mid))
            db.run("UPDATE metrics SET source_url=? WHERE id=?", (ex["evidence_url"], mid))
            record_direct(m, ex, "run_now")
    else:
        upsert_entries(m, find_entries(m), "run_now", record_changes=False)
        backfill(mid)
        record_count_obs(mid, "run_now")
    db.run("UPDATE metrics SET refreshes=refreshes+1, last_checked_at=? WHERE id=?", (db.now(), mid))

    if not m["telem_monitor_id"] and not overrides.get("no_monitor"):
        ensure_monitor(metric(mid))  # pack tiles skip this to stay fast; the pacer gives them one within minutes
    return metric(mid), False


# ---------- every metric has a monitor, paced by how often it actually changes ----------
PACE_MIN, PACE_START, PACE_QUIET_START, PACE_MAX = 900, 3600, 6 * 3600, 24 * 3600
BASE_FREQS = ("1d", "12h", "6h")  # Telem's own schedule is the slow floor; this server adds the ticks in between


def _in(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


_monitors_full_until = 0.0  # Telem caps a project's monitors (10 on the hackathon plan); stop asking for a while once it says so


def ensure_monitor(m):
    """Give a metric its Telem monitor. Returns True if one was created."""
    global _monitors_full_until
    import time
    if m["telem_monitor_id"] or time.time() < _monitors_full_until or not telem.monitors():
        return False
    mon, paced = None, 1
    for f in BASE_FREQS:
        try:
            mon = telem.create_monitor(m["monitor_query"] or m["question"], m["id"], frequency=f)
            break
        except telem.TelemError as e:
            print("monitor create failed:", m["id"], f, str(e)[:120])
            if "project_limit" in str(e):
                _monitors_full_until = time.time() + 3600
                return False
    if not mon:
        try:  # last resort: Telem's hourly schedule, not paced by us
            mon, paced = telem.create_monitor(m["monitor_query"] or m["question"], m["id"]), 0
        except telem.TelemError as e:  # the tile still works without a monitor
            print("monitor create failed:", m["id"], str(e)[:120])
            return False
    followed = db.one("SELECT COUNT(*) n FROM board_items WHERE metric_id=?", (m["id"],))["n"]
    start = PACE_START if followed else PACE_QUIET_START
    db.run("UPDATE metrics SET telem_monitor_id=?, paced=?, check_interval_s=?, next_tick_at=?, last_tick_at=? WHERE id=?",
           (mon.get("id"), paced, start if paced else None, _in(start) if paced else None, db.now(), m["id"]))
    return True


def pace(create_max=4, tick_max=3):
    """One pacing step, run once a minute. Creates missing monitors a few at a time, then ticks the paced monitors
    that are due. A metric that changed since its last tick is checked twice as often (down to 15 minutes);
    a quiet one is checked less often (up to once a day)."""
    out = {"created": 0, "ticked": 0}
    if not telem.monitors():
        return out
    for m in db.q("SELECT * FROM metrics WHERE telem_monitor_id IS NULL ORDER BY id LIMIT ?", (create_max,)):
        out["created"] += 1 if ensure_monitor(m) else 0
    for m in db.q("SELECT * FROM metrics WHERE paced=1 AND telem_monitor_id IS NOT NULL AND next_tick_at<=? ORDER BY next_tick_at LIMIT ?",
                  (db.now(), tick_max)):
        moved = db.one("SELECT COUNT(*) n FROM changes WHERE metric_id=? AND at>?", (m["id"], m["last_tick_at"] or ""))["n"]
        step = m["check_interval_s"] or PACE_START
        step = max(PACE_MIN, step // 2) if moved else min(PACE_MAX, int(step * 1.5))
        try:
            telem.tick(m["telem_monitor_id"], m["id"])
            out["ticked"] += 1
        except telem.TelemError as e:
            print("tick failed:", m["id"], str(e)[:120])
        db.run("UPDATE metrics SET check_interval_s=?, next_tick_at=?, last_tick_at=? WHERE id=?", (step, _in(step), db.now(), m["id"]))
    return out


def run_now(mid):
    if publication.pending(mid):
        return {"value": None, "changed": False, "found": False} | publication.status(mid)
    m = metric(mid)
    if m["kind"] == "direct":
        ex = resolve_direct(m, fresh=True)
        ex = None if ex and jump_held(m, ex) else ex
        changed = record_direct(m, ex, "run_now") if ex else False
        # A read whose value is the one already on record found the number again: nothing is written (the review asks for
        # dated evidence newer than the record before it writes), but it is not a failed read and must not send for a repair.
        prev = None if ex else latest_obs(mid)
        same = bool(prev and m.get("_read") is not None and prev["value"] == m["_read"])
        out = {"value": ex["value"] if ex else None, "changed": changed, "found": bool(ex) or same}
    else:
        new_ids = upsert_entries(m, find_entries(m), "run_now")
        record_count_obs(mid, "run_now")
        out = {"value": count_value(mid), "new_entries": new_ids, "changed": bool(new_ids), "found": True}
    db.run("UPDATE metrics SET refreshes=refreshes+1, last_checked_at=? WHERE id=?", (db.now(), mid))
    return out


def _days_since(iso, now):
    try:
        return (now - datetime.strptime((iso or "")[:19].rstrip("Z"), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)).total_seconds() / 86400
    except ValueError:
        return None


def read_pace(now=None):
    """How many days to leave between reads of each searched number: {id: days}. A number is read daily while it keeps
    moving or while people are looking at it; one whose value has sat still is read less often, down to weekly. A number
    that varies from day to day (headcount, open roles) is also read daily for its first two weeks, because those reads
    are its history; one that holds until an event (a round, a price change) is paced by how long its value has held.
    The number's own plan (weekly, monthly) is never undercut. Reading costs search credits; a value that has not moved
    in two months rarely moves tomorrow."""
    now = now or datetime.now(timezone.utc)
    week = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    moved = {r["metric_id"]: r["at"] for r in db.q("SELECT metric_id, MAX(at) at FROM changes WHERE COALESCE(status,'accepted')='accepted' GROUP BY metric_id")}
    views = {r["metric_id"]: r["n"] for r in db.q("SELECT metric_id, SUM(n) n FROM views WHERE day>=? GROUP BY metric_id", (week,))}
    followed = {r["metric_id"] for r in db.q("SELECT DISTINCT metric_id FROM board_items WHERE user LIKE '%@%' AND user NOT LIKE '%@tally'")}
    held, last = {}, {}  # the date each number's present value was first seen
    for o in db.q("SELECT metric_id, value, as_of FROM observations WHERE seeded=0 AND value IS NOT NULL ORDER BY metric_id, as_of, id"):
        if last.get(o["metric_id"]) != o["value"]:
            last[o["metric_id"]], held[o["metric_id"]] = o["value"], o["as_of"]
    hot = {r["subject"] for r in db.q("SELECT subject FROM interest WHERE base>0 AND week>=base*1.5")}  # read about half again as much as usual this week
    out = {}
    for m in db.q("SELECT id, title, company, created_at, update_json, read_failures FROM metrics WHERE COALESCE(skill,'') NOT LIKE 'free|%'"):
        age, steps = _days_since(m["created_at"], now), stepped(m)
        if steps:  # its value is dated by the event that set it
            still = _days_since(held.get(m["id"]), now)
            still = 0 if still is None else still
        else:  # days since Tally last saw it move, or since it was added
            still = min(x for x in (_days_since(moved.get(m["id"]), now), age, 9999) if x is not None)
        days = 1 if still < 7 else 2 if still < 21 else 4 if still < 60 else 7
        seen = views.get(m["id"], 0)
        if (not steps and age is not None and age < MIN_DAYS) or m["id"] in followed or seen >= 5 or (m.get("company") or m["title"].split(" · ")[0]).strip() in hot:
            days = 1
        elif seen:
            days = min(days, 2)
        out[m["id"]] = max(days, {"week": 7, "month": 30}.get(update_plan(m).get("every"), 1))
    return out


def searched_due(older_than_hours=22):
    """The numbers found by search, longest-unread first, each with whether its next read is due: (metric row, due).
    It walks every one of them because each number's pace (see read_pace) is kept on it as it goes."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=older_than_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pace_now = read_pace(now)
    for m in db.q("SELECT id, title, source_url, last_checked_at, check_interval_s FROM metrics WHERE COALESCE(skill,'') NOT LIKE 'free|%' AND (telem_monitor_id IS NULL OR ?) "
                  "ORDER BY last_checked_at", (0 if telem.monitors() else 1,)):  # with no monitoring service every number is read here
        if publication.pending(m["id"]):
            continue
        if m["source_url"] and not telem.may_read(m["source_url"]):
            continue  # its source is one Tally does not read (a database, or a site that asks crawlers to stay out): it waits to be re-sourced (lifecycle.resource_due), and is not marked as failing
        days = pace_now.get(m["id"], 1)
        if m["check_interval_s"] != days * 86400:  # kept on the number, so its card can tell a read that is late from one that is on schedule
            db.run("UPDATE metrics SET check_interval_s=? WHERE id=?", (days * 86400, m["id"]))
        waited = _days_since(m["last_checked_at"], now)
        yield m, not (waited is not None and (m["last_checked_at"] >= cutoff or waited < days - 0.1))


def read_searched(m):
    """One scheduled read of a searched number: "read", "failed" (its source could not be read; it is not retried every
    round) or "waiting" (a batch read with no worker to answer it: the number stays due and nothing is held against it)."""
    try:
        out = run_now(m["id"])
        # A read that finds nothing, or finds a jump no second source backs, counts as a failure; enough of them in a row send for the agent.
        db.run("UPDATE metrics SET read_failures=? WHERE id=?", (0 if out.get("found") else (metric(m["id"]).get("read_failures") or 0) + 1, m["id"]))
        return "read"
    except llm.Unavailable:
        return "waiting"
    except Exception as e:  # one unreadable source must not stop the round, nor be retried every five minutes
        print("daily read failed:", m["id"], m["title"], type(e).__name__, str(e)[:120])
        db.run("UPDATE metrics SET last_checked_at=?, read_failures=COALESCE(read_failures,0)+1 WHERE id=?", (db.now(), m["id"]))
        return "failed"


def refresh_searched(limit=2, older_than_hours=22):
    """Read again the numbers that are found by search, each at its own pace (see read_pace): daily at most, weekly at
    least unless its plan says monthly. Without this they keep one value for ever and never grow a history. A few per
    round, longest-unread first."""
    n = 0
    for m, due in searched_due(older_than_hours):
        if due and n < limit and read_searched(m) == "read":
            n += 1
    return n


# Numbers that are one fixed fact inside a series kept elsewhere: their pages lead to the series instead of standing alone.
FOLDED = "COALESCE(skill,'') LIKE 'free|yc|batches|%'"


MIN_DAYS = 14  # a number is shown up front once its readings span two weeks: before that there is no chart worth opening


def charted_ids():
    """Ids of the numbers whose history spans at least MIN_DAYS (from their sources' records or from Tally's own readings)."""
    return {r["metric_id"] for r in db.q("SELECT metric_id FROM observations WHERE seeded=0 AND value IS NOT NULL GROUP BY metric_id "
                                         "HAVING julianday(MAX(as_of)) - julianday(MIN(as_of)) >= ?", (MIN_DAYS,))}


def retire(mid, to_path):
    """Take a number out of the record for good, leaving its address pointing at `to_path`."""
    m = metric(mid)
    if not m or publication.pending(mid):
        return False
    db.run("INSERT OR REPLACE INTO gone(id,title,to_path,at) VALUES(?,?,?,?)", (mid, m["title"], to_path, db.now()))
    for t in ("observations", "entries", "changes", "board_items", "recipes", "views", "feedback", "telem_calls"):
        db.run(f"DELETE FROM {t} WHERE metric_id=?", (mid,))
    db.run("DELETE FROM metrics WHERE id=?", (mid,))
    return True


def folded_into(m):
    """The number whose history already contains this one (a single YC batch -> 'YC · batch size'), or None."""
    if (m.get("skill") or "").startswith("free|yc|batches|"):
        return db.one("SELECT * FROM metrics WHERE skill='free|yc|series|batches'")
    return None


def _num(x):
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, dict):
        for k in ("value", "new_value", "number"):
            if k in x:
                return _num(x[k])
        return None
    if isinstance(x, str):
        s = x.replace(",", "").replace("$", "").strip()
        mm = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*([kKmMbB]?)", s)
        if mm:
            return float(mm.group(1)) * {"": 1, "k": 1e3, "m": 1e6, "b": 1e9}[mm.group(2).lower()]
    return None


def _text(x):
    if x is None or x == "" or x == {}:
        return None
    if isinstance(x, dict):
        for k in ("value", "status", "name", "title", "summary"):
            if x.get(k) not in (None, ""):
                return str(x[k])
        return json.dumps(x)[:200]
    return str(x)[:200]


def _url(x):
    if isinstance(x, dict):
        for k in ("url", "source_url", "page_url"):
            if isinstance(x.get(k), str):
                return x[k]
        for v in x.values():
            u = _url(v)
            if u:
                return u
    if isinstance(x, list):
        for v in x:
            u = _url(v)
            if u:
                return u
    return None


def _at(x):
    """Telem timestamps -> the same UTC format the rest of the app stores."""
    try:
        return datetime.fromisoformat(x.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (AttributeError, ValueError):
        return db.now()


def sync_metric(m):
    """Page through the Telem monitor's change feed from the stored cursor.
    value_changed -> observation on a direct metric. entity_added -> ledger entry on a count metric
    (only entities the monitor's agent qualified, deduped by URL and by title). run -> last checked."""
    if publication.pending(m["id"]):
        return 0
    mid, cursor, added = m["id"], m["monitor_cursor"] or 0, 0
    # A curated or skill-backed number, and any sum/avg/max, is never taken from the monitor's own reading:
    # the monitor only says "something moved", and the stored recipe is run again to get the value.
    # All direct monitors are wake-ups: even legacy monitors must rerun verified extraction.
    verify = m["kind"] == "direct" or bool(m.get("paced")) and (bool(m.get("curated") or m.get("skill")) or (m["kind"] != "direct" and (m.get("reducer") or "count") != "count"))
    rerun = False
    # A paced monitor's first run lists everything it can see. That is its baseline, not news: skip it.
    baseline, saw_run = bool(m.get("paced")) and not m.get("baselined"), False
    for _ in range(20):
        data = telem.monitor_changes(m["telem_monitor_id"], cursor, mid)
        for c in data.get("changes") or []:
            if cursor and (c.get("seq") or 0) <= cursor:
                continue  # dedupe by seq
            kind, at = c.get("kind"), _at(c.get("at"))
            name = ((c.get("subject") or {}).get("name") or "").strip()
            after, before = c.get("after"), c.get("before")
            if kind == "run":
                saw_run = True
                db.run("UPDATE metrics SET last_checked_at=? WHERE id=? AND (last_checked_at IS NULL OR last_checked_at<?)", (at, mid, at))
            elif baseline:
                continue
            elif verify and kind in ("value_changed", "entity_added"):
                rerun = True
            elif kind == "value_changed":
                v = _num(after)
                if m["kind"] == "direct" and v is not None:
                    db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded) VALUES(?,?,?,?,?,0)",
                           (mid, v, at, _url(after), "monitor"))
                add_change(mid, _text(before), _text(after), "monitor", kind, note=name, url=_url(after), at=at)
                added += 1
            elif kind == "entity_added" and m["kind"] == "count" and name:
                if not isinstance(after, dict) or after.get("status") != "qualified":
                    continue
                u = _url(after)
                if not u:
                    continue  # never add an entry on the name alone
                key = norm_url(u)
                row = db.one("SELECT id, held_out FROM entries WHERE metric_id=? AND (key=? OR lower(title)=?)", (mid, key, name.lower()))
                if row and not row["held_out"]:
                    continue
                n = count_value(mid)
                if row:
                    db.run("UPDATE entries SET held_out=0, seeded=0, first_seen_at=?, found_via='monitor' WHERE id=?", (at, row["id"]))
                    eid = row["id"]
                else:
                    eid, _ = db.run("INSERT INTO entries(metric_id,key,title,url,first_seen_at,seeded,held_out,found_via) VALUES(?,?,?,?,?,0,0,'monitor')",
                                    (mid, key, name, u, at))
                add_change(mid, n, n + 1, "monitor", kind, note=name, entry_id=eid, url=u, at=at)
                added += 1
        nxt = data.get("next_cursor", cursor)
        done = nxt == data.get("watermark") or nxt == cursor or not data.get("changes")
        cursor = nxt
        if done:
            break
    db.run("UPDATE metrics SET monitor_cursor=? WHERE id=?", (cursor, mid))
    if baseline and saw_run:
        db.run("UPDATE metrics SET baselined=1 WHERE id=?", (mid,))
    if rerun:
        try:
            if m["kind"] == "direct":
                ex = resolve_direct(m, fresh=True)
                added += 1 if ex and not jump_held(m, ex) and record_direct(m, ex, "monitor") else 0
            else:
                added += len(upsert_entries(m, find_entries(m), "monitor") or [])
                record_count_obs(mid, "monitor")
            db.run("UPDATE metrics SET refreshes=refreshes+1, last_checked_at=? WHERE id=?", (db.now(), mid))
        except Exception as e:  # a failed re-run must not stop the sync of the other metrics
            print("recipe re-run failed:", mid, str(e)[:120])
    elif added and m["kind"] == "count":
        record_count_obs(mid, "monitor")
    return added


YC_NAMES = ("yc", "y combinator", "ycombinator")


def pack_templates(pack="company", view=None, only=None):
    ts = [t for t in json.load(open(os.path.join(os.path.dirname(__file__), "templates.json"))) if t.get("pack", "company") == pack]
    if only:
        ts = [t for t in ts if t["id"] in only]
    elif view:
        ts = [t for t in ts if t.get("view") in (None, view)]
    return ts


def add_pack(user, company, can_create=True, pack="company", view=None, only=None, phrase=None):
    """Every curated recipe of one pack for one subject (a company, an accelerator, a sector, an investor):
    reuse what the catalog has, create the rest. Returns (metrics, created, skipped)."""
    from concurrent.futures import ThreadPoolExecutor
    company = " ".join(company.split())[:60]
    if company.islower():
        company = company.title()
    if pack == "accelerator" and company.lower() in YC_NAMES:  # YC is read exactly from its open directory: use those numbers
        ms = db.q("SELECT * FROM metrics WHERE curated=1 AND skill='yc_directory' ORDER BY id")
        have = {m["title"].lower() for m in ms}
        ms += [m for m in db.q("SELECT * FROM metrics WHERE skill LIKE 'free|yc|batches|%' ORDER BY id LIMIT 4") + db.q("SELECT * FROM metrics WHERE skill LIKE 'free|yc|tags|%' ORDER BY id LIMIT 3")
               if m["title"].lower() not in have]
        for m in ms:
            follow(user, m["id"])
        return ms, 0, 0
    today = datetime.now(timezone.utc)
    fill = {"company": company, "phrase": phrase or company, "month": today.strftime("%B %Y"), "mon": today.strftime("%b %Y"),
            "qstart": datetime.strptime(period_span("quarter")[0], "%Y-%m-%d").strftime("%B %-d, %Y")}

    def one(t):
        tid = t["id"]  # a per-month recipe is one lasting number: its month moves on by itself (roll_periods)
        q = t["question"].format(**fill)
        row = db.one("SELECT id FROM metrics WHERE template_id=? AND lower(company)=?", (tid, company.lower()))
        mid = row["id"] if row else (match_metric(q) if can_create else None)  # a free account takes what the pack already has: instant, no model call
        if mid:
            follow(user, mid)
            return metric(mid), False
        if not can_create:
            return None, False
        try:
            m, _ = create_metric(user, q, {"title": t["title"].format(**fill), "kind": t["kind"], "unit": t["unit"], "reducer": t.get("reducer"), "field": t.get("field"),
                                           "skill": t["skill"], "template_id": tid, "company": company, "curated": 1,
                                           "no_monitor": True}, skip_match=True)
            if t.get("period"):
                db.run("UPDATE metrics SET period=?, period_at=? WHERE id=?", (t["period"], period_span(t["period"])[0], m["id"]))
            return metric(m["id"]), True
        except Exception as e:  # one failed tile must not lose the pack
            print("pack tile failed:", t["id"], e)
            return None, False

    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(one, pack_templates(pack, view, only)))
    ms = [m for m, _ in res if m]
    if pack == "company" and not only:  # numbers read from free public sources about the same name come along: stars, downloads
        for m in db.q("SELECT * FROM metrics WHERE skill LIKE 'free|%' AND lower(company)=?", (company.lower(),)):
            if m["id"] not in {x["id"] for x in ms}:
                follow(user, m["id"])
                ms.append(m)
    return ms, sum(1 for _, c in res if c), sum(1 for m, _ in res if not m)


def create_free(title, question, unit, spec, company, template_id):
    """A number read from a free public API. Reuses a metric with the same source or the same title. Returns (id, created)."""
    row = db.one("SELECT id FROM metrics WHERE skill=?", (spec,)) or db.one("SELECT id FROM metrics WHERE lower(title)=?", (title.lower(),))
    if row:
        db.run("UPDATE metrics SET skill=?, curated=1, kind='direct', company=COALESCE(company,?), template_id=COALESCE(template_id,?) WHERE id=?", (spec, company, template_id, row["id"]))
        return row["id"], False
    ex = free_sources.read(spec)
    if not ex:
        return None, False
    mid, _ = db.run("INSERT INTO metrics(question,title,kind,unit,source_url,search_query,monitor_query,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (question, title, "direct", unit, ex["evidence_url"], question, question, "system", db.now()))
    db.run("UPDATE metrics SET curated=1, skill=?, company=?, template_id=?, last_checked_at=? WHERE id=?", (spec, company, template_id, db.now(), mid))
    record_direct(metric(mid), ex, "run_now")
    return mid, True


def derived_market_cap(company, price, day, url, quote):
    """A listed company's market value on a day, worked out from a closing price a dated page states and the shares it last
    reported outstanding. Written as an approximate point of "<Company> · market capitalization", with the working in its note."""
    sh = db.one("SELECT id FROM metrics WHERE lower(title)=?", (f"{company} · shares outstanding".lower(),))
    last = db.one("SELECT value, as_of FROM observations WHERE metric_id=? AND value IS NOT NULL AND seeded=0 ORDER BY as_of DESC, id DESC LIMIT 1", (sh["id"],)) if sh else None
    if not last or not last["value"] or price <= 0:
        return "market value: no shares outstanding on record"
    title, value = f"{company} · market capitalization", price * last["value"]
    m = db.one("SELECT * FROM metrics WHERE lower(title)=?", (title.lower(),))
    if not m:
        q = f"What is {company}'s market capitalization?"
        mid, _ = db.run("INSERT INTO metrics(question,title,kind,unit,source_url,search_query,monitor_query,created_by,created_at,last_checked_at,recipe_version,company,curated) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,1)",
                        (q, title, "direct", "USD", url, q, q, "tally", db.now(), db.now(), company))
        m = metric(mid)
    if db.one("SELECT 1 x FROM observations WHERE metric_id=? AND substr(as_of,1,10)=?", (m["id"], day)):
        return f"market value: {day} already on record"
    note = f"Worked out: closing price ${price:,.2f} x {last['value']:,.0f} shares outstanding (as last reported to the SEC). The page says: {quote}"
    db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded,quote,recipe_version,collected_at,label) VALUES(?,?,?,?,?,0,?,?,?,?)",
           (m["id"], value, day + "T00:00:00Z", url, "source_history", note[:300], m.get("recipe_version") or 1, db.now(), APPROX))
    return f"market value: {value:,.0f} written to number {m['id']}"


def backfill_free(m):
    """Fill a free-source number's past from the source's own records. Safe to run again: it replaces only its own points."""
    pts = free_sources.history(m["skill"])
    if not pts:
        return 0
    live = latest_obs(m["id"])
    db.run("DELETE FROM observations WHERE metric_id=? AND origin='source_history'", (m["id"],))
    n = 0
    for d, v, url, note in pts:
        at = d + "T00:00:00Z"
        if live and live["origin"] != "source_history" and at >= (live["as_of"] or "")[:10] + "T00:00:00Z":
            continue  # never write history on top of, or after, what was observed live
        db.run("INSERT INTO observations(metric_id,value,as_of,evidence_url,origin,seeded,quote) VALUES(?,?,?,?,?,0,?)", (m["id"], v, at, url, "source_history", note))
        n += 1
    return n


def series(mid, upto=None):
    """Every real reading of a number, oldest first: [{at, value, origin, url}]. Simulated points are never included."""
    if publication.pending(mid):
        return []  # publication only: raw observations remain available for audit
    rows = db.q("SELECT as_of, value, origin, evidence_url, recipe_version, quote, label FROM observations WHERE metric_id=? AND value IS NOT NULL AND seeded=0 ORDER BY as_of, id", (mid,))
    once = {}  # the same value for the same date, written again by a later read or a new recipe version, is one point: the newest stands
    for r in rows:
        once[(r["as_of"], r["value"])] = r
    rows = [r for r in rows if once[(r["as_of"], r["value"])] is r]
    meta = db.one("SELECT period, title FROM metrics WHERE id=?", (mid,)) or {}
    per = meta.get("period")
    if reported_by_period(meta):  # a quarter's total read again every day is still one quarter: keep each value once
        kept = []
        for r in rows:
            if not kept or r["value"] != kept[-1]["value"]:
                kept.append(r)
        rows = kept
    if per:  # one point per period: the last reading inside it. Within a single period, the daily readings are shown instead.
        last = {}
        for r in rows:
            last[period_span(per, r["as_of"])[0]] = r
        if len(last) >= 2:
            rows = [last[k] for k in sorted(last)]
    return [{"at": r["as_of"], "value": r["value"], "origin": r["origin"], "url": r["evidence_url"], "version": r["recipe_version"], "note": r["quote"], "label": r.get("label")} for r in rows if not upto or r["as_of"] <= upto]


def clean_label(text, page=None):
    """A point's event label as it may be stored: a few plain words, or None. When the page it was read from is given,
    at least half of the label's words must be on that page: a label is a name the source uses, not a description of ours."""
    t = re.sub(r"\s+", " ", str(text or "")).strip(" .\"'")[:60]
    if len(t) < 3:
        return None
    if page is not None:
        words = [w for w in re.findall(r"[a-z0-9]+", t.lower()) if len(w) >= 2]
        low = page.lower()
        if not words or sum(1 for w in words if w in low) * 2 < len(words):
            return None
    return t


def value_on(m, pts, day):
    """What the record says a number was on a given day (YYYY-MM-DD), without filling anything in: the last point on or
    before that day, with how that point relates to the day asked about. pts is the number's series, oldest first."""
    if publication.pending(m["id"]):
        return {"date": day, "value": None, "why": publication.LABEL + ": original readings are retained for review."} | publication.status(m["id"])
    if not pts:
        return {"date": day, "value": None, "why": "This number has no value yet."}
    before = [p for p in pts if p["at"][:10] <= day]
    if not before:
        return {"date": day, "value": None, "why": f"The record of this number starts on {pts[0]['at'][:10]}."}
    p = before[-1]
    first = p
    for q in reversed(before):  # the day this value was first recorded
        if q["value"] != p["value"]:
            break
        first = q
    after = next((q for q in pts if q["at"][:10] > day and q["value"] != p["value"]), None)
    gap = (datetime.strptime(day, "%Y-%m-%d") - datetime.strptime(p["at"][:10], "%Y-%m-%d")).days
    if reported_by_period(m):
        how = f"The latest period reported by then ended on {first['at'][:10]}."
    elif stepped(m):
        how = f"The value set on {first['at'][:10]} still held." if after or gap == 0 else f"The value set on {first['at'][:10]} is the latest on record."
    else:
        how = "Recorded on that day." if gap == 0 else f"The nearest earlier reading, from {p['at'][:10]} ({gap} day{'s' if gap != 1 else ''} before). Nothing is filled in between readings."
    return {"date": day, "value": p["value"], "recorded_on": p["at"][:10], "since": first["at"][:10], "days_before": gap, "how": how, "label": first.get("label") or p.get("label"),
            "source": first.get("url") or p.get("url") or (m.get("source_url") if p["origin"] != "source_history" else None),
            "next_change": {"date": after["at"][:10], "value": after["value"]} if after else None}


def refresh_free(limit=3, older_than_hours=20, sec=False):
    """Re-read the free numbers that have not been read today, a few at a time (GitHub allows 60 unauthenticated calls an hour).
    Figures filed with the SEC change once a quarter: they have their own, larger, weekly round (refresh_sec), so the thousands
    of them never crowd out the daily ones."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=older_than_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = 0
    slow = "(skill LIKE 'free|sec|%' OR skill LIKE 'free|wb|%' OR skill LIKE 'free|crates|%' OR " + " OR ".join(f"skill LIKE 'free|{s}|%'" for s in free_sources.MACRO) + ")"  # filed or published weekly, monthly, quarterly or yearly; crates.io's figure is a whole week
    which = slow if sec else f"skill LIKE 'free|%' AND NOT {slow}"
    for m in db.q(f"SELECT * FROM metrics WHERE {which} AND (last_checked_at IS NULL OR last_checked_at<?) ORDER BY last_checked_at LIMIT ?", (cutoff, limit)):
        ex = free_sources.read(m["skill"])
        if ex:
            record_direct(m, ex, "monitor")
            n += 1
        db.run("UPDATE metrics SET last_checked_at=? WHERE id=?", (db.now(), m["id"]))
    return n


def refresh_sec(limit=25):
    """The weekly round of figures that are filed or published weekly or less often (SEC, the US agencies, World Bank, crates.io weeks): 25 every five minutes is 50,000 a week, a request or two each, well inside the SEC's limit."""
    return refresh_free(limit, 24 * 7, sec=True)


def sync_all():
    out = {"metrics": 0, "changes": 0, "errors": []}
    if not telem.monitors():
        return out
    for m in db.q("SELECT * FROM metrics WHERE telem_monitor_id IS NOT NULL"):
        try:
            out["changes"] += sync_metric(m)
            out["metrics"] += 1
        except telem.TelemError as e:
            out["errors"].append(str(e)[:160])
    return out


def reject_change(user, cid):
    """A follower says this was not a real change. It is hidden for everyone, and a falsely added entry stops counting."""
    c = db.one("SELECT * FROM changes WHERE id=?", (cid,))
    if not c:
        return None
    db.run("UPDATE changes SET status='rejected', reason=? WHERE id=?", ("flagged 'not a change' by a follower", cid))
    db.run("INSERT INTO feedback(metric_id,change_id,user,action,at) VALUES(?,?,?,?,?)", (c["metric_id"], cid, user, "not_a_change", db.now()))
    if c["entry_id"] and c["kind"] == "entity_added":
        db.run("UPDATE entries SET held_out=1, gone_at=? WHERE id=?", (db.now(), c["entry_id"]))
        record_count_obs(c["metric_id"], "feedback")
    return c["metric_id"]


def feedback(user, mid, action):
    if publication.pending(mid) and action == "wrong_source":
        return {"resolved": False} | publication.status(mid)
    m = metric(mid)
    if action != "mute":
        db.run("INSERT INTO feedback(metric_id,change_id,user,action,at) VALUES(?,?,?,?,?)", (mid, None, user, action, db.now()))
    if action == "mute":
        cur = db.one("SELECT muted FROM board_items WHERE user=? AND metric_id=?", (user, mid))
        db.run("UPDATE board_items SET muted=? WHERE user=? AND metric_id=?", (0 if cur and cur["muted"] else 1, user, mid))
        return {"muted": not (cur and cur["muted"])}
    if action == "wrong_source" and m["kind"] == "direct":
        old = m["source_url"]
        ex = resolve_direct(m, exclude_domain=domain(old))
        if ex:
            db.run("UPDATE metrics SET source_url=? WHERE id=?", (ex["evidence_url"], mid))
            record_direct(m, ex, "run_now")
            add_change(mid, old, ex["evidence_url"], "feedback", "source_changed", note="Source re-resolved after 'wrong source'")
        return {"resolved": bool(ex), "source_url": ex["evidence_url"] if ex else old}
    return {"ok": False}
