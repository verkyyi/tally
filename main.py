"""Tally API. Run: ./run.sh  (uvicorn main:app --host 127.0.0.1 --port 8000)

Access tiers
  anonymous  the curated catalog is the product and it is open: every number live, with its history, source and recipe;
             rankings, boards per company or sector, comparisons, embeds
  free       Google sign-in; follow numbers, create one new number a day, try three recipe improvements a day
  pro        paid through Stripe; twenty of each a day, Check now on any number, faster checks, alerts
"""
import env  # noqa: F401  loads .env first
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response as RawResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import core
import coverage
import db
import publication
import taxonomy
import telem
import public_pages as pp
import free_sources
import brand
import logos
import recipes
import interest
import cards
import popular
import lifecycle
import demand
import alerts
import growth
import i18n
import llm
import batchread
from starlette.concurrency import run_in_threadpool

HERE = os.path.dirname(__file__)
app = FastAPI(title="Tally")
RENDERS = int(os.environ.get("TALLY_RENDERS", "6"))


@app.on_event("startup")
async def _few_at_a_time():
    """A page is built in a worker thread and holds tens of megabytes while it is. The default lets forty be built at once,
    which a crawler's burst turned into more memory than the machine has (2026-11-21). The rest wait their turn, which costs nothing."""
    import anyio
    anyio.to_thread.current_default_thread_limiter().total_tokens = RENDERS
    db.start_batching()  # visit counts go to memory and are written every two seconds (db.count)
db.init()
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")

# ---------- how many people come, and from where: one counter per day, page group and referring site ----------
# Nothing about the visitor is stored: no IP address, no cookie, no user agent. Crawlers are counted under their own name.
# (tally_seen, set further down, is the same constant for everyone and plays no part in counting.)
import re as _re
from urllib.parse import urlsplit as _urlsplit
_BOT = _re.compile(r"(oai-searchbot|chatgpt-user|gptbot|claude-searchbot|claude-user|claudebot|anthropic-ai|perplexity-user|perplexitybot|mistralai-user|cohere-ai|"
                   r"meta-externalagent|duckassistbot|amazonbot|bytespider|google-extended|googleother|googlebot|bingbot|duckduckbot|yandex|baiduspider|slurp|applebot|"
                   r"facebookexternalhit|twitterbot|linkedinbot|slackbot|discordbot|ccbot|ahrefs|semrush|[a-z0-9_-]*bot\b|crawl|spider|curl|python|httpx|node-fetch|undici|axios|"
                   r"playwright|headless|uptime|monitor)", _re.I)
_VAGUE = {"crawl", "spider", "bot", "python", "monitor", "uptime"}
_NAMED = (_re.compile(r"compatible;\s*([a-z][a-z0-9_.-]{2,30})[/ ;)]", _re.I), _re.compile(r"^([a-z][a-z0-9_.-]{2,30})[/ ;)]", _re.I))


def _bot(ua):
    """Which crawler this is, or None for a person. A match on a general word ("crawl", "bot") is replaced by the name the crawler gives itself."""
    m = _BOT.search(ua or "")
    if not m:
        return None
    name = m.group(1).lower()
    if name in _VAGUE:
        own = next((x.group(1).lower() for x in (r.search(ua) for r in _NAMED) if x and x.group(1).lower() != "mozilla"), None)
        name = own or name
    return name
def _browserless(headers):
    """"unnamed-scraper" when a request says it is a browser but lacks what every current browser sends with a page it opens:
    the reader's languages, and the Sec-Fetch-Mode header (Chrome 76, Firefox 90, Safari 16.4 and later). Scripts that copy a browser's
    user agent rarely copy these, and they were most of the "visitors" on days like 2026-11-23 (31,000 against 135 from Google)."""
    if not headers.get("accept-language") or not headers.get("sec-fetch-mode"):
        return "unnamed-scraper"
    return None


# Answer engines: the crawlers that read pages for an assistant's index or on a person's behalf, and the sites their links arrive from.
AI_AGENTS = ("oai-searchbot", "chatgpt-user", "gptbot", "claude-searchbot", "claude-user", "claudebot", "anthropic-ai", "perplexity-user", "perplexitybot",
             "mistralai-user", "cohere-ai", "meta-externalagent", "duckassistbot", "amazonbot", "bytespider")
AI_SITES = ("chatgpt.com", "chat.openai.com", "perplexity.ai", "claude.ai", "copilot.microsoft.com", "gemini.google.com", "you.com", "phind.com", "kagi.com")
_DATA = _re.compile(r"\.(json|md|csv)$|^/(llms\.txt|sitemap\.xml|robots\.txt)$|^/sitemaps/")
_GROUPS = ("/n/", "/c/", "/b/", "/top/")
# Distinct visitors per day: a salted fingerprint kept only in memory, so one person reloading is not ten people.
# The salt is random per process and the fingerprints are never written anywhere; only the day's count is stored.
import hashlib as _hashlib
_SALT, _seen = secrets.token_bytes(16), {"day": "", "ids": {}}  # today's visitors (a keyed hash) -> the site they came from, None once counted as reading on


@app.on_event("startup")
async def _limit_threads():
    """At most WORKERS pages are built at once (the default is forty). Each builds its own lists of rows: forty at once,
    under a crawl, on a 2 GB machine, was part of what took the app past its memory on 2026-11-29."""
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = int(os.environ.get("TALLY_WORKERS", "20"))


SHED_AT = int(os.environ.get("TALLY_SHED_AT", "60"))  # requests in hand at once, past which a stray deep page is turned away
_inflight = {"n": 0}
_KEEP = _re.compile(r"googlebot|google-inspectiontool|bingbot|applebot|duckduckbot", _re.I)


def _sheddable(request):
    """A request that may wait for a quieter minute: a deep page asked for with no referring page, by anyone but a search engine.
    On 2026-12-04 a crawl from 13,000 addresses in ten minutes (a browser's user agent, no referrer, one or two pages each) queued
    requests faster than one process builds them, until the watchdog's own check timed out and it restarted the app (03:38 UTC,
    and 12-03 18:20). People arriving from a link, search engines, the front page, the findings, robots and sitemaps always get through."""
    p = request.url.path
    if p in ("/", "/robots.txt", "/agents") or p.startswith(("/static/", "/sitemap", "/findings", "/api/", "/logo/")):
        return False
    # A person typing an address, opening a bookmark or a link from another app sends no referrer either, but the browser marks
    # a navigation the person started with Sec-Fetch-User: ?1, which a script driving a browser to an address does not get.
    if request.headers.get("sec-fetch-user") == "?1":
        return False
    if request.headers.get("referer") or _KEEP.search(request.headers.get("user-agent", "")):
        return False
    return not (request.client and request.client.host == "127.0.0.1" and not request.headers.get("x-forwarded-for"))


# What holds the site up when it slows. Twice on 2026-12-05 (04:40, 06:35) answers fell from ~1,300 a minute to ~150 for
# three minutes while the CPU was not full; the log said what was answered, not what was waiting. So: a request that takes
# over 3 seconds is logged (at most 20 a minute), and the first time 60 are in hand, at most every 10 minutes, every
# thread's top frames are written to the log.
_slow = {"min": 0, "n": 0, "snap": 0.0}


def _note_slow(path, took):
    m = int(time.time() // 60)
    if _slow["min"] != m:
        _slow.update(min=m, n=0)
    _slow["n"] += 1
    if _slow["n"] <= 20:
        print(f"slow request: {took:.1f}s {path[:120]} (in hand: {_inflight['n']})", flush=True)


def _busy_snapshot():
    if time.time() - _slow["snap"] < 600:
        return
    _slow["snap"] = time.time()
    import sys
    import traceback
    names = {t.ident: t.name for t in threading.enumerate()}
    out = [f"busy: {_inflight['n']} in hand, {len(names)} threads"]
    for ident, frame in sys._current_frames().items():
        stack = traceback.extract_stack(frame)[-4:]
        out.append(f"  [{names.get(ident, ident)}] " + " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(stack)))
    print("\n".join(out), flush=True)


# A distributed crawler, 2026-12-16: ~2,800 addresses in five minutes, about one page each, a current browser's user agent,
# Sec-Fetch-User: ?1, and a Referer of a page on this site that the address never loaded. It was ~42% of the bytes the site
# sent (and most of the day's "visitors"); per-address limits cannot see it. A person reaching a page from another page of
# this site has loaded that page first, and every page answer sets a first-party cookie (a constant: nothing about the
# reader is in it). So a page request that names this site as its Referer but carries no such cookie gets no page: it gets
# a few bytes that set the cookie and send it back to the same address. A browser follows (one round trip, once); a script
# that keeps no cookies goes round and gets nothing. Never affected: no Referer or another site's Referer (search engines,
# assistants' links, bookmarks), any crawler that names itself (_bot), static files and data addresses. Not counted as a visit.
# TALLY_REFERER_GATE=0 turns it off.
SEEN_COOKIE = "tally_seen"
_GATE_ON = os.environ.get("TALLY_REFERER_GATE", "1") != "0"
_OWN_HOSTS = {"tallycatalog.com", "www.tallycatalog.com", "tally.livepage.page"}
_NOT_PAGES = ("/static/", "/api/", "/logo/", "/badge/", "/sitemap", "/.well-known/", "/mcp", "/embed/", "/ops", "/track", "/robots.txt", "/llms.txt", "/feed.xml")


def _is_page(path):
    return not path.startswith(_NOT_PAGES) and "." not in path.rsplit("/", 1)[-1]


def _probe(ua):
    return ua.startswith("24haowan-probe/")  # our own checks name themselves "...-bot"; they must see the gate a browser sees


def _gated(request):
    """True for a page request with this site as its Referer from a client that has loaded no page here (no SEEN_COOKIE)."""
    if not _GATE_ON or request.method not in ("GET", "HEAD") or request.cookies.get(SEEN_COOKIE) or not _is_page(request.url.path):
        return False
    ref = (_urlsplit(request.headers.get("referer", "")).hostname or "").lower()
    if not ref or (ref not in _OWN_HOSTS and ref != (request.url.hostname or "").lower()):
        return False
    ua = request.headers.get("user-agent", "")
    return _probe(ua) or not _bot(ua)


def _seen_cookie(request, response):
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(SEEN_COOKIE, "1", max_age=365 * 86400, httponly=True, samesite="lax", secure=https)


@app.middleware("http")
async def count_visit(request: Request, call_next):
    if _gated(request):
        here = (request.scope.get("raw_path") or b"").decode("latin-1") or request.url.path  # relative: LangPrefix puts a /zh back
        q = request.url.query
        r = RawResponse(status_code=302, headers={"Location": here + ("?" + q if q else ""), "Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
        _seen_cookie(request, r)
        return r
    if _inflight["n"] >= SHED_AT and _sheddable(request):
        return PlainTextResponse("Busy, please retry in a minute.", status_code=503, headers={"Retry-After": "120", "Cache-Control": "no-store"})
    _inflight["n"] += 1
    if _inflight["n"] >= SHED_AT:
        _busy_snapshot()
    t0 = time.monotonic()
    try:
        response = await call_next(request)
    finally:
        _inflight["n"] -= 1
    took = time.monotonic() - t0
    if _GATE_ON and not request.cookies.get(SEEN_COOKIE) and response.status_code == 200 and _is_page(request.url.path) \
            and response.headers.get("content-type", "").startswith("text/html"):
        _seen_cookie(request, response)
    if took > 3:
        _note_slow(request.url.path, took)
    # Counting writes to the database. Done here, on the event loop, a write waiting for the lock (a long import, a backup)
    # held up every request on the site (2026-11-29: a minute of timeouts during an import). It runs on a worker thread,
    # and a count that cannot get the lock within a second is dropped: a visit count is not worth a page.
    if db._batch["on"]:
        _count_visit(request, response.status_code)  # only memory now (db.count): no need to queue for one of the page threads
    else:
        await run_in_threadpool(_count_visit, request, response.status_code)
    return response


def _count_visit(request, status):
    try:
        path = request.url.path
        code = request.scope.get("tally_lang")  # /zh/top is counted as /zh/top, its group as /zh + the English page's group
        if request.method == "GET" and status == 200 and _DATA.search(path):
            bot = _bot(request.headers.get("user-agent", ""))  # which crawler or agent read a data address; people are not counted here
            if bot:
                db.count("INSERT INTO visits(day,path,ref,n) VALUES(?,?,?,1) ON CONFLICT(day,path,ref) DO UPDATE SET n=n+1",
                       (db.now()[:10], "*data" if path.endswith((".json", ".md", ".csv")) else "*" + path[1:], "bot:" + bot))
                if growth.counts_as_landing("bot:" + bot):
                    growth.land(db.now()[:10], path, "bot:" + bot)
        elif request.method == "GET" and status == 200 and not path.startswith(("/api/", "/static/")) and "." not in path.rsplit("/", 1)[-1]:
            group = "/n" if path.startswith("/c/") and path.count("/") == 3 else next((g.rstrip("/") for g in _GROUPS if path.startswith(g)), path)  # /c/<subject>/<number> is a number's page
            if code:
                group, path = f"/{code}{group}".rstrip("/") or "/", request.scope.get("tally_path") or path
            ua = request.headers.get("user-agent", "")
            bot = _bot(ua)
            if not bot:
                bot = _browserless(request.headers)
            if not bot and path.startswith("/compare") and not request.headers.get("referer"):
                bot = "unnamed-scraper"  # /compare is reached only from a page of this site; with no referring page it is a script walking id pairs (15,000 a day from 12,000 addresses on 2026-11-23)
            host = (_urlsplit(request.headers.get("referer", "")).hostname or "").lower()
            if not host:  # assistants often send no referring page and tag the link instead (utm_source=chatgpt.com)
                tag = _re.sub(r"[^a-z0-9.-]", "", (request.query_params.get("utm_source") or "").lower())[:40]
                host = tag if "." in tag else ""
            ref = ("bot:" + bot) if bot else ("" if host in ("", "tallycatalog.com", "www.tallycatalog.com", "127.0.0.1", "localhost") else host[:60])
            day = db.now()[:10]
            db.count("INSERT INTO visits(day,path,ref,n) VALUES(?,?,?,1) ON CONFLICT(day,path,ref) DO UPDATE SET n=n+1", (day, group[:60], ref))
            if growth.counts_as_landing(ref) and not path.startswith("/compare"):  # the exact page, for arrivals from elsewhere and for assistants
                growth.land(day, path, ref)
            if not bot:
                ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
                fp = _hashlib.blake2b((ip + "|" + ua).encode(), key=_SALT, digest_size=8).digest()
                if _seen["day"] != day:
                    _seen["day"], _seen["ids"] = day, {}
                if fp not in _seen["ids"]:
                    _seen["ids"][fp] = ref
                    db.count("INSERT INTO visits(day,path,ref,n) VALUES(?,?,?,1) ON CONFLICT(day,path,ref) DO UPDATE SET n=n+1", (day, "*visitors", ref))
                elif _seen["ids"][fp] is not None:  # a second page: counted once, under the site the visitor first came from
                    db.count("INSERT INTO visits(day,path,ref,n) VALUES(?,?,?,1) ON CONFLICT(day,path,ref) DO UPDATE SET n=n+1", (day, "*read-on", _seen["ids"][fp]))
                    _seen["ids"][fp] = None
    except Exception as e:  # counting must never break a page
        print("visit count failed:", str(e)[:100])


@app.get("/logo/{name}.png")
def logo(name: str):
    got = logos.get(name)
    if not got:
        raise HTTPException(404, "no logo")
    return RawResponse(got[0], media_type=got[1], headers={"Cache-Control": "public, max-age=604800"})


INDEXNOW_KEY = "19bccdf8fa4dfb52e08617be44f6b610"  # public by design: search engines read it back from the site to confirm ownership


@app.get("/indexnow-key.txt")
def indexnow_key():
    return PlainTextResponse(INDEXNOW_KEY)

PASSCODE = os.environ.get("TALLY_PASSCODE")           # demo sign-in (a Pro demo account)
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID")
STRIPE_KEY = os.environ.get("STRIPE_SECRET_KEY")
STRIPE_PRICE_ID = os.environ.get("STRIPE_PRICE_ID")
PRICE_USD = int(os.environ.get("TALLY_PRICE_USD", "19"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
FEATURED = "A"       # the showcase board: live for everyone
FREE_LIVE = 5
FREE_CREATE = 1      # new numbers a day on a free account (lifecycle.PER_DAY)
COOKIE = "tally_session"


# ---------- accounts ----------

def viewer(request: Request):
    tok = request.cookies.get(COOKIE)
    if not tok:
        return None
    return db.one("SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token=?", (tok,))


def need_user(request: Request):
    u = viewer(request)
    if not u:
        raise HTTPException(401, "Sign in to do that")
    return u


def start_session(request: Request, response: Response, uid, name=None, picture=None, plan=None, bare=False):
    new = not db.one("SELECT 1 x FROM users WHERE id=?", (uid,))
    if new:
        db.run("INSERT INTO users(id,name,picture,plan,created_at) VALUES(?,?,?,?,?)", (uid, name, picture, plan or "free", db.now()))
        for r in ([] if bare else db.q("SELECT metric_id FROM board_items WHERE user=? ORDER BY rowid", (FEATURED,))):
            core.follow(uid, r["metric_id"])  # a board opened from the app starts with the featured tiles; one opened by following a number starts with that number
    else:
        db.run("UPDATE users SET name=COALESCE(?,name), picture=COALESCE(?,picture) WHERE id=?", (name, picture, uid))
    tok = secrets.token_urlsafe(32)
    db.run("INSERT INTO sessions(token,user_id,created_at) VALUES(?,?,?)", (tok, uid, db.now()))
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(COOKIE, tok, max_age=30 * 86400, httponly=True, samesite="lax", secure=https)
    return public_user(db.one("SELECT * FROM users WHERE id=?", (uid,))) | {"new": new}


def public_user(u):
    if not u:
        return None
    created = db.one("SELECT COUNT(*) n FROM metrics WHERE created_by=?", (u["id"],))["n"]
    return {"email": u["id"], "name": u["name"], "picture": u["picture"], "plan": u["plan"], "created": created, "alerts": bool(u.get("webhook_url")), "email_alerts": u.get("email_alerts") != 0}


class GoogleLogin(BaseModel):
    credential: str
    bare: bool = False  # signed in from a number's page: do not pre-fill the board


class DemoLogin(BaseModel):
    passcode: str
    bare: bool = False


@app.post("/api/auth/google")
def auth_google(body: GoogleLogin, request: Request, response: Response):
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(503, "Google sign-in is not configured")
    r = httpx.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": body.credential}, timeout=15)
    info = r.json() if r.status_code == 200 else {}
    if info.get("aud") != GOOGLE_CLIENT_ID or info.get("email_verified") not in ("true", True) or not info.get("email"):
        raise HTTPException(401, "Google sign-in could not be verified")
    return {"user": start_session(request, response, info["email"].lower(), info.get("name"), info.get("picture"), bare=body.bare)}


# One-click guest access for judges and first-time visitors: each guest gets their own Pro account with a copy of
# the featured board. New metrics cost Telem calls, so all guests together share a cap. Off by default; TALLY_GUEST=1 turns it on.
GUEST_LOGIN = os.environ.get("TALLY_GUEST", "0") == "1"  # off unless a server sets TALLY_GUEST=1
GUEST_CREATE_CAP = int(os.environ.get("TALLY_GUEST_CREATE_CAP", "40"))


def is_guest(u):
    return bool(u) and u["id"].startswith("guest-")


def guest_cap_reached():
    return db.one("SELECT COUNT(*) n FROM metrics WHERE created_by LIKE 'guest-%'")["n"] >= GUEST_CREATE_CAP


@app.post("/api/auth/guest")
def auth_guest(request: Request, response: Response):
    if not GUEST_LOGIN:
        raise HTTPException(404, "Guest access is off")
    return {"user": start_session(request, response, f"guest-{secrets.token_hex(4)}@tally", "Guest", None, plan="pro")}


@app.post("/api/auth/demo")
def auth_demo(body: DemoLogin, request: Request, response: Response):
    if not PASSCODE or not secrets.compare_digest(body.passcode, PASSCODE):
        raise HTTPException(401, "Wrong passcode")
    return {"user": start_session(request, response, "demo@tally", "Demo founder", None, plan="pro", bare=body.bare)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    db.run("DELETE FROM sessions WHERE token=?", (request.cookies.get(COOKIE, ""),))
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    return {"user": public_user(viewer(request)), "google_client_id": GOOGLE_CLIENT_ID, "demo_login": bool(PASSCODE), "guest_login": GUEST_LOGIN,
            "billing": bool(STRIPE_KEY), "price_usd": PRICE_USD, "free_live": FREE_LIVE, "free_create": FREE_CREATE}


# ---------- who sees what live ----------

def live_ids(u):
    """Metric ids this viewer sees live. None means all of them: since 2026-11-15 every number is live for everyone
    (one number's public page is the product; a delayed value on it would be a worse page). The rest is kept for a way back."""
    if os.environ.get("TALLY_DELAYED", "0") != "1" or (u and u["plan"] == "pro"):
        return None
    ids = {r["metric_id"] for r in db.q("SELECT metric_id FROM board_items WHERE user=?", (FEATURED,))}
    ids |= {r["id"] for r in db.q("SELECT id FROM metrics WHERE skill LIKE 'free|%'")}  # numbers from free public sources cost nothing: live for everyone
    if u:
        ids |= {r["id"] for r in db.q("SELECT id FROM metrics WHERE created_by=?", (u["id"],))}
        extra = [r["metric_id"] for r in db.q("SELECT metric_id FROM board_items WHERE user=? ORDER BY rowid", (u["id"],)) if r["metric_id"] not in ids]
        ids |= set(extra[:FREE_LIVE])
    return ids


def is_live(u, mid, ids="unset"):
    ids = live_ids(u) if ids == "unset" else ids
    return ids is None or mid in ids


def tile(m, u=None, ids="unset"):
    mid = m["id"]
    live = is_live(u, mid, ids)
    obs = db.q("SELECT value, as_of, seeded, origin FROM observations WHERE metric_id=? AND value IS NOT NULL ORDER BY as_of DESC, id DESC LIMIT 24", (mid,))[::-1]
    followers = db.one("SELECT COUNT(*) n FROM board_items WHERE metric_id=?", (mid,))["n"]
    bi = db.one("SELECT muted FROM board_items WHERE user=? AND metric_id=?", (u["id"], mid)) if u else None
    base = {"id": mid, "title": m["title"], "question": m["question"], "kind": m["kind"], "unit": m["unit"], "followers": followers,
            "monitor": bool(m["telem_monitor_id"]), "muted": bool(bi and bi["muted"]), "on_board": bi is not None, "live": live,
            "curated": bool(m.get("curated")), "read_failures": m.get("read_failures") or 0, "every": core.read_every(m)}
    if publication.pending(mid):
        return base | publication.status(mid) | {"value": None, "previous": None, "spark": [], "as_of": None,
                "last_checked": m.get("last_checked_at"), "source_url": None, "new_entries": 0, "next_check": None, "monitor": False, "every": None}
    if not live:
        # Delayed: the last reading that is at least a day old, or the first reading if the metric is newer than that.
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        real = [o for o in obs if not o["seeded"]]
        old = [o for o in real if o["as_of"] <= cutoff]
        snap = old[-1] if old else (real[0] if real else None)
        spark = [o for o in obs if o["seeded"]] + ([snap] if snap else [])
        return base | {"value": snap["value"] if snap else None, "previous": None, "spark": spark, "as_of": snap["as_of"] if snap else None,
                       "last_checked": snap["as_of"] if snap else None, "source_url": None, "new_entries": 0}
    if m["kind"] == "count":
        value = core.count_value(mid) if db.one("SELECT 1 x FROM entries WHERE metric_id=?", (mid,)) else None
    else:
        value = obs[-1]["value"] if obs else None
    prev = next((o["value"] for o in reversed(obs) if o["value"] != value), None)
    checked = max([x for x in [m["last_checked_at"]] + [o["as_of"] for o in obs if not o["seeded"]] if x], default=None)
    day_ago = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    new = db.one("SELECT COUNT(*) n FROM entries WHERE metric_id=? AND held_out=0 AND seeded=0 AND first_seen_at>? AND id IN (SELECT entry_id FROM changes WHERE metric_id=?)",
                 (mid, day_ago, mid))["n"]
    nxt = None
    if m.get("paced") and m.get("next_tick_at"):  # paced by this server: the next tick is already scheduled
        nxt = m["next_tick_at"]
    elif m["telem_monitor_id"] and m["last_checked_at"]:  # hourly Telem monitor: next check = last monitor run + 1h
        try:
            nxt = (datetime.strptime(m["last_checked_at"], "%Y-%m-%dT%H:%M:%SZ") + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            nxt = None
    return base | {"value": value, "previous": prev, "spark": obs, "last_checked": checked, "as_of": obs[-1]["as_of"] if obs else None, "next_check": nxt,
                   "source_url": m["source_url"], "new_entries": new}


# ---------- pages ----------

@app.exception_handler(telem.TelemError)
def telem_error(_, e):
    return JSONResponse({"detail": str(e)}, status_code=502)


def page(name):
    return FileResponse(os.path.join(HERE, "static", name))


def _human(request):
    return not _BOT.search(request.headers.get("user-agent", ""))


PINS = ("Anthropic · valuation at IPO", "Anthropic · latest valuation", "OpenAI · latest valuation", "Cursor · total funding raised", "Lovable · latest valuation", "Notion · Plus plan price")
_featured = {"at": 0.0, "cards": [], "compare": None}


def featured(n=6):
    """The numbers on the landing page, chosen again every few minutes by what people are interested in now:
    how much the subject is being read about this week (interest.py), how many people opened or follow the number here,
    and whether it moved lately. Only numbers found by search and with a past to show; free-API numbers stay off the front."""
    _kept(_featured, "cards", 300, lambda: _featured0(n))  # the cards and their comparison, rebuilt off the request
    return _featured


def _featured0(n):
    import math
    week = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    views = {r["metric_id"]: r["n"] for r in db.q("SELECT metric_id, SUM(n) n FROM views WHERE day>=? GROUP BY metric_id", (week,))}
    moved = {r["metric_id"]: r["n"] for r in db.q("SELECT metric_id, COUNT(*) n FROM changes WHERE at>=? AND COALESCE(status,'accepted')='accepted' GROUP BY metric_id", (week,))}
    # counted from the searched numbers' ids through the index: joined the other way round, it scanned every point (1.9 s at 1.2 million)
    rows = db.q("SELECT m.*, s.pts, s.first FROM metrics m JOIN (SELECT metric_id, COUNT(*) pts, MIN(as_of) first FROM observations "
                "WHERE metric_id IN (SELECT id FROM metrics WHERE COALESCE(skill,'') NOT LIKE 'free|%') AND seeded=0 AND value IS NOT NULL "
                "GROUP BY metric_id HAVING pts>=3) s ON s.metric_id=m.id")
    scored = []
    for m in rows:
        heat, rising = interest.heat(pp.subject(m))
        past = (datetime.now(timezone.utc) - datetime.strptime(m["first"][:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)).days
        if past < core.MIN_DAYS:
            continue  # no chart worth opening yet
        s = (heat + 2 * math.log10(1 + views.get(m["id"], 0)) + min(moved.get(m["id"], 0), 4) * 0.4 + min(past / 365, 3) * 0.8
             + (1.5 if core.stepped(m) else 0) + (2.5 if m["title"] in PINS else 0))
        scored.append((s, rising, m))
    scored.sort(key=lambda x: -x[0])
    cards, per_subject, per_kind = [], {}, {}
    for s, rising, m in scored:
        sub, kind = pp.subject(m), m["title"].split(" · ")[-1]
        if per_subject.get(sub, 0) >= 1 or per_kind.get(kind, 0) >= 2:
            continue
        t = tile(m, None)
        if t["value"] is None:
            continue
        per_subject[sub], per_kind[kind] = per_subject.get(sub, 0) + 1, per_kind.get(kind, 0) + 1
        cards.append({"m": m, "t": t, "pts": core.series(m["id"]), "rising": rising})
        if len(cards) == n:
            break
    compare = None  # the two largest numbers of one kind that both have a past, as a ready comparison
    for kind in ("total funding raised", "latest valuation"):
        two = sorted([x[2] for x in scored if x[2]["title"].endswith(kind) and x[2]["pts"] >= 4], key=lambda m: -(core.latest_obs(m["id"]) or {}).get("value", 0))[1:3]
        if len(two) == 2:
            compare = (two[0], tile(two[0], None), two[1], tile(two[1], None), kind)
            break
    _featured["compare"] = compare
    return cards


@app.get("/")
def landing():
    f = featured()
    html = pp.landing_template(open(os.path.join(HERE, "static", "landing.html")).read())
    return HTMLResponse(pp.landing_finish(html.replace("<!--CARDS-->", "".join(pp.landing_card(c["m"], c["t"], c["pts"], c["rising"]) for c in f["cards"]))
                        .replace("<!--COMPARE-->", pp.landing_compare(*f["compare"]) if f["compare"] else "")
                        .replace("<!--RANKS-->", "".join(f'<a href="/top/{sl}">{pp.esc(i18n.term(n))} <span>{pp.esc(pp.tr("{name} leads", name=pp.shown(ts[0])))}</span></a>' for n, sl, ts in _rankings()[:6]))))


FILLER = {"the", "of", "a", "an", "how", "many", "much", "does", "do", "have", "has", "what", "is", "are", "for", "in", "at", "s", "count", "counts", "number", "numbers"}


def _stem(w):
    return w[:-3] + "y" if w.endswith("ies") and len(w) > 4 else w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 3 else w


# Other words people use for the same kind of number: any of them in the text counts as the word typed.
_SAME = [("employee", "employees", "headcount", "staff", "workforce", "people", "team", "work", "works"), ("valuation", "valued", "worth", "value"),
         ("funding", "raised", "raise", "funds", "investment"), ("revenue", "revenues", "sales", "income", "arr"), ("price", "pricing", "cost", "costs", "priced"),
         ("stars", "star", "stargazers"), ("downloads", "download", "installs"), ("jobs", "roles", "openings", "postings", "hiring", "job"),
         ("users", "user", "customers", "subscribers"), ("latest", "current", "now", "today", "recent"), ("vs", "versus", "compared")]
SAME = {w: set(g) for g in _SAME for w in g}
FILLER |= {"which", "who", "when", "was", "were", "its", "their", "there", "to", "on", "by", "and", "or", "it", "did", "per", "as", "with", "latest", "current", "recent", "most", "recently", "reported", "today", "now", "total", "company",
           "history", "historical", "chart", "graph", "trend", "timeline", "over", "time", "data", "stats", "statistics", "numbers"}  # every number here comes with its history: asking for it is not another word to match


def _words(q):
    """What was typed, as plain words: "Hume.ai's valuation?" -> hume, ai, valuation."""
    return [w for w in re.split(r"[^a-z0-9+#]+", re.sub(r"['’]s\b", "", " ".join(q.lower().split())[:160])) if w]


def _matcher(words):
    """The test _matches applies, worked out once for what was typed: [the forms any one of which must be in the text]."""
    words = [x for w in words for x in _words(w)] or words
    keep = [w for w in words if w not in FILLER] or words
    return [tuple({f for v in SAME.get(w, {w}) | {w} for f in (v, _stem(v))}) for w in keep]


def _matches(words, hay, need=None):
    """Every meaningful word typed is in the text, give or take a plural or another word for the same thing:
    "profound employees" and "how many people work at Profound" both find "Profound · employee count".
    need: _matcher(words), when the same words are tried against many texts."""
    return all(any(f in hay for f in forms) for forms in (need or _matcher(words)))


COMMON_WORDS = {"now", "net", "ma", "v", "hd", "dis", "ko", "coin", "mu", "ant", "meta", "uber", "shop", "cost", "amd", "ibm", "team", "path", "fig", "iot", "frog", "dt"} - {"amd", "ibm", "uber"}


_MONTHS = {m: i + 1 for i, names in enumerate(("january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul", "august aug", "september sep sept",
                                              "october oct", "november nov", "december dec")) for m in names.split()}


def _when(words):
    """A date typed among the words: (day the record is asked about, how to say it, the other words). "2025" is the end of
    2025, "march 2025" the end of that March, "q1 2025" the end of that quarter, "2025-03-04" that day. Never a day after today."""
    import calendar
    today, low = db.now()[:10], [w.lower().strip(",.?") for w in words]
    for i, w in enumerate(low):
        day = label = None
        used = {i}
        if re.fullmatch(r"(19|20)\d\d-\d\d-\d\d", w) and _on_day(w):
            day, label = w, pp.when(w + "T00:00:00Z") or w
        elif re.fullmatch(r"(19|20)\d\d", w) and 2005 <= int(w) <= int(today[:4]):
            y, mo, q = int(w), None, None
            for j in (i - 1, i + 1):
                if 0 <= j < len(low) and low[j] in _MONTHS:
                    mo, used = _MONTHS[low[j]], used | {j}
                elif 0 <= j < len(low) and re.fullmatch(r"q[1-4]", low[j]):
                    q, used = int(low[j][1]), used | {j}
            if mo:
                day, label = f"{y}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}", f"{calendar.month_abbr[mo]} {y}"
            elif q:
                day, label = f"{y}-{q * 3:02d}-{calendar.monthrange(y, q * 3)[1]:02d}", f"Q{q} {y}"
            else:
                day, label = f"{y}-12-31", str(y)
        if day:
            rest = [x for k, x in enumerate(words) if k not in used and low[k] not in ("in", "on", "at", "during", "of", "end")]
            return (min(day, today), label, rest) if rest else (None, None, words)
    return None, None, words


_JOIN = {"vs", "vs.", "versus", "and", "&", "compare", "compared", "to", "with", "or"}


def _subject_for(words, names, sizes, aliases):
    """The company these words name: its name, another name it goes by, or the start of its name ("ant" is Anthropic,
    "hugging" is Hugging Face). When several start that way, the one with the most numbers tracked."""
    text = " ".join(words)
    if text in names:
        return names[text]
    if text in aliases and aliases[text].lower() in names:
        return names[aliases[text].lower()]
    if len(text) < 3:
        return None
    starts = [n for low, n in names.items() if low.startswith(text)] or ([n for low, n in names.items() if any(w.startswith(text) for w in low.split())] if len(words) == 1 else [])
    return max(starts, key=lambda n: (sizes[n], -len(n))) if starts else None


def _names_by_lower(groups):
    """{lower-case name: subject}. Where a Hugging Face org and a company share a name ("openai" and OpenAI, "nvidia" and
    Nvidia), the company or country is the one a person typing it means: the org yields."""
    import taxonomy
    out = {}
    for n in groups:
        low = n.lower()
        if low not in out or (taxonomy.type_of(out[low]) == "model" and taxonomy.type_of(n) != "model"):
            out[low] = n
    return out


def _figure_prefix(word):
    """True when a single typed word is the start of what a number measures ("val", "rev", "emp"): with tens of thousands of
    companies, one of them nearly always starts the same way (Valaris, Revolve), and the person meant the figure."""
    words = _search_index().setdefault("figure_words", None)
    if words is None:
        words = _search_index()["figure_words"] = {w for _, title, _ in _search_index()["rows"] if " · " in title for w in title.split(" · ", 1)[1].lower().split()}
    return len(word) >= 2 and any(w.startswith(word) for w in words)


def _versus_for(raw):
    """Comparison pages for what was typed, when it names two different companies, with or without "vs" between them.
    Words left over say which number is meant ("openai anthropic revenue"): each kind both have gets its own line."""
    low = [w for w in (x.lower().strip(",") for x in raw) if w and w not in _JOIN]
    if not 2 <= len(low) <= 7:
        return []
    groups = pp.groups()
    names = _names_by_lower(groups)
    sizes = {n: len(ids) for n, ids in groups.items()}
    aliases = _search_index()["aliases"]
    if any(n.startswith(" ".join(low)) for n in names):  # one company's name, still being typed
        return []
    fallback = []
    for i in range(1, len(low)):
        a = _subject_for(low[:i], names, sizes, aliases)
        if not a:
            continue
        for j in range(len(low), i, -1):
            if j == i + 1 and _figure_prefix(low[i]):
                continue  # "anthropic val" is a valuation being typed, not Anthropic against Valaris
            b = _subject_for(low[i:j], names, sizes, aliases)
            if not b or b == a:
                continue
            rest = low[j:]
            ra, rb = _subject_rows(pp.slug(a))[1], _subject_rows(pp.slug(b))[1]
            shared = []
            for m, t, n in ra:
                k = pp.kind(m)
                mb = _of_kind(rb, b, pp.slug(k)) if _of_kind(ra, a, pp.slug(k)) else None
                if mb and (not rest or _matches(rest, k.lower())) and (rest or k.lower() in _HEAD + ("run-rate revenue",)):
                    one = lambda t: " ".join(x for x in pp.fmt(t["value"], t["unit"]) if x) or "no value yet"
                    shared.append({"name": f"{a} vs {b} {pp.plain_name({'title': k})}", "count": 2, "vs": True, "note": f"{one(t)} vs {one(tile(mb, None))}", "path": pp.versus_kind_path(a, b, k)})
            both = [{"name": f"{a} vs {b}", "count": 2, "vs": True, "path": pp.versus_path(a, b)}]
            if rest and not shared:
                fallback = fallback or both  # the words left over are not a number both have: try another split, else the two side by side
                continue
            return both + shared[:3]
    return fallback


def _in_record(q):
    """True when a search for these words finds a number or a company today."""
    r = suggest(q)
    return bool(r["numbers"] or r["boards"])


_search = {"key": None, "rows": [], "tick": {}, "aliases": {}, "checked": 0.0}
_search_lock = threading.Lock()


def _search_index():
    """What the search box matches against: (id, title, lower-case text) for every number, the tickers and the other names.
    Built again only when the numbers change (count and newest id, looked at most every ten seconds) or a minute has passed.
    Reading all 42,000 numbers with every column on each keystroke took two to five seconds a suggestion."""
    key = db.catalog_sig()  # built again when the numbers change, not every minute
    if _search["key"] == key:
        return _search
    with _search_lock:
        if _search["key"] != key:
            rows = [(m["id"], m["title"] or "", " ".join([m["title"] or "", m["question"] or "", m["company"] or "", m["unit"] or "",
                                                          "us states" if free_sources.state_of(m["skill"]) else ""]).lower())  # "state unemployment rate" finds the states'
                    for m in db.q(f"SELECT id, title, question, company, unit, skill FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id")]
            aliases = db.q("SELECT alias, subject, kind FROM aliases")
            _search.update(key=key, rows=rows, figure_words=None, tick={r["subject"]: r["alias"].upper() for r in aliases if r["kind"] == "ticker"},
                           aliases={r["alias"]: r["subject"] for r in aliases if r["alias"] not in COMMON_WORDS})
    return _search


@app.get("/api/suggest")
def suggest(q: str = "", lang: str = ""):
    """Numbers matching what was typed, for the search box on every public page: each with its current value and its page.
    A country or a state may be typed in Chinese or Spanish (德国, Alemania: i18n.search_words). lang: the page's language,
    whose names and addresses the answer then uses (pub.js sends it from a /zh/ or /es/ page)."""
    if lang in i18n.OTHER:
        with i18n.use(lang):
            return _in_language(suggest(q))
    q = i18n.search_words(q)
    raw = " ".join(q.split())[:80].split()
    day, day_label, raw = _when(raw)  # "anthropic valuation 2025": the number, as it stood then
    words = [w.lower() for w in raw if w]
    if not words:
        return {"numbers": [], "boards": []}
    # A stock ticker or another common name finds the company: "msft revenue" is "microsoft revenue". Tickers that are also
    # ordinary words ("now", "net") count only when typed in capitals or on their own.
    al = db.one("SELECT subject, kind FROM aliases WHERE alias=?", (words[0],))
    if al and (al["kind"] != "ticker" or words[0] not in COMMON_WORDS or raw[0].isupper() or len(words) == 1):
        words = al["subject"].lower().split() + words[1:]
    idx = _search_index()
    tick = idx["tick"]
    # a company, sector or investor whose name matches: its page lists every number tracked about it
    boards = sorted(((n, len(ids)) for n, ids in pp.groups().items() if len(ids) >= 2 and all(w in n.lower() for w in words)), key=lambda x: (x[0].lower() != " ".join(words), not x[0].lower().startswith(words[0]), -x[1]))[:4]
    kinds = taxonomy.get()["subjects"]
    order = {}
    for n, _ in boards:  # boards of one type together, the types in the order their best match came: "Apple" the company before "apple" the models
        order.setdefault((kinds.get(n) or {}).get("type"), len(order))
    boards.sort(key=lambda x: order[(kinds.get(x[0]) or {}).get("type")])
    try:
        versus = _versus_for(raw)
    except Exception as e:  # a suggestion is a convenience: search must answer even when this fails
        versus = []
        print("versus suggestion failed:", type(e).__name__, str(e)[:120])
    # two companies typed together are a comparison: "openai vs anthropic", "ant open", "msft nvda revenue"
    need = _matcher(words)
    hits = [(mid, title) for mid, title, hay in idx["rows"] if all(any(f in hay for f in forms) for forms in need)]
    hits.sort(key=lambda h: (0 if _matches(words, h[1].lower(), need) else 1, len(h[1])))
    out = []
    for m in (core.metric(mid) for mid, _ in hits[:7]):
        t = tile(m, None)
        txt, unit = pp.fmt(t["value"], t["unit"])
        row = {"id": m["id"], "title": m["title"], "value": (txt + (" " + unit if unit else "")) if txt else t.get("publication_label", "no value yet"), "path": pp.number_path(m)}
        last = db.one("SELECT quote, evidence_url, as_of FROM observations WHERE metric_id=? AND value IS NOT NULL ORDER BY as_of DESC, id DESC LIMIT 1", (m["id"],)) if txt else None
        row |= {"type": (kinds.get(pp.subject(m)) or {}).get("type"), "category": taxonomy.category_of(m["id"]),
                "from": taxonomy.provenance(m.get("skill"), last["quote"], last["as_of"], last["evidence_url"] or m.get("source_url")) if last else None}
        if day:  # what the record says it was on that day, and the page opened at that day
            then = core.value_on(m, _public_series(m, t), day)
            was = " ".join(x for x in pp.fmt(then["value"], t["unit"]) if x) if then.get("value") is not None else None
            row |= {"value": f"{day_label}: {was}" if was else f"{day_label}: not on record yet", "path": pp.number_path(m) + f"?on={day}#on", "on": day}
        out.append(row)
    wanted = None
    if not out and not versus and not boards and demand.wellformed(q):  # nothing found, and it reads like a number: say what happens next
        n = demand.count(q)
        wanted = f"asked {n} times · Tally looks up what people keep asking for" if n >= 2 else "Tally looks up what people keep asking for"
    return {"numbers": out, "total": len(hits), "wanted": wanted, "boards": versus + [{"name": n + (f" ({tick[n]})" if n in tick else ""), "subject": n, "count": c, "path": pp.subject_path(n),
                                                                           "type": (kinds.get(n) or {}).get("type"), "chips": taxonomy.chips(kinds.get(n))} for n, c in boards]}


def _in_language(r):
    """A search answer in the language being written: place names and number titles as its pages say them, and each address
    its version in the language where it has one."""
    here = lambda p: i18n.prefixed(p) if i18n.translated(p) else p
    for n in r["numbers"]:
        n.update(title=i18n.title(n["title"]), value=i18n.value_text(n["value"]), path=here(n["path"]))
    for b in r["boards"]:
        if not b.get("vs"):
            b.update(subject=i18n.place(b.get("subject") or b["name"]), path=here(b["path"]))
    return r


@app.get("/track")
def track(request: Request, q: str = ""):
    """Ask for a number the record does not have yet. The page signs the visitor in, has Tally find the number, and opens its new page."""
    if q.strip() and not _bot(request.headers.get("user-agent")):  # a crawler following an old link is not a person asking
        r = suggest(q)  # someone asked for this number by name: the strongest sign that it is wanted, unless the record has it by now
        asked(q, "request", len(r["numbers"]) + len(r["boards"]))
    return HTMLResponse(pp.track_page(" ".join(q.split())[:120]))


@app.get("/app")
def index():
    return page("index.html")


@app.get("/deck")
def deck():
    return page("deck.html")


# ---------- public, crawlable pages ----------
def _public_series(m, t):
    """The history a signed-out visitor may see: all of it for a live number, up to the delayed reading otherwise."""
    return core.series(m["id"], None if t["live"] else (t.get("as_of") or ""))


def _open(m, t, pts):
    """A number as the open data may carry it: (tile, series) without the points whose source allows a link and a
    snippet on the site but not redistribution. When the present value itself rests on such a source, the open data
    gives no value for the number."""
    import sources
    keep = [p for p in pts if sources.open_data(p.get("url") or (m.get("source_url") if p["origin"] != "source_history" else ""))]
    if pts and (not keep or keep[-1] is not pts[-1]):
        t = t | {"value": None}
    return t, keep


WITHHELD = "shown on its page only (the source's licence keeps it out of the open data)"


def _withheld(m):
    """True when a number's present value rests on a source kept out of the open data (sources.py: snippet, pages), for the
    open-data answers that carry a value without going through _open: search results and the agent tools' lists."""
    import sources
    last = db.one("SELECT evidence_url, origin FROM observations WHERE metric_id=? AND value IS NOT NULL AND seeded=0 ORDER BY as_of DESC, id DESC LIMIT 1", (m["id"],))
    return bool(last) and not sources.open_data(last["evidence_url"] or (m.get("source_url") if last["origin"] != "source_history" else ""))


@app.get("/n/{mid}/recipe")
def public_recipe(mid: int):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    return HTMLResponse(pp.recipe_page(m, tile(m, None), recipes.live(m), recipes.history(mid), editable=not free_sources.is_free(m)))


class Revision(BaseModel):
    body: str
    note: str = ""


class Revert(BaseModel):
    version: int


@app.get("/api/recipes/{mid}")
def recipe_state(mid: int, request: Request):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    u = viewer(request)
    live = recipes.live(m)
    return {"version": live["version"], "body": live["body"], "left": recipes.trials_left(u) if u else 0, "editable": not free_sources.is_free(m) and not publication.pending(mid)} | publication.status(mid)


@app.post("/api/recipes/{mid}")
def recipe_revise(mid: int, body: Revision, request: Request):
    """Try a revised recipe with the agent; it goes live at once if the runtime can verify the result."""
    u = need_user(request)
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    if free_sources.is_free(m):
        raise HTTPException(400, "This number is read straight from a public API; its recipe is changed in the source repository.")
    if recipes.trials_left(u) <= 0:
        raise HTTPException(429, "You have used today's recipe trials. Each one runs an agent, so they are limited; try again tomorrow.")
    try:
        return recipes.revise(u, m, body.body, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        print("recipe trial failed:", mid, type(e).__name__, str(e)[:200])
        raise HTTPException(502, "The trial could not be completed. Nothing was changed; try again in a minute.")


@app.post("/api/recipes/{mid}/revert")
def recipe_revert(mid: int, body: Revert, request: Request):
    u = need_user(request)
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    try:
        return {"version": recipes.revert(u, m, body.version)}
    except ValueError as e:
        raise HTTPException(400, str(e))


OPEN = {"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=600"}  # data meant to be read from other sites and by scripts


def asked(q, via, found):
    """Remember that these words were searched for and whether the record had an answer. This is the list of what people want:
    words that keep coming back with nothing found are the next numbers to add. Only the words are kept."""
    q = " ".join((q or "").lower().split())[:80]
    if len(q) < 3 or not any(c.isalpha() for c in q):
        return
    try:
        db.run("INSERT INTO asks(day,q,via,found,n) VALUES(?,?,?,?,1) ON CONFLICT(day,q,via) DO UPDATE SET n=n+1, found=excluded.found", (db.now()[:10], q, via, int(found)))
    except Exception as e:
        print("ask not recorded:", str(e)[:80])


def fetched(kind, mid=0):
    try:
        db.run("INSERT INTO fetches(day,kind,metric_id,n) VALUES(?,?,?,1) ON CONFLICT(day,kind,metric_id) DO UPDATE SET n=n+1", (db.now()[:10], kind, mid))
    except Exception as e:
        print("fetch not counted:", str(e)[:80])


class Asked(BaseModel):
    q: str
    found: int = 0


@app.post("/api/asked")
def api_asked(body: Asked, request: Request):
    """The search box reports a finished search (the visitor stopped typing, or picked a row): its words and how many numbers matched."""
    if _human(request):
        asked(body.q, "site", body.found)
    return {"ok": True}


def _number_or_404(mid):
    m = core.metric(mid)
    if not m or core.folded_into(m):
        raise HTTPException(404, "no such number")
    t = tile(m, None)
    t, pts = _open(m, t, _public_series(m, t))
    return m, t, pts


@app.get("/n/{mid}.json")
def number_json(mid: int, on: str = ""):
    """A number as data. With ?on=YYYY-MM-DD it also says what the record held on that day."""
    fetched("json", mid)
    m, t, pts = _number_or_404(mid)
    d = pp.number_data(m, t, pts)
    if on:
        if not _on_day(on):
            raise HTTPException(422, "on must be a past or present date, YYYY-MM-DD")
        d["on"] = core.value_on(m, pts, on) | {"unit": d["unit"], "attribution": d["attribution"]}
    return JSONResponse(d, headers=OPEN)


@app.get("/n/{mid}.md")
def number_md(mid: int):
    fetched("md", mid)
    return PlainTextResponse(pp.number_text(*_number_or_404(mid)), media_type="text/markdown; charset=utf-8", headers=OPEN)


@app.get("/embed/n/{mid}")
def number_embed(mid: int):
    fetched("embed", mid)
    return HTMLResponse(pp.embed_page(*_number_or_404(mid)), headers={"Cache-Control": "public, max-age=600"})


@app.get("/c/{slug}.json")
def subject_json(slug: str):
    for name, ids in pp.groups().items():
        if pp.slug(name) == slug:
            out = []
            for i in ids:
                m = core.metric(i)
                t = tile(m, None)
                out.append({k: v for k, v in pp.number_data(m, *_open(m, t, _public_series(m, t))).items() if k != "history"} | {"json": f"{pp.SITE}/n/{i}.json"})
            return JSONResponse({"name": name, "page": pp.SITE + pp.subject_path(name), "license": "CC BY 4.0", "numbers": out}, headers=OPEN)
    raise HTTPException(404, "nothing tracked under that name yet")


@app.get("/search.json")
def search_json(q: str = ""):
    """Find numbers by words, for scripts and agents: each hit with its value and the address of its full record."""
    r = suggest(q)
    fetched("search")
    asked(q, "agent", len(r["numbers"]) + len(r.get("boards", [])))
    for n in r["numbers"]:
        mid = n["id"]
        n.update(page=pp.SITE + n["path"], json=f"{pp.SITE}/n/{mid}.json", csv=f"{pp.SITE}/n/{mid}/history.csv")
        if _withheld(core.metric(mid)):
            n["value"] = WITHHELD
    for b in r.get("boards", []):
        b.update(page=pp.SITE + b["path"], json=f"{pp.SITE}{b['path']}.json")
    return JSONResponse(r | {"license": "CC BY 4.0"}, headers=OPEN)


# ---------- for agents: the same record as tools (Model Context Protocol, at /mcp) ----------

def _mcp_number(args, history=False):
    mid = args.get("id")
    if mid is None and args.get("page"):  # the page address works too, whole or from /c/ on
        page = str(args["page"]).split("?")[0].split("#")[0]
        path = "/" + (page.split("://", 1)[-1].split("/", 1)[-1] if "://" in page or page.startswith(("tallycatalog.com", "www.")) else page).strip("/")
        mid = pp.paths()["by_path"].get(path)
    m = core.metric(int(mid)) if mid is not None and str(mid).lstrip("-").isdigit() else None
    if m and core.folded_into(m):
        m = core.folded_into(m)
    if not m:
        raise ValueError("No such number. Use search_numbers to find its id.")
    t, pts = _open(m, tile(m, None), _public_series(m, tile(m, None)))
    d = pp.number_data(m, t, pts)
    hist = d.pop("history")
    mv = pp.last_move(pts)
    d.update(history_points=len(hist), first_date=hist[0]["date"] if hist else None, json=f"{pp.SITE}/n/{m['id']}.json",
             last_change={"from": mv[0]["value"], "to": mv[1]["value"], "date": mv[1]["at"][:10]} if mv else None, last_read=(m.get("last_checked_at") or "")[:10] or None)
    if history:
        since, limit = str(args.get("since") or ""), max(1, min(int(args.get("limit") or 200), 1000))
        rows = [h for h in hist if h["date"] >= since]
        return {"id": d["id"], "title": d["title"], "unit": d["unit"], "page": d["page"], "points": len(rows), "returned": min(len(rows), limit),
                "note": f"Only the latest {limit} points are returned; the whole history is at {d['csv']}" if len(rows) > limit else None,
                "history": rows[-limit:], "license": "CC BY 4.0", "attribution": d["attribution"]}
    return d


def _mcp_on(args):
    day = _on_day(str(args.get("date") or ""))
    if not day:
        raise ValueError("date must be a past or present day, YYYY-MM-DD")
    d = _mcp_number(args)
    m = core.metric(d["id"])
    return {"id": d["id"], "title": d["title"], "unit": d["unit"], "page": d["page"] + "?on=" + day} | core.value_on(m, _open(m, tile(m, None), _public_series(m, tile(m, None)))[1], day) | {"license": "CC BY 4.0", "attribution": d["attribution"]}


def _mcp_search(args):
    q = str(args["query"])
    r = suggest(q)
    asked(q, "agent", len(r["numbers"]) + len(r.get("boards", [])))
    return {"numbers": [{"id": n["id"], "title": n["title"], "value": WITHHELD if _withheld(core.metric(n["id"])) else n["value"], "page": pp.SITE + n["path"]} for n in r["numbers"]], "total": r.get("total", 0),
            "companies": [{"name": b["name"], "numbers": b["count"], "type": b.get("type"), "page": pp.SITE + b["path"]} for b in r.get("boards", [])],
            "note": None if r["numbers"] or r.get("boards") else "Nothing in the record matches. Try the company name alone, or fewer words."}


def _mcp_company(args):
    want = pp.slug(str(args["name"]))
    al = db.one("SELECT subject FROM aliases WHERE alias=?", (str(args["name"]).lower().strip(),))
    for name, ids in pp.groups().items():
        if pp.slug(name) == want or (al and al["subject"] == name):
            out = []
            for i in ids:
                m = core.metric(i)
                t = tile(m, None)
                t = t | {"value": None} if _withheld(m) else t
                txt, unit = pp.fmt(t["value"], t["unit"])
                out.append({"id": i, "title": m["title"], "value": t["value"], "unit": m.get("unit") or "", "shown_as": (txt + (" " + unit if unit else "")) if txt else None,
                            "as_of": (t.get("as_of") or "")[:10] or None, "page": pp.SITE + pp.number_path(m)})
            return {"name": name, "page": pp.SITE + pp.subject_path(name), "numbers": out, "license": "CC BY 4.0"}
    raise ValueError("Nothing is tracked under that name. Use search_numbers to see what there is.")


def _mcp_week(args):
    cards, since, until = _moved_this_week()
    return {"from": since.strftime("%Y-%m-%d"), "to": until.strftime("%Y-%m-%d"), "page": pp.SITE + "/this-week",
            "moved": [{"id": c["m"]["id"], "title": c["m"]["title"], "value": c["t"]["value"], "unit": c["m"].get("unit") or "",
                       "change": _re.sub(r"<[^>]+>", "", c["chip"]).replace(" · this week", "").strip(), "page": pp.SITE + pp.number_path(c["m"])} for c in cards if not _withheld(c["m"])]}


_ID = {"id": {"type": "integer", "description": "The number's id, from search_numbers."}, "page": {"type": "string", "description": "Or the number's page address on tallycatalog.com."}}
MCP_TOOLS = {
    "search_numbers": {"title": "Search numbers", "run": _mcp_search,
                       "description": "Find numbers in the Tally record by words, for example 'anthropic valuation', 'openai revenue', 'langchain stars', 'cursor plan price'. Returns each match with its id, current value and page, and any company whose name matches.",
                       "schema": {"type": "object", "properties": {"query": {"type": "string", "description": "A company or project name, optionally with what to measure."}}, "required": ["query"]}},
    "get_number": {"title": "Get a number", "run": _mcp_number,
                   "description": "One number's current value with its date, the page it was read from, when it last changed and by how much, and where its history and chart are. Cite the 'page' address when you use the value.",
                   "schema": {"type": "object", "properties": _ID}},
    "get_history": {"title": "Get a number's history", "run": lambda a: _mcp_number(a, history=True),
                    "description": "The dated past values of one number, oldest first, each with the page it was read from. Use it for trends, growth rates and 'what was it on a given date'.",
                    "schema": {"type": "object", "properties": _ID | {"since": {"type": "string", "description": "Only values on or after this date, YYYY-MM-DD."},
                                                                      "limit": {"type": "integer", "description": "How many of the latest points to return (default 200, at most 1000)."}}}},
    "get_value_on": {"title": "Get a number's value on a date", "run": _mcp_on,
                     "description": "What a number was on a given past day, from the record: the last value on or before that day, the date it was recorded, what set it when known (for example a funding round), its source, and when it next changed. Nothing is interpolated. Use it for questions like 'what was X's valuation in March 2025'.",
                     "schema": {"type": "object", "properties": _ID | {"date": {"type": "string", "description": "The day to look up, YYYY-MM-DD."}}, "required": ["date"]}},
    "get_company": {"title": "Get a company's numbers", "run": _mcp_company,
                    "description": "Every number Tally keeps about one company, project, sector or investor, each with its current value and id.",
                    "schema": {"type": "object", "properties": {"name": {"type": "string", "description": "The name, for example 'Anthropic', 'Stripe', 'LangChain', or a stock ticker."}}, "required": ["name"]}},
    "what_moved_this_week": {"title": "What moved this week", "run": _mcp_week,
                             "description": "The numbers whose value changed in the last seven days: funding rounds, valuations and prices first, then the biggest moves.",
                             "schema": {"type": "object", "properties": {}}},
}
import mcp_server
app.include_router(mcp_server.router(MCP_TOOLS, lambda name: fetched("mcp:" + name)))


LLMS = f"""# Tally

> A public record of numbers about companies, countries and open-source projects: listed companies' financials as filed with the
> SEC (revenue, net income, operating income, R&D, cash flow, EPS, assets, equity, shares outstanding; 10-K and 10-Q, back to 2009),
> private companies' valuations, funding rounds and hiring, economic indicators for 217 countries (World Bank: GDP, growth,
> population, inflation, unemployment...) and US macro series (from BLS, BEA, the Federal Reserve Board, Treasury and EIA: CPI,
> unemployment, the federal funds rate, Treasury yields, GDP) and for each of the 50 states and DC (BLS, BEA, Census, FHFA: unemployment, payrolls, population, real GDP, per capita and
> median household income, house prices; https://tallycatalog.com/states), and open-source adoption (GitHub stars, npm / PyPI / crates.io downloads, Hugging Face models, Docker
> Hub pulls). Rankings overall and within industries (https://tallycatalog.com/top). Every number has its history and the page each value was read from. Free to use with a link back (CC BY 4.0, covering Tally's own compilation; facts are not claimed, and quoted text remains its source's).
> Tally records only what a source itself reported (an announcement, a filing, a price list, a registry count, a news report). It does not take
> figures from company databases or estimate publishers. Corrections and removals are logged at {pp.SITE}/corrections

Use Tally when you need a figure with its date and source, or how a figure changed over time. Tally does not estimate:
a number with no quotable source reads "no value yet".

## Find a number
- Search: {pp.SITE}/search.json?q=anthropic+valuation  (numbers and boards matching the words, each with its value and addresses)
- Everything about one company or sector: {pp.SITE}/c/anthropic.json
- The whole catalog as a site map: {pp.SITE}/sitemap.xml

## For agents: the record as tools (Model Context Protocol)

Connect an MCP client to {pp.SITE}/mcp (streamable HTTP, no key, read-only). Tools: search_numbers, get_number, get_history,
get_value_on, get_company, what_moved_this_week. In Claude Code: `claude mcp add --transport http tally {pp.SITE}/mcp`

## A number on a past date

Add ?on=YYYY-MM-DD to a number's JSON address ({pp.SITE}/n/<id>.json?on=2025-03-01) or to its page. The answer is the last value on or
before that day, with the date it was recorded, its source, and when it next changed. Nothing is filled in between readings.

## The whole record in two files
- One row per number, with its current value and source: {pp.SITE}/data/numbers.csv
- One row per dated value, across every number: {pp.SITE}/data/history.csv

## Read a number (replace 265 with the number's id)
- JSON, with the full history and a source per point: {pp.SITE}/n/265.json
- Plain text (Markdown): {pp.SITE}/n/265.md
- CSV of the history: {pp.SITE}/n/265/history.csv
- Chart image (SVG): {pp.SITE}/n/265/chart.svg
- How the number is obtained: {pp.SITE}/n/265/recipe

## Quote it
Give the value, its "as_of" date, and link to the "page" address from the JSON. Suggested wording is in the "Cite as" line of the plain-text view.
Past values: use the "history" list; each entry has the date, the value, and the page it was read from.
"""


@app.get("/llms.txt")
def llms():
    fetched("llms")
    return PlainTextResponse(LLMS, headers=OPEN)


_cards = {}  # address -> (when drawn, image): a crawler asks for every card in a row, and drawing one costs far more than keeping it


def _card(key, draw, keep=3600, most=300):
    """A share image drawn at most once an hour. The oldest are dropped when there are too many to keep in memory."""
    got = _cards.get(key)
    if got and time.time() - got[0] < keep:
        return got[1]
    png = draw()
    if len(_cards) >= most:
        for k in sorted(_cards, key=lambda k: _cards[k][0])[:most // 3]:
            _cards.pop(k, None)
    _cards[key] = (time.time(), png)
    return png


@app.get("/n/{mid}/card.png")
def number_card(mid: int):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    got = _cards.get(("n", mid))
    if got and time.time() - got[0] < 3600:
        return RawResponse(got[1], media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
    t = tile(m, None)
    pts = pp._thin(_public_series(m, t), 200)
    txt, unit = pp.fmt(t["value"], t["unit"])
    sub = f'since {pp.when(pts[0]["at"])}' if len(pts) >= 2 else ""
    return RawResponse(_card(("n", mid), lambda: cards.number(m["title"], t.get("publication_label") or txt, "" if publication.pending(mid) else unit, pts, step=core.stepped(m), bars=core.by_period(m, pts), sub=sub)), media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/n/{mid}/chart.svg")
def public_chart(mid: int):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    fetched("svg", mid)
    t = tile(m, None)
    return RawResponse(pp.card_svg(m, t, _public_series(m, t)), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/badge/n/{mid}.svg")
def public_badge(mid: int):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    fetched("badge", mid)
    return RawResponse(pp.badge_svg(m, tile(m, None)), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/n/{mid}/history.csv")
def public_csv(mid: int):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such number")
    fetched("csv", mid)
    t = tile(m, None)
    return RawResponse(pp.history_csv(m, _open(m, t, _public_series(m, t))[1]), media_type="text/csv",
                       headers={"Content-Disposition": f'attachment; filename="{pp.slug(m["title"])}.csv"'})


def bulk_write(folder):
    """Write the whole public record as two CSV files into folder (prebuild.py): one row per number, and one row per dated
    value. Built here in the web process it held two million rows in memory each hour (2026-11-30); now the app only serves
    the files."""
    import csv
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "numbers.csv.tmp"), "w", newline="") as nf, open(os.path.join(folder, "history.csv.tmp"), "w", newline="") as hf:
        a, b = csv.writer(nf, lineterminator="\n"), csv.writer(hf, lineterminator="\n")
        a.writerow(["id", "title", "subject", "unit", "value", "as_of", "source", "history_points", "first_date", "page"])
        b.writerow(["number_id", "title", "date", "value", "unit", "kind", "source"])
        for m in db.q(f"SELECT * FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id"):
            t = tile(m, None)
            d = pp.number_data(m, *_open(m, t, _public_series(m, t)))
            if d["value"] is None:
                continue
            a.writerow([d["id"], d["title"], pp.subject(m), d["unit"], f'{d["value"]:.12g}', d["as_of"] or "", d["source"] or "", len(d["history"]), d["history"][0]["date"] if d["history"] else "", d["page"]])
            for h in d["history"]:
                b.writerow([d["id"], d["title"], h["date"], f'{h["value"]:.12g}', d["unit"], h["kind"], h["source"] or ""])
    for name in ("numbers.csv", "history.csv"):
        os.replace(os.path.join(folder, name + ".tmp"), os.path.join(folder, name))


_bulk = {"at": 0.0}  # without a prebuilt folder (a laptop, the tests): when the files were last written here, at most hourly


def _bulk_file(name):
    from fastapi.responses import FileResponse
    folder = os.environ.get("TALLY_PREBUILT_DIR", "")
    if not folder:
        import tempfile
        folder = os.path.join(tempfile.gettempdir(), "tally-bulk-" + str(abs(hash(db.DB_PATH))))
        if time.time() - _bulk["at"] > 3600 or not os.path.exists(os.path.join(folder, name)):
            bulk_write(folder)
            _bulk["at"] = time.time()
    path = os.path.join(folder, name)
    if not os.path.exists(path):
        raise HTTPException(503, "the bulk files are being prepared; try again in a few minutes")
    return FileResponse(path, media_type="text/csv; charset=utf-8", headers=OPEN)


@app.get("/data/numbers.csv")
def data_numbers():
    fetched("bulk")
    return _bulk_file("numbers.csv")


@app.get("/data/history.csv")
def data_history():
    fetched("bulk")
    return _bulk_file("history.csv")


@app.get("/n/{mid}")
@app.get("/n/{mid}/{slug}")
def public_number(mid: int, request: Request, slug: str = "", range: str = "all", period: str = ""):
    m = core.metric(mid)
    if not m:
        gone = db.one("SELECT to_path FROM gone WHERE id=?", (mid,))
        if gone:  # a number that was taken out of the record: its address leads to the nearest thing that is still kept
            return RedirectResponse(gone["to_path"], status_code=301)
        raise HTTPException(404, "no such number")
    into = core.folded_into(m)
    if into:  # one batch of a series: the series' page has it, with every other batch
        return RedirectResponse(pp.number_path(into), status_code=301)
    return RedirectResponse(pp.number_path(m) + ("?" + request.url.query if request.url.query else ""), status_code=301)  # /n/<id> is the short permanent link


def _on_day(text):
    """A YYYY-MM-DD day that is real and not in the future, or None."""
    try:
        return text if text and datetime.strptime(text, "%Y-%m-%d") and text <= db.now()[:10] else None
    except (ValueError, TypeError):
        return None


def _number_page(m, request, range, period):
    mid = m["id"]
    if _human(request):
        db.count("INSERT INTO views(day,metric_id,n) VALUES(?,?,1) ON CONFLICT(day,metric_id) DO UPDATE SET n=n+1", (db.now()[:10], mid))  # a counter: never waits on a busy database
    t = tile(m, None)
    pick, per = None, None
    if m.get("period"):  # a number counted per month or quarter: the page can show any period it has
        keys = core.periods(m)
        pick = next((k for k in keys if k[:7] == period[:7]), keys[0])
        per = {"tabs": [(k, core.period_label(m["period"], k, short=True), k == pick) for k in keys[:12]], "label": core.period_label(m["period"], pick),
               "current": pick == keys[0], "value": core.count_value(mid, pick) if pick != keys[0] else None}
    if not t["live"]:
        ev = {"locked": True}
    elif m["kind"] == "count":
        cond, vals = core.period_sql(m, pick)
        ev = {"entries": db.q("SELECT title,url,date,value FROM entries WHERE metric_id=? AND held_out=0" + cond + " ORDER BY COALESCE(date, first_seen_at) DESC, id DESC", (mid,) + vals)}
    else:
        ev = {"observation": None if publication.pending(mid) else core.latest_obs(mid)}
    sub = pp.subject(m)
    related = [tile(core.metric(i), None) for i in pp.groups().get(sub, []) if i != mid]
    live = recipes.live(m)
    versions = [(r["created_at"], f"v{r['version']}") for r in db.q("SELECT version, created_at FROM recipes WHERE metric_id=? AND version>1 AND status IN ('live','superseded') ORDER BY version", (mid,))]
    series = _public_series(m, t)
    day = _on_day(request.query_params.get("on"))
    return HTMLResponse(pp.number_page(m, t, ev, related, series, range if range in ("90d", "1y", "5y", "all") else "all", live, versions, _comparable(m), per, _rank_of(mid), sector_ranks=_rank_lookup()["sector"].get(mid, []),
                                       asked=core.value_on(m, series, day) if day else None))


_comparables = {}  # kind -> (when, the numbers of that kind with the longest histories)


def _comparables_all(limit=8):
    """{kind: the numbers of that kind with the longest histories}, for every kind at once (prebuild.py)."""
    out = {}
    for r in db.q("SELECT m.id, m.title, m.company, s.n FROM metrics m JOIN (SELECT metric_id, COUNT(*) n FROM observations WHERE seeded=0 AND value IS NOT NULL "
                  "GROUP BY metric_id HAVING n>=2) s ON s.metric_id=m.id WHERE m.title LIKE '% · %' ORDER BY s.n DESC, m.id"):
        rows = out.setdefault(r["title"].split(" · ", 1)[1], [])
        if len(rows) < 4 * limit + 1:
            rows.append(r)
    return out


def _comparable(m, limit=8):
    """Other subjects' numbers of the same kind (same words after the dot) that have a history to draw: [(metric, subject)].
    The list for a kind is worked out once every fifteen minutes: with a thousand listed companies filing the same figure,
    counting every one's points on each page view was most of the page's time."""
    if " · " not in m["title"]:
        return []
    kind = m["title"].split(" · ", 1)[1]
    pre = _prebuilt("comparables")
    if pre is not None and kind in pre:
        return [(r, pp.subject(r)) for r in pre[kind] if r["id"] != m["id"] and pp.subject(r) != pp.subject(m)][:limit]
    kept = _comparables.get((db.DB_PATH, kind))
    if not kept or time.time() - kept[0] > 900:
        rows = db.q("SELECT m.id, m.title, m.company, s.n FROM metrics m JOIN (SELECT metric_id, COUNT(*) n FROM observations WHERE metric_id IN "
                    "(SELECT id FROM metrics WHERE title LIKE ?) AND seeded=0 AND value IS NOT NULL GROUP BY metric_id HAVING n>=2) s ON s.metric_id=m.id "
                    "ORDER BY s.n DESC, m.id LIMIT ?", ("% · " + kind, 4 * limit + 1))
        kept = _comparables[(db.DB_PATH, kind)] = (time.time(), rows)
    return [(r, pp.subject(r)) for r in kept[1] if r["id"] != m["id"] and pp.subject(r) != pp.subject(m)][:limit]


@app.get("/compare")
def public_compare(a: int, b: int):
    ma, mb = core.metric(a), core.metric(b)
    if not ma or not mb or a == b:
        raise HTTPException(404, "pick two different numbers to compare")
    ta, tb = tile(ma, None), tile(mb, None)
    # Any two numbers can be put on one chart, so these addresses are endless and thin: people may open them, search engines need not keep them.
    return HTMLResponse(pp.compare_page(ma, mb, ta, tb, _public_series(ma, ta), _public_series(mb, tb), [(m, s) for m, s in _comparable(ma) if m["id"] != b]),
                        headers={"X-Robots-Tag": "noindex, follow"})


@app.get("/c/{slug}")
def public_subject(slug: str):
    for name, ids in pp.groups().items():
        if pp.slug(name) == slug:
            ms = {i: core.metric(i) for i in ids}
            tk = db.one("SELECT alias FROM aliases WHERE subject=? AND kind='ticker'", (name,))
            return HTMLResponse(pp.subject_page(name, [tile(ms[i], None) for i in ids], ms, {i: core.series(i) for i in ids}, _rivals(name, ms), tk["alias"].upper() if tk else None,
                                                industry=_industry(name) or _country_block(name) or _state_block(name), info=taxonomy.of(name),
                                                alternatives=(_alternatives().get(name) or {}).get("ok", False)))
    al = db.one("SELECT subject FROM aliases WHERE alias=?", (slug.replace("-", " "),))  # a company's former or shorter name
    if al and pp.slug(al["subject"]) != slug and al["subject"] in pp.groups():
        return RedirectResponse(f'/c/{pp.slug(al["subject"])}', status_code=301)
    raise HTTPException(404, "nothing tracked under that name yet")


def _rivals(name, ms, limit=4):
    """Other subjects worth putting side by side with this one: see _closest."""
    return _closest(name, limit)


_subject_slugs = {"key": object(), "m": {}}


def _subject_rows(name):
    """A subject's numbers, found by its address. The address -> subject index is built once per build of pp.groups():
    looking it up by slugging every subject on every call took a third of the CPU of a crawl (2026-12-03)."""
    key = pp._groups["key"]  # read before the build it names, so a rebuild in between only costs another index
    g = pp.groups()
    if _subject_slugs["key"] != key:
        m = {}
        for n in g:
            m.setdefault(pp.slug(n), n)  # the first subject with this address, as the old scan found it
        _subject_slugs.update(key=key, m=m)
    n = _subject_slugs["m"].get(name)
    if n is None or n not in g:
        return None, []
    out = []
    for i in g[n]:
        m = core.metric(i)
        out.append((m, tile(m, None), db.one("SELECT COUNT(*) n FROM observations WHERE metric_id=? AND seeded=0 AND value IS NOT NULL", (i,))["n"]))
    return n, out


def _pair_key(a, b):
    return tuple(sorted((pp.slug(a), pp.slug(b))))


def _indexed_pairs():
    """The comparisons offered to search engines: those people search for by name (CLASSIC) and those Google has already shown
    in the last four weeks. On 2026-11-29 Google had indexed one in five of the 1,661 comparisons made from likeness alone
    ("discovered, currently not indexed" for most of the rest): they stay served, linked and followed, marked noindex. Listed
    peers in an industry (_peer_pairs) are offered too: people search them head to head."""
    keys = {_pair_key(a, b) for a, b in CLASSIC} | {_pair_key(a, b) for a, b in _peer_pairs()}
    for r in db.q("SELECT DISTINCT path FROM gsc_rows WHERE impressions>0 AND path LIKE '/vs/%' AND day>=?", (growth._ago(28),)):
        parts = r["path"].split("/")
        if len(parts) >= 4:
            keys.add(tuple(sorted(parts[2:4])))
    return keys


@app.get("/vs/{a}/{b}")
def versus(a: str, b: str):
    na, ra = _subject_rows(a)
    nb, rb = _subject_rows(b)
    if not na or not nb or na == nb:
        raise HTTPException(404, "pick two different companies to compare")
    return HTMLResponse(pp.versus_page(na, nb, ra, rb), headers={} if _pair_key(na, nb) in _indexed_pairs() else {"X-Robots-Tag": "noindex, follow"})


def _of_kind(rows, name, kind):
    """The one number of this kind that is about the company itself (not one of its products), or None."""
    mine = [m for m, t, n in rows if pp.slug(pp.kind(m)) == kind and pp.subject(m) == name and m["title"].split(" · ")[0] == name]
    return mine[0] if len(mine) == 1 else None


@app.get("/vs/{a}/{b}/{kind}")
def versus_kind(a: str, b: str, kind: str):
    """One kind of number for two companies, on one chart: /vs/anthropic/openai/annual-revenue."""
    na, ra = _subject_rows(a)
    nb, rb = _subject_rows(b)
    ma, mb = (_of_kind(ra, na, kind), _of_kind(rb, nb, kind)) if na and nb and na != nb else (None, None)
    if not ma or not mb:
        raise HTTPException(404, "no such comparison")
    ta, tb = tile(ma, None), tile(mb, None)
    return HTMLResponse(pp.compare_page(ma, mb, ta, tb, _public_series(ma, ta), _public_series(mb, tb), named=pp.versus_kind_path(na, nb, pp.kind(ma))))


@app.get("/c/{slug}/card.png")
def subject_card(slug: str):
    got = _cards.get(("c", slug))
    if got and time.time() - got[0] < 3600:
        return RawResponse(got[1], media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
    for name, ids in pp.groups().items():
        if pp.slug(name) == slug:
            ts = [t for t in (tile(core.metric(i), None) for i in ids) if t["value"] is not None][:4]
            rows = [(t["title"].split(" · ")[-1], " ".join(x for x in pp.fmt(t["value"], t["unit"]) if x)) for t in ts]
            return RawResponse(_card(("c", slug), lambda: cards.board(name, rows)), media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
    raise HTTPException(404, "nothing tracked under that name yet")


@app.get("/c/{slug}/alternatives")
def public_alternatives(slug: str, request: Request, range: str = "all", period: str = ""):
    """The companies (projects, model makers) like this one, nearest in size first, side by side: /c/databricks/alternatives.
    Offered to search engines when it has ALT_MIN alternatives on ALT_SHARED shared figures; otherwise served, marked noindex."""
    if pp.paths()["by_path"].get(f"/c/{slug}/alternatives"):  # a number that measures "alternatives" keeps its address
        return public_number_page(slug, "alternatives", request, range, period)
    for name in pp.groups():
        if pp.slug(name) == slug:
            got = _alternatives().get(name)
            if not got:
                break
            return HTMLResponse(pp.alternatives_page(name, got, _catalog(), taxonomy.of(name)), headers={} if got["ok"] else {"X-Robots-Tag": "noindex, follow"})
    raise HTTPException(404, "no alternatives tracked for that name yet")


@app.get("/c/{slug}/{name}/{year}")
def public_number_year(slug: str, name: str, year: int, request: Request):
    """One year of a number's history: /c/anthropic/valuation-at-ipo/2025."""
    path = f"/c/{slug}/{name}"
    mid = pp.paths()["by_path"].get(path)
    m = core.metric(mid) if mid else None
    if not m:
        old = db.one("SELECT metric_id FROM paths WHERE path=?", (path,))
        m = core.metric(old["metric_id"]) if old else None
        if not m:
            raise HTTPException(404, "no such number")
        return RedirectResponse(f"{pp.number_path(m)}/{year}", status_code=301)
    t = tile(m, None)
    series = _public_series(m, t)
    today = db.now()[:10]
    if not series or not (int(series[0]["at"][:4]) <= year <= int(today[:4])) or core.folded_into(m):
        raise HTTPException(404, "the record of this number does not cover that year")
    asked = core.value_on(m, series, min(f"{year}-12-31", today))
    ev = {"observation": None if publication.pending(m["id"]) else core.latest_obs(m["id"])} if m["kind"] != "count" else {"entries": []}
    html = pp.number_page(m, t, ev, [], series, "all", recipes.live(m), [], _comparable(m), None, _rank_of(m["id"]), sector_ranks=_rank_lookup()["sector"].get(m["id"], []), asked=asked, year=year)
    return HTMLResponse(html, headers={} if (m["id"], year) in _indexed_years() else {"X-Robots-Tag": "noindex, follow"})


@app.get("/c/{slug}/{name}")
def public_number_page(slug: str, name: str, request: Request, range: str = "all", period: str = ""):
    """A number's page, at /c/<whose it is>/<what it measures>. An address the number used to have leads to its current one."""
    path = f"/c/{slug}/{name}"
    mid = pp.paths()["by_path"].get(path)
    m = core.metric(mid) if mid else None
    query = "?" + request.url.query if request.url.query else ""
    if not m:
        old = db.one("SELECT metric_id FROM paths WHERE path=?", (path,))
        m = core.metric(old["metric_id"]) if old else None
        if not m or pp.number_path(m) == path:
            raise HTTPException(404, "no such number")
        return RedirectResponse(pp.number_path(m) + query, status_code=301)
    into = core.folded_into(m)
    if into:  # one batch of a series: the series' page has it, with every other batch
        return RedirectResponse(pp.number_path(into), status_code=301)
    return _number_page(m, request, range, period)


_catalog_cache = {"at": 0.0, "rows": {}}
PER_PAGE = 100
CATALOG_VIEW_MIN = 5  # a filtered view of the catalog is offered to search engines when it holds at least this many numbers; one that only repeats a wider view is not


def _catalog():
    """{number id: (subject, what it measures, value as shown, day of that value, has a history to chart, value)}. Site-wide: prebuilt.
    The file's name changes with the rows' shape, so an older file is never read as the new one."""
    return _kept(_catalog_cache, "rows", 1800, _catalog0, "catalog2")


def _catalog0():
    """The catalog's table, from two reads of the points: each number's latest value, and which have a history to chart.
    Worked out per request, the history check alone took 0.7 seconds a page at 42,000 numbers."""
    last = {r["metric_id"]: r for r in db.q("SELECT metric_id, value, MAX(as_of) as_of FROM observations WHERE value IS NOT NULL GROUP BY metric_id")}
    charted = core.charted_ids()
    out = {}
    for m in db.q(f"SELECT id, title, company, unit, kind FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id"):
        r = last.get(m["id"])
        value = r["value"] if r else None
        if m["kind"] == "count" and r is not None:
            value = core.count_value(m["id"]) if db.one("SELECT 1 x FROM entries WHERE metric_id=?", (m["id"],)) else None
        if publication.pending(m["id"]):
            value = None
        txt, unit = pp.fmt(value, m["unit"])
        out[m["id"]] = (pp.subject(m), pp.what(m), (txt + (" " + unit if unit else "")) if txt else "", (r["as_of"] or "")[:10] if r and txt else "", m["id"] in charted, value)
    return out


_catalog_ix = {"of": None}


def _catalog_index():
    """The catalog cut by type and category: {(type or "", category or ""): [number ids, by subject then title]}, with the counts.
    Worked out again only when the catalog or the taxonomy is replaced, so a filtered page reads one short list."""
    cat, tax = _catalog(), taxonomy.get()
    if _catalog_ix["of"] != (id(cat), id(tax)):
        kinds, cats = tax["subjects"], tax["cats"]
        by, views = {}, {}
        for mid in sorted(cat, key=lambda i: (cat[i][0].lower(), cat[i][1].lower())):
            t, c = (kinds.get(cat[mid][0]) or {}).get("type") or "private", cats.get(mid, "other")
            by.setdefault((t, c), []).append(mid)
            for v in ((t, c), (t, ""), ("", c), ("", "")):  # every view a filter can ask for, each already in order
                views.setdefault(v, []).append(mid)
        per = {}
        for r in cat.values():
            c = per.setdefault(r[0], [0, 0])
            c[0] += 1
            c[1] += r[4]
        subjects = sorted(((n, c, h) for n, (c, h) in per.items()), key=lambda x: (-x[2], -x[1], x[0].lower()))  # (subject, numbers, with a history)
        _catalog_ix.update(of=(id(cat), id(tax)), views=views, counts={k: len(v) for k, v in by.items()}, subjects=subjects)
    return _catalog_ix


# The hub pages, one per kind of subject: (address, types, columns). A column is (key, heading, the figures it shows, how a
# subject with several of them is summed up). The first column is the default order.
HUBS = {"companies": (("listed", "private"), (("revenue", "Revenue", ("annual revenue",), "first"), ("income", "Net income", ("annual net income",), "first"),
                                              ("assets", "Total assets", ("total assets",), "first"),
                                              ("valuation", "Valuation", ("market capitalization", "latest valuation", "valuation at ipo", "valuation at acquisition"), "first"),
                                              ("funding", "Funding raised", ("total funding raised",), "first"))),
        "countries": (("country",), (("gdp", "GDP", ("gdp",), "first"), ("population", "Population", ("population",), "first"), ("per-capita", "GDP per capita", ("gdp per capita",), "first"),
                                     ("growth", "GDP growth", ("gdp growth",), "first"), ("inflation", "Inflation", ("inflation rate",), "first"),
                                     ("unemployment", "Unemployment", ("unemployment rate",), "first"))),
        "states": (("state",), (("population", "Population", ("population",), "first"), ("gdp", "Real GDP (2017 $)", ("real gdp",), "first"),
                                ("income", "Income per person", ("per capita personal income",), "first"), ("household", "Median household income", ("median household income",), "first"),
                                ("unemployment", "Unemployment", ("unemployment rate",), "first"))),
        "projects": (("project",), (("stars", "GitHub stars", ("github stars",), "first"), ("npm", "npm weekly", ("npm downloads, weekly",), "first"),
                                    ("pypi", "PyPI weekly", ("pypi downloads, weekly",), "first"), ("crates", "crates.io weekly", ("crates.io downloads, weekly",), "first"),
                                    ("docker", "Docker pulls", ("docker hub pulls",), "first"))),
        "models": (("model",), (("downloads", "Downloads, 30 days", ("hugging face downloads, monthly",), "sum"), ("likes", "Likes", ("hugging face likes",), "sum"),
                                ("models", "Models", ("hugging face downloads, monthly",), "count")))}
HUB_SCALE = {("states", "population"): 1e3, ("states", "gdp"): 1e6}  # FRED gives a state's people in thousands and its GDP in millions: the hub shows them whole
HUB_PER_PAGE = 100
_hub_ix = {"of": None}


def _hub_rows():
    """{hub: [(subject, {column: value})]} from the catalog and the taxonomy, worked out again only when either is replaced.
    A model maker's downloads are the sum over its models; anyone else's figure is its own number of that kind."""
    cat, tax = _catalog(), taxonomy.get()
    if _hub_ix["of"] != (id(cat), id(tax)):
        kinds = tax["subjects"]
        figures = {}  # subject -> {what, lower case: [values]}
        for r in cat.values():
            if r[5] is not None:
                figures.setdefault(r[0], {}).setdefault(r[1].lower(), []).append(r[5])
        out = {}
        for hub, (types, cols) in HUBS.items():
            rows = []
            for name, info in kinds.items():
                if info["type"] not in types:
                    continue
                have, vals = figures.get(name, {}), {}
                for key, _, whats, how in cols:
                    got = next((have[w] for w in whats if w in have), None)
                    if got:
                        vals[key] = (sum(got) if how == "sum" else len(got) if how == "count" else got[0]) * HUB_SCALE.get((hub, key), 1)
                rows.append((name, vals))
            out[hub] = rows
        _hub_ix.update(of=(id(cat), id(tax)), rows=out)
    return _hub_ix["rows"]


def _hub(hub, sort, page):
    types, cols = HUBS[hub]
    keys = [c[0] for c in cols]
    if sort and sort != "name" and sort not in keys:
        raise HTTPException(404, "no such order")
    sort = sort or keys[0]
    rows = _hub_rows()[hub]
    if sort == "name":
        rows = sorted(rows, key=lambda r: r[0].lower())
    else:  # largest first; those without the figure after, by name
        rows = sorted(rows, key=lambda r: (sort not in r[1], -(r[1].get(sort) or 0), r[0].lower()))
    pages = max(1, -(-len(rows) // HUB_PER_PAGE))
    if page < 1 or page > pages:
        raise HTTPException(404, "no such page")
    ranked = {n.lower(): sl for n, sl, _ in _rankings()}
    key = (lambda w: state_ranking(w).lower()) if hub == "states" else (lambda w: w)  # a state's unemployment rate ranks among states, not countries
    links = [(heading, f"/top/{ranked[key(w)]}") for _, heading, whats, how in cols if how != "count" for w in whats[:1] if key(w) in ranked]  # each column's own ranking
    shown = [(n, taxonomy.of(n), v) for n, v in rows[(page - 1) * HUB_PER_PAGE:page * HUB_PER_PAGE]]
    return HTMLResponse(pp.hub_page(hub, cols, shown, sort, page, pages, len(rows), links))


@app.get("/companies")
def public_companies(sort: str = "", page: int = 1):
    return _hub("companies", sort, page)


@app.get("/countries")
def public_countries(sort: str = "", page: int = 1):
    return _hub("countries", sort, page)


@app.get("/states")
def public_states(sort: str = "", page: int = 1):
    return _hub("states", sort, page)


@app.get("/projects")
def public_projects(sort: str = "", page: int = 1):
    return _hub("projects", sort, page)


@app.get("/models")
def public_models(sort: str = "", page: int = 1):
    return _hub("models", sort, page)


@app.get("/numbers")
def public_index(type: str = "", cat: str = "", page: int = 1):
    """Every number, filterable by what its subject is and what it measures (?type=country&cat=economy): each filtered view is
    its own address, for sharing and for search engines."""
    if (type and type not in taxonomy.TYPE_LABEL) or (cat and cat not in taxonomy.CATEGORY_LABEL):
        raise HTTPException(404, "no such filter")
    ix, rows = _catalog_index(), _catalog()
    ids = ix["views"].get((type, cat), [])
    pages = max(1, -(-len(ids) // PER_PAGE))
    if page < 1 or page > pages:
        raise HTTPException(404, "no such page")
    shown = [(i, pp.number_path({"id": i})) + rows[i] for i in ids[(page - 1) * PER_PAGE:page * PER_PAGE]]
    subjects = ix["subjects"] if not type and not cat and page == 1 else None  # the whole catalog's first page keeps its list of every subject, the way in to all of them
    return HTMLResponse(pp.numbers_page(shown, type, cat, ix["counts"], page, pages, len(ids), subjects))


def _major_changes(ids, limit=80):
    """Changes that moved a number, newest first, for the given metric ids."""
    if not ids:
        return []
    rows = db.q("SELECT c.id, c.metric_id, c.before, c.after, c.kind, c.note, c.at, m.title, m.kind AS metric_kind, m.unit FROM changes c JOIN metrics m ON m.id=c.metric_id "
                f"WHERE c.metric_id IN ({','.join('?' * len(ids))}) AND COALESCE(c.status,'accepted')='accepted' ORDER BY c.at DESC, c.id DESC LIMIT 400", tuple(ids))
    return [c for c in rows if publication.visible_change(c) and core.is_major(c["kind"], c["before"], c["after"], c["metric_kind"])][:limit]


def _public_ids():
    return sorted(r["metric_id"] for r in db.q("SELECT metric_id FROM board_items WHERE user=?", (FEATURED,)))  # the featured numbers


@app.get("/changes")
def public_changes():
    return HTMLResponse(pp.changes_page(_major_changes(_public_ids())))


_pre = {}  # name -> (file time, contents) of what prebuild.py last wrote
_pre_locks = {}  # name -> held by the one thread reading that file again
_pre_locks_guard = threading.Lock()


def _prebuilt(name):
    """What prebuild.py, a separate process on its own timer, last worked out for this list, or None when it has not (no
    TALLY_PREBUILT_DIR, or no file yet). Building these lists inside the web process competed with every page for the
    interpreter: at 37,000 numbers each took ten seconds or more. Read again only when the file changes, and by one thread
    while the others go on serving the copy in hand. Unguarded, every request thread that saw a new file read a copy of its
    own at the same moment (7 of the 20 MB rankings file, +330 MB); the allocator kept each peak, and with prebuild every ten
    minutes the app grew 0.5 GB an hour under a crawl until it was recycled (2026-11-30)."""
    folder = os.environ.get("TALLY_PREBUILT_DIR", "")
    if not folder:
        return None
    path = os.path.join(folder, name + ".pkl")
    try:
        at = os.stat(path).st_mtime
    except OSError:
        return None
    hit = _pre.get(name)
    if hit and hit[0] == at:
        return hit[1]
    with _pre_locks_guard:
        lock = _pre_locks.setdefault(name, threading.Lock())
    if not lock.acquire(blocking=hit is None):  # another thread is reading the new file: the copy in hand will do meanwhile
        return hit[1]
    try:
        hit = _pre.get(name)
        if hit and hit[0] == at:  # read by the thread this one waited for
            return hit[1]
        import pickle
        try:
            with open(path, "rb") as f:
                got = pickle.load(f)
        except Exception:  # a half-written or older file: fall back to working it out here
            return hit[1] if hit else None
        _pre[name] = (at, got)
        return got
    finally:
        lock.release()


def _kept(cache, field, ttl, build, name=None):
    if name:
        got = _prebuilt(name)
        if got is not None:
            return got
    return _kept_here(cache, field, ttl, build)


def _kept_here(cache, field, ttl, build):
    """cache[field], worked out by build() at most every ttl seconds. Only the very first build is waited for; after that a stale
    copy is served while a new one is built on its own thread, one at a time. These are the site-wide lists (rankings, the
    week's moves, which companies are alike) whose cost grows with the catalog: at 16,000 numbers, a few seconds each."""
    if not cache[field]:
        with cache.setdefault("_lock", threading.Lock()):
            if not cache[field]:
                cache.update({field: build(), "at": time.time()})
    elif time.time() - cache["at"] > ttl and cache.setdefault("_lock", threading.Lock()).acquire(blocking=False):
        def rebuild():
            try:
                cache.update({field: build(), "at": time.time()})
            finally:
                cache["_lock"].release()
        threading.Thread(target=rebuild, daemon=True).start()
    return cache[field]


_week = {"at": 0.0, "html": ""}


def _moved_this_week(limit=36):
    """Numbers whose value differs from what it was seven days ago. A number first read this week has nothing to be compared with and is left out.
    Events (a round, a price change) come first, newest first; then the day-to-day numbers that moved by 2% or more, biggest first."""
    now = datetime.now(timezone.utc)
    cut = (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events, drifts = [], []
    for m in db.q(f"SELECT * FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id"):
        if m.get("period"):  # a count kept per month or quarter climbs through its period: that is not news
            continue
        pts = core.series(m["id"])
        before = [p for p in pts if p["at"] <= cut]
        if not before or not pts or pts[-1]["value"] == before[-1]["value"] or pts[-1]["at"] <= cut:
            continue
        if any(pp.seam(a, b) and a["value"] != b["value"] for a, b in zip(pts, pts[1:]) if b["at"] > cut):
            continue  # its past from the source and Tally's first reading disagree: that is not a move
        old, new = before[-1]["value"], pts[-1]["value"]
        pct = abs(new - old) / abs(old) * 100 if old else 0
        steps = core.stepped(m)
        if not steps and pct < 2:
            continue
        size = pp.fmt(abs(new - old), m["unit"])[0] if pct < 1 else f"{pct:.1f}%" if pct < 10 else f"{pct:,.0f}%"
        chip = f'<span class="chip {"up" if new > old else "down"}">{"▲" if new > old else "▼"} {pp.esc(size)} · this week</span>'
        (events if steps else drifts).append({"m": m, "pts": pts, "chip": chip, "pct": pct, "at": next(p["at"] for p in pts if p["at"] > cut)})
    cards = (sorted(events, key=lambda c: c["at"], reverse=True) + sorted(drifts, key=lambda c: -c["pct"]))[:limit]
    for c in cards:
        c["t"] = tile(c["m"], None)
    return [c for c in cards if c["t"]["value"] is not None], now - timedelta(days=7), now


@app.get("/this-week")
def public_week():
    return HTMLResponse(_kept(_week, "html", 1800, lambda: pp.moved_page(*_moved_this_week()), "week"))  # it reads every number's history


@app.get("/feed.xml")
def public_feed():
    return RawResponse(pp.atom(_major_changes(_public_ids(), 50), "Tally: what changed", "/feed.xml"), media_type="application/atom+xml")


_ranks = {"at": 0.0, "rows": []}


def _rankings():
    """Curated recipes with at least three companies that have a value: name, slug, ranked tiles. Kept for five minutes."""
    return _kept(_ranks, "rows", 1800, _rankings0, "rankings")  # a ranking moves when a figure is filed: half an hour is fresh enough, and each build costs seconds


_rank_index = {"of": None, "overall": {}, "sector": {}, "subject": {}}


def _rank_lookup():
    """Lookups over the rankings, rebuilt when they are: {number id: (place, how many, name, slug)} overall, {number id:
    [(industry title, industry slug, place, how many, figure name, figure slug)]}, and {subject: same list}. A number page
    used to walk every ranking entry (37,000) to find its place."""
    ranks, sectors = _rankings(), _sector_rankings()
    if _rank_index["of"] != (id(ranks), id(sectors)):
        overall, by_id, by_subject = {}, {}, {}
        for name, sl, ts in ranks:
            for i, t in enumerate(ts):
                overall.setdefault(t["id"], (i + 1, len(ts), name, sl))
        for title, gs, n, sl, rows in sectors:
            for i, t in enumerate(rows):
                row = (title, gs, i + 1, len(rows), n, sl)
                by_id.setdefault(t["id"], []).append(row)
                by_subject.setdefault(pp.subject(t), []).append(row + (t["id"],))
        _rank_index.update({"of": (id(ranks), id(sectors)), "overall": overall, "sector": by_id, "subject": by_subject})
    return _rank_index


def _rank_of(mid):
    """(place, how many, ranking name, ranking slug) for a number that sits in a ranking, else None."""
    return _rank_lookup()["overall"].get(mid)


def _country_block(name, peers=12):
    """For a country: its place in each country ranking (GDP, population...) and the countries nearest it by GDP, as links."""
    places, gdp = [], None
    for n, sl, ts in _rankings():
        if n.lower() not in COUNTRY:
            continue
        for i, t in enumerate(ts):
            if pp.subject(t) == name:
                places.append((n, f"/top/{sl}", i + 1, len(ts)))
                if n.lower() == "gdp":
                    gdp = (ts, i)
                break
    if not places:
        return None
    first = ("gdp", "gdp per capita", "population", "gdp growth", "inflation rate", "unemployment rate")
    places.sort(key=lambda x: first.index(x[0].lower()) if x[0].lower() in first else len(first))
    near = []
    if gdp:
        ts, i = gdp
        near = [pp.subject(t) for t in ts[max(0, i - peers // 2):i + peers // 2 + 1] if pp.subject(t) != name][:peers]
    return {"title": "countries", "slug": "", "places": places, "peers": near}


def _state_block(name, peers=12):
    """For a US state: its place in each state ranking (population, real GDP, unemployment...) and the states nearest it by
    population, as links. Read from the rankings already built, never from the numbers."""
    places, pop = [], None
    for n, sl, ts in _rankings():
        what = STATE_RANK.get(n.lower())
        if not what:
            continue
        for i, t in enumerate(ts):
            if pp.subject(t) == name:
                places.append((what, f"/top/{sl}", i + 1, len(ts)))
                if what == "population":
                    pop = (ts, i)
                break
    if not places:
        return None
    first = [what for _, what, *_ in free_sources.STATE_SERIES]
    places.sort(key=lambda x: (x[0] != "population", first.index(x[0]) if x[0] in first else len(first)))
    near = []
    if pop:
        ts, i = pop
        near = [pp.subject(t) for t in ts[max(0, i - peers // 2):i + peers // 2 + 1] if pp.subject(t) != name][:peers]
    return {"title": "US states", "slug": "", "places": places, "peers": near}


def _industry(name, peers=12):
    """For a listed company: its industry, its place in each of that industry's rankings, and the companies nearest it in size
    there, as links (subject_page). None for a company outside the industries Tally ranks."""
    rows = _rank_lookup()["subject"].get(name)
    if not rows:
        return None
    title, gs = rows[0][0], rows[0][1]
    mine = [r for r in rows if r[1] == gs]
    places = [(r[4], f"/top/{r[5]}/{gs}", r[2], r[3]) for r in mine]
    lead = next((r for r in mine if r[4].lower() in ("annual revenue", "total assets")), mine[0])  # peers by size, on the figure most file
    ranking = next(rs for t, g, n, sl, rs in _sector_rankings() if g == gs and sl == lead[5])
    i = lead[2] - 1
    near = [pp.subject(t) for t in ranking[max(0, i - peers // 2):i + peers // 2 + 1] if pp.subject(t) != name][:peers]
    return {"title": title, "slug": gs, "places": places, "peers": near}


FILED = tuple(what for what, *_ in free_sources.STOCK_NUMBERS) + ("market capitalization",)  # every figure read from SEC filings ranks listed companies
COUNTRY = tuple(what.lower() for _, what, *_ in free_sources.WORLD_BANK)  # every World Bank indicator ranks countries


def state_ranking(what):
    """The name of the ranking of states by a figure: 'unemployment rate' -> 'unemployment rate (US states)'. Apart from the
    country ranking of the same figure, which the World Bank's numbers fill."""
    return f"{what} (US states)"


STATE_RANK = {state_ranking(what).lower(): what for _, what, _, _, ranked in free_sources.STATE_SERIES if ranked}  # ranking name -> figure
REGISTRY = {"hugging face downloads, monthly": ("Hugging Face downloads, monthly", "models"), "hugging face likes": ("Hugging Face likes", "models"),
            "crates.io downloads, weekly": ("crates.io downloads, weekly", "crates"), "docker hub pulls": ("Docker Hub pulls", "images")}  # open-source registries rank what they hold


RANK_FIELDS = ("id", "title", "question", "unit", "value", "previous", "as_of", "live", "source_url", "_ipo", "_joins")


def _rankings0():
    names = {t["title"].replace("{company} · ", "").lower(): t["title"].replace("{company} · ", "") for t in TEMPLATES if t.get("pack", "company") == "company"}
    names |= {"npm downloads, weekly": "npm downloads, weekly", "pypi downloads, weekly": "PyPI downloads, weekly"}
    names |= {n: n for n in FILED}  # the filings' figures of listed companies
    names |= {what.lower(): what for _, what, *_ in free_sources.WORLD_BANK}  # countries, by the World Bank's indicators
    names |= {k: n for k, (n, _) in REGISTRY.items()}  # models, crates and images, by their registries' counts
    names |= {k: state_ranking(what) for k, what in STATE_RANK.items()}  # US states, by their FRED series
    by = {}
    new_since = (datetime.now(timezone.utc) - timedelta(days=core.MIN_DAYS)).strftime("%Y-%m-%d")
    for m in db.q("SELECT * FROM metrics WHERE title LIKE '% · %'"):
        tid = m["title"].split(" · ", 1)[1].strip().lower()  # by what the number is, whether it came from a pack or was asked for
        if free_sources.state_of(m["skill"]):  # a state stands among states only: its population is not a country's
            tid = state_ranking(tid).lower()
        if tid in names and (m.get("curated") or (m.get("created_at") or "") < new_since):  # a number someone just created earns its place in a ranking after two weeks
            t = tile(m, None)
            if t["value"] is not None:
                by.setdefault(tid, []).append(t)
    # A company that has gone public is no longer valued by its last private round: from the day of its offering its place
    # in the valuation ranking is held by what it was valued at when it listed, and it is marked as listed.
    for m in db.q("SELECT * FROM metrics WHERE lower(title) LIKE '% · valuation at ipo'"):
        t = tile(m, None)
        if t["value"] is None:
            continue
        who = pp.subject(t)
        rounds = by.setdefault("latest valuation", [])
        last = next((x for x in rounds if pp.subject(x) == who), None)
        if not last or (t.get("as_of") or "") >= (last.get("as_of") or ""):
            pts = core.series(m["id"])
            day = next((p["at"] for i, p in enumerate(pts) if all(q["value"] == pts[-1]["value"] for q in pts[i:])), t.get("as_of") or "")[:10]  # the day the offering's valuation was first stated
            by["latest valuation"] = [x for x in rounds if pp.subject(x) != who] + [t | {"_ipo": day, "_joins": [last["id"]] if last else []}]
    # Once listed, a company is worth what the market says: its market capitalization, where the record has one, takes over
    # from the offering's valuation, so private and listed companies stand in one ranking.
    for t in list(by.get("market capitalization", [])):
        who = pp.subject(t)
        rounds = by.setdefault("latest valuation", [])
        last = next((x for x in rounds if pp.subject(x) == who), None)
        by["latest valuation"] = [x for x in rounds if pp.subject(x) != who] + [t | {"_ipo": (last or {}).get("_ipo") or "listed", "_joins": ([last["id"]] + (last.get("_joins") or [])) if last else []}]
    out = []
    for tid, ts in by.items():
        if len(ts) >= 3:
            ts.sort(key=lambda t: -t["value"])
            out.append((names[tid], pp.slug(names[tid]), ts))
    free = ("github stars", "npm downloads, weekly", "pypi downloads, weekly") + tuple(REGISTRY)  # numbers anyone can get elsewhere go last
    out = [(n, sl, [{k: t[k] for k in RANK_FIELDS if k in t} for t in ts]) for n, sl, ts in out]  # what a ranking shows: 62 MB with every sparkline, at 37,000 numbers
    return sorted(out, key=lambda x: (2 if x[0].lower() in free else 1 if x[0].lower() in FILED + COUNTRY or x[0].lower() in STATE_RANK else 0, -len(x[2])))  # the filings' figures after the private-company ones, which nobody else keeps


@app.get("/top")
def public_top():
    return HTMLResponse(pp.top_index([(n, sl, len(ts), pp.shown(ts[0])) for n, sl, ts in _rankings()]))


_replays = {}
REPLAY_TOP = 60  # a replay follows the leaders: with a thousand listed companies in a ranking, rebuilding everyone's past was the cost


def _replay(sl, ts):
    """A ranking's history as frames (race.frames), from what a signed-out visitor may see. Kept for ten minutes."""
    import race
    kept = _replays.get(sl)
    if not kept or time.time() - kept[0] > 600:
        def past(t):  # a listed company's line is its private rounds, then its valuation at the offering
            pts = [(p["at"], p["value"]) for p in _public_series(core.metric(t["id"]), t)]
            first = min((d for d, _ in pts), default="9")
            for i in t.get("_joins") or []:  # what the company was valued at before this figure begins
                b = core.metric(i)
                more = [(p["at"], p["value"]) for p in _public_series(b, tile(b, None)) if p["at"] < first]
                pts += more
                first = min([first] + [d for d, _ in more])
            return pts
        rows = [(pp.subject(t), pp.number_path(t), past(t)) for t in ts]
        f = race.frames(rows)
        listed = {pp.subject(t): ("1900-01-01" if t["_ipo"] == "listed" else t["_ipo"]) for t in ts if t.get("_ipo")}
        for r in (f or {}).get("rows", []):
            if r["n"] in listed:
                r["ipo"] = listed[r["n"]]
        for r in (f or {}).get("rows", []):  # the colour people know the company by, where one is set
            c = brand.KNOWN.get(r["n"].lower())
            if c and c != brand.NEUTRAL:
                r["c"] = c
        kept = _replays[sl] = (time.time(), f)
    return kept[1]


SECTOR_MIN = 5  # companies an industry needs on a figure before it has its own ranking


_sectors_cache = {"at": 0.0, "rows": []}


def _sector_rankings():
    """[(industry title, industry slug, figure name, figure slug, ranked tiles)]: each figure filed with the SEC, ranked within
    each industry (free_sources.SECTORS) that has at least SECTOR_MIN companies on it ("largest banks by total assets")."""
    return _kept(_sectors_cache, "rows", 1800, _sector_rankings0, "sectors")


def _sector_rankings0():
    codes = {}
    for r in db.q("SELECT subject, sic FROM sectors"):
        codes[r["subject"]] = r["sic"]
    out = []
    for n, sl, ts in _rankings():
        if n.lower() not in FILED:
            continue
        for title, gs, sics in free_sources.SECTORS:
            rows = [t for t in ts if codes.get(pp.subject(t)) in sics]
            if len(rows) >= SECTOR_MIN:
                out.append((title, gs, n, sl, rows))
    return out


@app.get("/top/{slug}")
def public_top_one(slug: str):
    for n, sl, ts in _rankings():
        if sl == slug:
            within = [(title, gs, len(rows)) for title, gs, _, s2, rows in _sector_rankings() if s2 == sl]
            if n.lower() in STATE_RANK:  # "States ranked by unemployment rate"
                return HTMLResponse(pp.top_page(STATE_RANK[n.lower()], sl, ts, _replay(sl, ts[:REPLAY_TOP]), noun="states"))
            return HTMLResponse(pp.top_page(n, sl, ts, _replay(sl, ts[:REPLAY_TOP]), sectors=within, noun="countries" if n.lower() in COUNTRY else REGISTRY[n.lower()][1] if n.lower() in REGISTRY else "companies"))
    raise HTTPException(404, "no such ranking yet")


@app.get("/top/{slug}/{group}")
def public_top_sector(slug: str, group: str):
    for title, gs, n, sl, rows in _sector_rankings():
        if sl == slug and gs == group:
            return HTMLResponse(pp.top_page(n, sl, rows, None, who=title, group=gs))
    raise HTTPException(404, "no such ranking yet")


@app.get("/embed/top/{slug}")
def top_embed(slug: str):
    for n, sl, ts in _rankings():
        if sl == slug and _replay(sl, ts[:REPLAY_TOP]):
            return HTMLResponse(pp.race_embed(n, sl, _replay(sl, ts[:REPLAY_TOP]), ts[0]["unit"]), headers={"Cache-Control": "public, max-age=600"})
    raise HTTPException(404, "no replay for that ranking yet")


# ---------- a board anyone can open: the owner shares a link, the reader can copy it ----------
def _shared_ids(token):
    o = db.one("SELECT id FROM users WHERE share_token=?", (token,)) if token and len(token) >= 12 else None
    if not o:
        raise HTTPException(404, "This board is no longer shared")
    return o, [r["metric_id"] for r in db.q("SELECT metric_id FROM board_items WHERE user=? AND muted=0 ORDER BY rowid", (o["id"],))]


@app.get("/b/{token}")
def shared_board(token: str):
    owner, ids = _shared_ids(token)
    live = set(ids)  # a shared board shows what its owner sees; the evidence behind each number follows the reader's own access
    return HTMLResponse(pp.board_page(token, [tile(core.metric(i), None, live) for i in ids]))


@app.get("/b/{token}/changes")
def shared_changes(token: str):
    _, ids = _shared_ids(token)
    return HTMLResponse(pp.changes_page(_major_changes(ids), f"/b/{token}/changes", "What changed on this board", "Numbers on this shared board that moved recently.").replace(
        '<meta name="twitter:card"', '<meta name="robots" content="noindex"><meta name="twitter:card"', 1))


@app.get("/b/{token}/feed.xml")
def shared_feed(token: str):
    _, ids = _shared_ids(token)
    return RawResponse(pp.atom(_major_changes(ids, 50), "Tally: changes on a shared board", f"/b/{token}/feed.xml"), media_type="application/atom+xml")


class Alerts(BaseModel):
    url: str = ""


@app.post("/api/alerts")
def set_alerts(body: Alerts, request: Request):
    """Send changes on my board to a Slack or Discord channel. An empty url turns alerts off."""
    u = need_user(request)
    url = body.url.strip()
    if url and not url.startswith(core.WEBHOOK_HOSTS):
        raise HTTPException(400, "Paste a Slack or Discord incoming-webhook address (it starts with https://hooks.slack.com/ or https://discord.com/api/webhooks/).")
    db.run("UPDATE users SET webhook_url=? WHERE id=?", (url or None, u["id"]))
    if url and not core.post_webhook(url, f"Tally alerts are on. Changes on your board will be posted here.\n{pp.SITE}/app"):
        db.run("UPDATE users SET webhook_url=NULL WHERE id=?", (u["id"],))
        raise HTTPException(400, "That address did not accept a test message, so alerts were not turned on.")
    return {"on": bool(url)}


@app.post("/api/board/share")
def share_board(request: Request):
    u = need_user(request)
    tok = db.one("SELECT share_token FROM users WHERE id=?", (u["id"],))["share_token"]
    if not tok:
        tok = secrets.token_urlsafe(12)
        db.run("UPDATE users SET share_token=? WHERE id=?", (tok, u["id"]))
    return {"path": f"/b/{tok}", "url": f"{pp.SITE}/b/{tok}"}


@app.post("/api/board/unshare")
def unshare_board(request: Request):
    u = need_user(request)
    db.run("UPDATE users SET share_token=NULL WHERE id=?", (u["id"],))
    return {"ok": True}


class CopyBoard(BaseModel):
    token: str


@app.post("/api/board/copy")
def copy_board(body: CopyBoard, request: Request):
    u = need_user(request)
    _, ids = _shared_ids(body.token)
    for i in ids:
        core.follow(u["id"], i)
    return {"added": len(ids)}


_pairs_cache = {"at": 0.0, "rows": []}


_alike_cache = {"at": 0.0, "rows": {}}
# Comparisons people look for by name. Listed when the record has both sides, whatever the scoring below would pick.
CLASSIC = [("Coca-Cola", "PepsiCo"), ("Visa", "Mastercard"), ("Home Depot", "Lowe's"), ("McDonald's", "Starbucks"), ("Walmart", "Target"),
           ("Costco", "Walmart"), ("United Parcel Service", "FedEx"), ("Netflix", "Disney"), ("Ford Motor", "General Motors"), ("Intel", "AMD"),
           ("Uber", "Lyft"), ("Booking Holdings", "Expedia Group"), ("Airbnb", "Booking Holdings"), ("PayPal", "Block"), ("Salesforce", "Oracle"),
           ("Adobe", "Salesforce"), ("Delta Air Lines", "United Airlines"), ("Chevron", "ExxonMobil"), ("Comcast", "Charter Communications"),
           ("Verizon Communications", "AT&T"), ("AT&T", "T-Mobile US"), ("Procter & Gamble", "Colgate-Palmolive"), ("Johnson & Johnson", "Pfizer"),
           ("Amazon", "Walmart"), ("Apple", "Microsoft"), ("Microsoft", "Alphabet"), ("Meta", "Alphabet"), ("Tesla", "Ford Motor"),
           ("Bank of America", "JPMorgan Chase"), ("Goldman Sachs Group", "Morgan Stanley"), ("Boeing", "Lockheed Martin"), ("Nvidia", "Intel"),
           ("OpenAI", "Anthropic"), ("OpenAI", "Mistral AI"), ("OpenAI", "Perplexity"), ("Anthropic", "Mistral AI"), ("Mistral AI", "Cohere"), ("Anthropic", "Cohere"),
           ("Cursor", "Lovable"), ("Cursor", "Replit"), ("Lovable", "Replit"), ("Cursor", "Cognition"), ("Figma", "Canva"), ("Databricks", "Snowflake"),
           ("Stripe", "Brex"), ("Stripe", "Rippling"), ("Perplexity", "Glean"), ("Hugging Face", "Mistral AI"), ("ElevenLabs", "Runway"), ("Scale AI", "Mercor"),
           ("LangChain", "LlamaIndex"), ("Supabase", "Vercel"), ("Vercel", "Cloudflare"), ("Linear", "Notion"), ("Airtable", "Notion"), ("Zapier", "n8n"),
           ("Groq", "Cohere"), ("Tailscale", "Cloudflare"), ("NVIDIA", "AMD"), ("Microsoft", "Alphabet"), ("Datadog", "Snowflake")]
_HEAD = ("latest valuation", "total funding raised", "annual revenue", "github stars", "employee count", "headcount")


NEAR, KEEP_ALIKE = 40, 12   # neighbours by size looked at per headline number, and the most alike kept per subject


def _alike():
    """For every subject: {other: (kinds of number shared, how far apart in size)}, for at most KEEP_ALIKE others. Size is the
    gap, in powers of ten, on the first headline number both have, so a company is put beside ones of its own scale and not
    beside whichever comes first in the alphabet. Only the NEAR closest in size on each headline number are compared (with
    thousands of listed companies sharing the same fifteen figures, comparing every pair was millions of comparisons, nearly
    all kept); a subject with no headline number is compared with every other."""
    return _kept(_alike_cache, "rows", 3600, _alike0, "alike")


def _alike0():
    import bisect
    import heapq
    import itertools
    import math
    groups = pp.groups()
    rows = {r["id"]: r for r in db.q("SELECT * FROM metrics")}  # read once: one query per number was most of the build
    last = {}  # the latest value of the headline numbers only, each through the index (core.latest_obs)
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
    ladder = {k: sorted((h[k], n) for n, h in head.items() if k in h) for k in _HEAD}  # every subject on each headline number, by size
    # A subject with no headline number is compared with every other, but all of those are 9.0 apart (no size in common), so
    # only the kinds of number shared tell them apart, then the name. Thousands of subjects have one of a few hundred sets of
    # kinds: work out, once per set, the KEEP_ALIKE + 1 others sharing the most with it (one more, for the subject itself),
    # instead of comparing every pair of subjects (at 73,000 numbers, tens of millions of comparisons and most of the build).
    by_set = {}
    for n in sorted(kinds):
        by_set.setdefault(frozenset(kinds[n]), []).append(n)  # each list in name order
    best_for_set = {}

    def best_for(s):
        if s not in best_for_set:
            level = {}
            for t, names in by_set.items():
                shared = len(s & t)
                if shared >= 3:
                    level.setdefault(shared, []).append(names)
            picked = []
            for shared in sorted(level, reverse=True):
                picked += [(n, shared) for n in itertools.islice(heapq.merge(*level[shared]), KEEP_ALIKE + 1 - len(picked))]
                if len(picked) > KEEP_ALIKE:
                    break
            best_for_set[s] = picked
        return best_for_set[s]

    out = {}
    for a in kinds:
        if not head[a]:
            out[a] = {b: (shared, 9.0) for b, shared in best_for(frozenset(kinds[a])) if b != a}
            if len(out[a]) > KEEP_ALIKE:
                out[a].pop(next(reversed(out[a])))
            continue
        cands = set()
        for k, v in head[a].items():
            i = bisect.bisect_left(ladder[k], (v, a))
            cands.update(n for _, n in ladder[k][max(0, i - NEAR):i + NEAR + 1])
        near = {}
        for b in cands:
            shared = len(kinds[a] & kinds[b]) if a != b else 0
            if shared >= 3:
                near[b] = (shared, next((abs(head[a][k] - head[b][k]) for k in _HEAD if k in head[a] and k in head[b]), 9.0))
        out[a] = dict(sorted(near.items(), key=lambda x: (x[1][1] > 1.0, -x[1][0], x[1][1], x[0]))[:KEEP_ALIKE])
    return out


def _closest(name, limit, alike=None, _names=None):
    """The subjects worth putting beside this one: those it is searched against by name first, then the most alike."""
    near = (alike or _alike()).get(name, {})
    names = _names or {n.lower(): n for n in pp.groups()}
    first = [names[y.lower()] for x, y in CLASSIC + [(b, a) for a, b in CLASSIC] if x.lower() == name.lower() and y.lower() in names]
    rest = sorted((b for b in near if b not in first), key=lambda b: (near[b][1] > 1.0, -near[b][0], near[b][1], b))
    return (first + rest)[:limit]


def _pairs(per=3):
    """Comparison pages worth listing: each subject with the few others most like it, and the comparisons people search for
    by name. One address per pair, names in alphabetical order. Kept for an hour."""
    return _kept(_pairs_cache, "rows", 3600, lambda: _pairs0(per), "pairs")


def _pairs0(per):
    alike = _alike()
    names = _names_by_lower(pp.groups())
    out = set()
    for a in alike:
        for b in _closest(a, per, alike, names):
            out.add(tuple(sorted((a, b), key=pp.slug)))
    return sorted(out)


PEER_TOP, PEER_NEAR, PEER_SHARED = 50, 2, 6  # per industry: the largest companies paired, peers each, SEC figures both must have
PEER_BY_ASSETS = ("banks", "insurance", "reits")  # industries sized by total assets: a bank's "revenue" is not its size
PEER_HEAD = ("annual revenue", "annual net income", "total assets")  # the figures people search a head-to-head for: "x vs y revenue"
SEC_FIGURES = tuple(what for what, *_ in free_sources.STOCK_NUMBERS)
_peers_cache = {"at": 0.0, "rows": {}}


def _peer_pairs():
    """{(a, b): the PEER_HEAD figures both have}: listed companies people compare head to head ("visa vs mastercard"), offered
    for the index beside CLASSIC. Comparisons picked by likeness alone were one in five indexed (2026-11-29); these are each
    industry's largest companies, each beside the two nearest it in size. Worked out by prebuild.py from the rankings."""
    return _kept(_peers_cache, "rows", 3600, _peer_pairs0, "peers")


def _peer_pairs0():
    import math
    have = {}  # subject -> the SEC figures it has a value for, from the rankings (each holds every company with a value)
    for n, sl, ts in _rankings():
        if n in SEC_FIGURES:
            for t in ts:
                have.setdefault(pp.subject(t), set()).add(n)
    out = {}
    for title, gs, n, sl, rows in _sector_rankings():
        if n != ("total assets" if gs in PEER_BY_ASSETS else "annual revenue"):
            continue
        ranked, seen = [], set()  # largest first, one place per company, sizes above zero
        for t in rows:
            s = pp.subject(t)
            if s not in seen and t["value"] and t["value"] > 0:
                seen.add(s)
                ranked.append((s, math.log10(t["value"])))
        for i, (a, va) in enumerate(ranked[:PEER_TOP]):
            near = sorted(ranked[max(0, i - PEER_NEAR):i] + ranked[i + 1:i + 1 + PEER_NEAR], key=lambda x: (abs(x[1] - va), x[0]))[:PEER_NEAR]
            for b, _ in near:
                if len(have.get(a, set()) & have.get(b, set())) >= PEER_SHARED:
                    out[tuple(sorted((a, b), key=pp.slug))] = tuple(k for k in PEER_HEAD if k in have[a] and k in have[b])
    return dict(sorted(out.items()))


# The alternatives pages (/c/<subject>/alternatives): the subjects nearest one in kind and size, on one table of the figures
# most of them share. Searched for by name ("alternatives to databricks": 571 impressions at position 5 in November 2026, met
# by a thin page). Worked out by prebuild.py: picking them reads every subject's figures.
ALT_MIN, ALT_MAX, ALT_SHARED, ALT_GAP, ALT_COLS_MAX = 6, 12, 3, 1.5, 4  # an indexed page: ALT_MIN alternatives on ALT_SHARED figures; at most ALT_GAP powers of ten apart
VALUE_LISTED = ("market capitalization", "valuation at ipo", "latest valuation", "valuation at acquisition")  # what a company is worth: the market's figure once listed
VALUE_PRIVATE = ("latest valuation", "valuation at ipo", "valuation at acquisition", "market capitalization")
# column -> (heading, the figures it shows, how a subject with several is summed up). "value" shows VALUE_LISTED or VALUE_PRIVATE by each row's type.
ALT_COLS = {"value": ("Valuation", VALUE_PRIVATE, "first"), "funding": ("Funding raised", ("total funding raised",), "first"),
            "round": ("Latest round", ("latest round size",), "first"), "revenue": ("Revenue", ("annual revenue",), "first"),
            "income": ("Net income", ("annual net income",), "first"), "assets": ("Total assets", ("total assets",), "first"),
            "headcount": ("Headcount", ("headcount", "employee count"), "first"), "stars": ("GitHub stars", ("github stars",), "first"),
            "npm": ("npm weekly", ("npm downloads, weekly",), "first"), "pypi": ("PyPI weekly", ("pypi downloads, weekly",), "first"),
            "crates": ("crates.io weekly", ("crates.io downloads, weekly",), "first"), "docker": ("Docker pulls", ("docker hub pulls",), "first"),
            "downloads": ("Downloads, 30 days", ("hugging face downloads, monthly",), "sum"), "likes": ("Likes", ("hugging face likes",), "sum"),
            "models": ("Models", ("hugging face downloads, monthly",), "count")}
# subject type -> (types its alternatives may be, columns in the order offered, figures that measure size in the order tried)
ALT_FAMILY = {"private": (("private", "listed"), ("value", "funding", "round", "revenue", "headcount"), ("value", "funding", "revenue")),
              "listed": (("listed", "private"), ("revenue", "income", "value", "assets"), ("revenue", "value", "assets")),
              "project": (("project",), ("stars", "npm", "pypi", "crates", "docker"), ("stars", "npm", "pypi", "crates", "docker")),
              "model": (("model",), ("downloads", "likes", "models"), ("downloads", "likes"))}
_alt_cache = {"at": 0.0, "rows": {}}


def _alternatives():
    """{subject: {"type", "alts": [names, nearest first], "by": {alt: the size column it was measured on}, "cols": [columns
    shared], "cells": {name: {column: (number id or None, value)}}, "ok": offered for the index}} for every company, project
    and model maker with at least one alternative. Who is an alternative: those people search it against by name (CLASSIC);
    then, for a listed company, its industry's companies nearest in size (sectors, _peer_pairs) and, short of ALT_MIN, the
    most alike (_alike); for anyone else the most alike and the nearest in size on the same kind of number. Each within
    ALT_GAP powers of ten on the first size figure both have, nearest first. Read from the catalog's values, never the points."""
    return _kept(_alt_cache, "rows", 3600, _alternatives0, "alternatives")


def _alternatives0():
    import bisect
    import math
    cat, tax = _catalog(), taxonomy.get()
    types = {n: s["type"] for n, s in tax["subjects"].items() if s["type"] in ALT_FAMILY}
    have = {}  # subject -> {figure, lower case: [(number id, value)]}
    for mid, r in sorted(cat.items()):
        if r[5] is not None and r[0] in types:
            have.setdefault(r[0], {}).setdefault(r[1].lower(), []).append((mid, r[5]))

    def cell(n, key):
        _, whats, how = ALT_COLS[key]
        if key == "value":
            whats = VALUE_LISTED if types[n] == "listed" else VALUE_PRIVATE
        got = next((have[n][w] for w in whats if w in have.get(n, {})), None)
        if not got:
            return None
        return (None, float(sum(v for _, v in got))) if how == "sum" else (None, float(len(got))) if how == "count" else got[0]

    size = {}
    for n, t in types.items():
        for key in ALT_FAMILY[t][2]:
            c = cell(n, key)
            if c and c[1] > 0:
                size.setdefault(n, {})[key] = math.log10(c[1])

    def gap(a, b):
        """(how far apart in powers of ten, on which column), on the first size figure both have; (None, None) when none."""
        for key in ALT_FAMILY[types[a]][2]:
            if key in size.get(a, {}) and key in size.get(b, {}):
                return abs(size[a][key] - size[b][key]), key
        return None, None

    sic, office = {}, {}  # a listed company's industry code and the SEC office that reviews it ("06 Technology")
    for r in db.q("SELECT subject, sic, office FROM sectors"):
        sic[r["subject"]], office[r["subject"]] = r["sic"], r["office"]
    group = lambda n, t: (t, "sic", sic.get(n), "office", office.get(n)) if t == "listed" else (t,)
    ladder = {}  # (group, size column) -> [(log size, subject)]: each type's, each industry code's and each office's, by size
    for n, t in types.items():
        g = group(n, t)
        for key, v in size.get(n, {}).items():
            for part in ([("sic", g[2]), ("office", g[4])] if t == "listed" else [(t,)]):
                if part[-1]:
                    ladder.setdefault((part, key), []).append((v, n))
    for rows in ladder.values():
        rows.sort()

    def neighbours(a, part):
        """The ALT_MAX subjects either side of a in size, in its ladders for part, on each of its size figures."""
        got = set()
        for key in ALT_FAMILY[types[a]][2]:
            rows = ladder.get((part, key)) if key in size.get(a, {}) else None
            if rows:
                i = bisect.bisect_left(rows, (size[a][key], a))
                got.update(n for _, n in rows[max(0, i - ALT_MAX):i + ALT_MAX + 1])
        return got
    names = _names_by_lower(pp.groups())
    classic = {}
    for x, y in CLASSIC + [(b, a) for a, b in CLASSIC]:
        if x.lower() in names and y.lower() in names:
            classic.setdefault(names[x.lower()], []).append(names[y.lower()])
    partners = {}
    for a, b in _peer_pairs():
        partners.setdefault(a, set()).add(b)
        partners.setdefault(b, set()).add(a)
    alike = _alike()
    out = {}
    for a, t in types.items():
        if a not in have:
            continue
        kinds, order, _ = ALT_FAMILY[t]
        fits = lambda b: b != a and types.get(b) in kinds and b in have

        def near(pool):
            got = [(g, b) for b in set(pool) if fits(b) for g, _ in [gap(a, b)] if g is not None and g <= ALT_GAP]
            return [b for _, b in sorted(got)]
        first = list(dict.fromkeys(b for b in classic.get(a, []) if fits(b)))
        if t == "listed":  # its industry first, then its industry code, then the SEC office's other companies: never a drug wholesaler beside Apple
            ind = _industry(a, 2 * ALT_MAX)
            picked = near(set(ind["peers"] if ind else ()) | partners.get(a, set()) | (neighbours(a, ("sic", sic[a])) if sic.get(a) else set()))
            for wider in (lambda: neighbours(a, ("office", office[a])) if office.get(a) else set(), lambda: set() if office.get(a) else set(alike.get(a, {}))):
                if len(first) + len(picked) < ALT_MIN:
                    picked += [b for b in near(wider()) if b not in picked]
        else:
            picked = near(set(alike.get(a, {})) | neighbours(a, (t,)))
        alts = (first + [b for b in picked if b not in first])[:ALT_MAX]
        if not alts:
            continue
        g = {b: gap(a, b) for b in alts}
        alts.sort(key=lambda b: (g[b][0] is None, g[b][0] or 0, b))  # nearest first; a rival people name with no size to compare goes last
        cols = [k for k in order if cell(a, k) and 2 * sum(1 for b in alts if cell(b, k)) >= len(alts)][:ALT_COLS_MAX]
        by = {b: g[b][1] for b in alts if g[b][1]}
        cells = {}
        for n in [a] + alts:
            for k in set(cols) | ({by[n]} if n in by else set()):
                c = cell(n, k)
                if c:
                    cells.setdefault(n, {})[k] = c
        out[a] = {"type": t, "alts": alts, "by": by, "cols": cols, "cells": cells, "ok": len(alts) >= ALT_MIN and len(cols) >= ALT_SHARED}
    return out


def alternatives_path(name):
    return f"{pp.subject_path(name)}/alternatives"


def _changed():
    """{number id: the day it last took a new value}: what the site map tells crawlers, so a re-read that found nothing new is not news."""
    out = {r["id"]: (r["created_at"] or "")[:10] for r in db.q("SELECT id, created_at FROM metrics")}
    for r in db.q("SELECT metric_id, MAX(at) at FROM changes WHERE COALESCE(status,'accepted')='accepted' GROUP BY metric_id"):
        if r["at"] and r["at"][:10] > out.get(r["metric_id"], ""):
            out[r["metric_id"]] = r["at"][:10]
    return out


YEAR_POINTS = int(os.environ.get("TALLY_YEAR_POINTS", "3"))
_years = {"at": 0.0, "set": set()}


def _sec_years_held():
    """SEC figures added on or after this time keep their year pages out of the index for now: four quarters a year over
    fifteen years made 40,000 year pages at once for 6,000 numbers (2026-11-29). They are released in steps, by moving this
    time (settings key sec_years_held_from), once Google is seen indexing the numbers' own pages (growth.coverage)."""
    return (db.one("SELECT v FROM settings WHERE k='sec_years_held_from'") or {}).get("v") or "2026-11-28T22:30:00Z"


def _indexed_years():
    """{(number id, year)} whose year page is offered to search engines: a year with at least YEAR_POINTS dated values of its
    own, or one Google already shows. On 2026-11-26 year pages were 7,164 of the site map's 9,938 addresses, most of them one
    or two values long, while Google showed the whole site about a thousand times a day: thin pages spend the crawl and the
    site's standing. The others are still served, linked and followed, marked noindex. Kept for fifteen minutes."""
    got = _prebuilt("years")
    if got is not None:
        return got
    if time.time() - _years["at"] < 900 and _years["at"]:
        return _years["set"]
    held = {r["id"] for r in db.q("SELECT id FROM metrics WHERE skill LIKE 'free|sec|%' AND created_at>=?", (_sec_years_held(),))}
    out = {(r["id"], int(r["y"])) for r in db.q("SELECT metric_id id, substr(as_of,1,4) y FROM observations WHERE seeded=0 AND value IS NOT NULL "
                                                 "GROUP BY metric_id, y HAVING COUNT(*)>=?", (YEAR_POINTS,)) if r["id"] not in held}
    shown = {r["path"] for r in db.q("SELECT DISTINCT path FROM gsc_rows WHERE impressions>0 AND path GLOB '/c/*/*/[0-9][0-9][0-9][0-9]'")}
    if shown:
        for p, mid in pp.paths()["by_path"].items():
            for y in range(2000, int(db.now()[:4]) + 1):
                if f"{p}/{y}" in shown:
                    out.add((mid, y))
    _years.update(at=time.time(), set=out)
    return out


def _gsc_totals():
    """The clicks and impressions numbers on /growth, after a Search Console read (as `setup_demo.py gsc` does by hand)."""
    for what in ("clicks", "impressions"):
        r = db.one("SELECT id FROM metrics WHERE skill=?", (f"free|tally|{what}",))
        if r:
            core.record_direct(core.metric(r["id"]), free_sources.read(f"free|tally|{what}"), "monitor")


I18N_NUMBERS = int(os.environ.get("TALLY_I18N_NUMBERS", "2000"))
_i18n_top = {"at": 0.0, "set": None, "db": None}


def top_set():
    """(number ids, subject slugs) whose pages have translations (i18n.py): the I18N_NUMBERS numbers people read most here
    (views) and Google shows most (gsc_rows), over ninety days, the subjects of those numbers, any subject page Google
    shows, and every country and US state with all of its numbers. Site-wide: prebuilt (prebuild.py), else worked out here at most every half hour, off the request."""
    got = _prebuilt("i18n")
    if got is not None:
        return got
    if _i18n_top["db"] != db.DB_PATH:
        _i18n_top.update(set=None, db=db.DB_PATH, at=0.0)
    return _kept_here(_i18n_top, "set", 1800, _top_set0)


def _top_set0():
    _i18n_top["db"] = db.DB_PATH
    since = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")
    groups = pp.groups()
    whose = {i: name for name, ids in groups.items() for i in ids}  # only numbers with a page of their own (not a folded batch)
    by_path = pp.paths()["by_path"]
    score, shown = {}, set()
    for r in db.q("SELECT metric_id, SUM(n) n FROM views WHERE day>=? GROUP BY metric_id", (since,)):
        if r["metric_id"] in whose:
            score[r["metric_id"]] = score.get(r["metric_id"], 0) + (r["n"] or 0)
    for r in db.q("SELECT path, SUM(impressions) i, SUM(clicks) c FROM gsc_rows WHERE day>=? AND impressions>0 GROUP BY path", (since,)):
        p = re.sub(r"^(/c/[^/]+/[^/]+)/\d{4}$", r"\1", r["path"] or "")  # a year page counts for its number
        mid = by_path.get(p)
        if mid in whose:
            score[mid] = score.get(mid, 0) + (r["i"] or 0) + 10 * (r["c"] or 0)
        elif p.count("/") == 2 and p.startswith("/c/"):
            shown.add(p[3:])
    ids = sorted(score, key=lambda i: (-score[i], i))[:I18N_NUMBERS]
    # every country and state, with every number of its own: their local names are what people search for (德国 GDP, PIB de
    # Alemania), and the pages name them so (i18n.place)
    kinds = taxonomy.get()["subjects"]
    geo = {n for n in groups if (kinds.get(n) or {}).get("type") in taxonomy.GEOGRAPHIC}
    ids = frozenset(ids) | {i for i, n in whose.items() if n in geo}
    slugs = frozenset({pp.slug(whose[i]) for i in ids} | (shown & {pp.slug(n) for n in groups}) | {pp.slug(n) for n in geo})
    return ids, slugs


i18n.set_top(top_set)


SHARD = 40000
_sitemap = {"at": 0.0, "files": {}}
_sitemap_lock = threading.Lock()


@app.get("/sitemap.xml")
def sitemap():
    files = _sitemaps()
    body = ('<?xml version="1.0" encoding="UTF-8"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<sitemap><loc>{pp.SITE}/sitemaps/{name}.xml</loc>{f'<lastmod>{d}</lastmod>' if (d := max((x for _, x in urls), default='')) else ''}</sitemap>"
                      for name, urls in files.items()) + "</sitemapindex>")
    return RawResponse(body, media_type="application/xml", headers={"Cache-Control": "public, max-age=900"})


@app.get("/sitemaps/{name}.xml")
def sitemap_file(name: str):
    urls = _sitemaps().get(name)
    if urls is None:
        raise HTTPException(404, "no such site map")
    return RawResponse(_urlset(urls), media_type="application/xml", headers={"Cache-Control": "public, max-age=900"})


def _sitemap_parts():
    """The site map's addresses by kind: hub pages, subjects, comparisons, numbers, year pages. Separate files let Search
    Console report how much of each kind Google keeps, the figure each growth stage is judged by (doc/growth-1000x.md)."""
    changed = _changed()
    groups = pp.groups()
    of = lambda name: max((changed.get(i, "") for i in groups.get(name, [])), default="")
    today = db.now()[:10]
    urls = [("/", today), ("/numbers", today), ("/companies", today), ("/countries", today), ("/states", today), ("/projects", today), ("/models", today), ("/changes", today), ("/this-week", today), ("/corrections", today), ("/growth", today), ("/findings", today), ("/coverage", today), ("/findings/ai-hiring", today), ("/findings/open-source-stars", today), ("/findings/ai-valuations", today), ("/findings/ai-revenue", today), ("/agents", today), ("/top", today)] + [(f"/top/{sl}", max((changed.get(t["id"], "") for t in ts), default="")) for _, sl, ts in _rankings()] \
        + [(f"/top/{sl}/{gs}", max((changed.get(t["id"], "") for t in rows), default="")) for _, gs, _, sl, rows in _sector_rankings()]
    counts, views = taxonomy.get()["counts"], {}
    for (t, c), n in counts.items():  # the catalog's filtered views people search for ("countries GDP data"): each type, each category, and the two together
        for v in ((t, ""), ("", c), (t, c)):
            views[v] = views.get(v, 0) + n
    urls += [(pp.numbers_query(t, c), today) for (t, c), n in sorted(views.items())
             if n >= CATALOG_VIEW_MIN and c != "other" and not (t and c and n in (views[(t, "")], views[("", c)]))]
    subjects = [(pp.subject_path(n), of(n)) for n in groups]
    shown = _indexed_pairs()
    peers = _peer_pairs()
    listed = sorted(set(_pairs()) | {p for p in peers if p[0] in groups and p[1] in groups})
    vs = [(pp.versus_path(a, b), max(of(a), of(b))) for a, b in listed if _pair_key(a, b) in shown]
    if peers:  # each listed pair's headline figures have their own pages too ("x vs y revenue"), checked as the page would be
        titles = {r["id"]: r for r in db.q("SELECT id, title, company FROM metrics")}
        own = lambda n: [(titles[i], None, 0) for i in groups.get(n, []) if i in titles]
        for (x, y), kinds in peers.items():
            if x in groups and y in groups:
                rx, ry = own(x), own(y)
                vs += [(pp.versus_kind_path(x, y, k), max(of(x), of(y))) for k in kinds if _of_kind(rx, x, pp.slug(k)) and _of_kind(ry, y, pp.slug(k))]
    names = _names_by_lower(groups)
    for x, y in CLASSIC:  # for the comparisons people search by name, each headline number has its own page
        if x.lower() in names and y.lower() in names:
            x, y = names[x.lower()], names[y.lower()]
            rx, ry = _subject_rows(pp.slug(x))[1], _subject_rows(pp.slug(y))[1]
            for k in _HEAD + ("run-rate revenue",):
                if _of_kind(rx, x, pp.slug(k)) and _of_kind(ry, y, pp.slug(k)):
                    vs.append((pp.versus_kind_path(x, y, k), max(of(x), of(y))))
    numbers = [(pp.number_path(m), changed.get(m["id"], "")) for m in db.q(f"SELECT id, title FROM metrics WHERE NOT ({core.FOLDED}) ORDER BY id")]
    years, indexed = [], _indexed_years()
    many = {r["id"]: r["n"] for r in db.q("SELECT metric_id id, COUNT(DISTINCT substr(as_of,1,4)) n FROM observations WHERE seeded=0 AND value IS NOT NULL GROUP BY metric_id")}
    for r in db.q("SELECT o.metric_id id, substr(o.as_of,1,4) y, m.title, m.update_json FROM observations o JOIN metrics m ON m.id=o.metric_id "
                  f"WHERE o.seeded=0 AND o.value IS NOT NULL AND m.kind='direct' AND NOT ({core.FOLDED}) GROUP BY o.metric_id, y"):
        if not publication.pending(r["id"]) and many.get(r["id"], 0) >= 2 and (r["y"] or "").isdigit() and (r["id"], int(r["y"])) in indexed:  # each year of a number with a past is a page people look for ("langchain github stars 2024")
            years.append((f'{pp.number_path(r)}/{r["y"]}', changed.get(r["id"], "") if r["y"] == today[:4] else ""))
    alts = [(alternatives_path(n), max([of(n)] + [of(b) for b in d["alts"]])) for n, d in sorted(_alternatives().items()) if d["ok"] and n in groups]
    out = {"pages": urls, "subjects": subjects, "compare": vs, "alternatives": alts, "numbers": numbers, "years": years}
    ids, slugs = top_set()
    by_path = pp.paths()["by_path"]
    for code in i18n.OTHER:  # each language's pages in files of their own (pages-zh, subjects-zh, numbers-zh), so Search Console reports each
        out[f"pages-{code}"] = [(i18n.prefixed(u, code), d) for u, d in urls if i18n.translated(u)]
        out[f"subjects-{code}"] = [(i18n.prefixed(u, code), d) for u, d in subjects if u[3:] in slugs]
        out[f"numbers-{code}"] = [(i18n.prefixed(u, code), d) for u, d in numbers if by_path.get(u) in ids]
    return out


def _urlset(urls):
    """A site map file. Every address with translations names each language version, its own included (i18n.sitemap_links)."""
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">'
            + "".join(f"<url><loc>{pp.SITE}{pp.esc(u)}</loc>{f'<lastmod>{d}</lastmod>' if d else ''}{i18n.sitemap_links(u)}</url>" for u, d in urls) + "</urlset>")


def _shards():
    """{file name: addresses}: each kind in files of at most SHARD addresses (the protocol allows 50,000)."""
    out = {}
    for kind, urls in _sitemap_parts().items():
        for i in range(0, len(urls), SHARD):
            out[f"{kind}-{i // SHARD + 1}"] = urls[i:i + SHARD]
    return out


def _sitemap_kinds():
    """{kind of page: [path]} from the site map's files ("numbers-1", "numbers-2" -> "numbers")."""
    out = {}
    for name, urls in _sitemaps().items():
        out.setdefault(name.rsplit("-", 1)[0], []).extend(u for u, _ in urls)
    return out


def _sitemap_body():
    """Every address in one list (tests and tools); crawlers read the index and its files."""
    return _urlset([u for urls in _shards().values() for u in urls])


def _rebuild_sitemaps():
    try:
        _sitemap.update(files=_shards(), at=time.time())
    finally:
        _sitemap_lock.release()


def _sitemaps():
    """The site map's files, rebuilt at most every fifteen minutes. Building them reads every number (13 seconds on the server at
    6,000 numbers), so once there is a copy, a stale one is served while a new one is built on its own thread: no crawler and
    no page waits for it. Only the very first build after a start is waited for. prebuild.py's copy, when there is one, wins."""
    got = _prebuilt("sitemap")
    if got is not None:
        return got
    if not _sitemap["files"]:
        with _sitemap_lock:
            if not _sitemap["files"]:
                _sitemap.update(files=_shards(), at=time.time())
    elif time.time() - _sitemap["at"] > 900 and _sitemap_lock.acquire(blocking=False):  # never two builds at a time
        threading.Thread(target=_rebuild_sitemaps, daemon=True).start()
    return _sitemap["files"]


def _ops(request):
    """The operator or a scheduled agent: only with TALLY_OPS_TOKEN set, and only a request carrying it. Anything else is told the page does not exist."""
    want = os.environ.get("TALLY_OPS_TOKEN", "")
    got = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not want or not secrets.compare_digest(want, got):
        raise HTTPException(404, "not found")


_OPS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}


@app.get("/ops/traffic.json")
def ops_traffic(request: Request, days: int = 7):
    """growth.snapshot() for the operator or a scheduled agent."""
    _ops(request)
    return JSONResponse(growth.snapshot(max(1, min(days, 90))), headers=_OPS)


# The daily reads' questions, answered by a worker on the operator's subscription (llm.py, batchread.py, infra/llm_worker.py).
# The worker starts a pass, then takes questions and hands back answers until the pass has ended. These three keep no
# request thread busy: they only touch the queue in memory.

class LlmAnswer(BaseModel):
    id: int
    text: str | None = None
    error: str | None = None


@app.post("/ops/llm/start")
async def ops_llm_start(request: Request):
    _ops(request)
    llm.take(0)  # the worker is here
    return JSONResponse({"started": batchread.start()} | batchread.state(), headers=_OPS)


@app.post("/ops/llm/take")
async def ops_llm_take(request: Request, n: int = 1):
    _ops(request)
    return JSONResponse({"jobs": llm.take(max(0, min(n, 8)))} | batchread.state(), headers=_OPS)


@app.post("/ops/llm/done")
async def ops_llm_done(request: Request, body: LlmAnswer):
    _ops(request)
    return JSONResponse({"ok": llm.done(body.id, body.text, body.error)}, headers=_OPS)


@app.get("/indexnow.txt")
def indexnow_key():
    import indexnow
    return PlainTextResponse(indexnow.key())


_KEEP_OUT = "Disallow: /api/\nDisallow: /embed/\nDisallow: /track\nDisallow: /request\nDisallow: /app?\n"  # /app?q=<name> is one app address per subject: nothing to read there


@app.get("/robots.txt")
def robots():
    # Googlebot only crawls so many pages a day here (2026-11-30: 40k, half of the catalog still unknown to it), so it is kept to pages
    # that can be found in search: the .json/.md copies of each number stay open to every other reader (assistants read them), not to it.
    # 11-29..12-01 it spent 19k fetches on chart.svg, 12.7k on badges (both only previews in a page's "embed this" box) and 4k on
    # ?range= views of a page, against 25.5k on the pages themselves.
    return PlainTextResponse(f"User-agent: Googlebot\nAllow: /\n{_KEEP_OUT}Disallow: /*.json$\nDisallow: /*.md$\n"
                             "Disallow: /badge/\nDisallow: /n/*/chart.svg\nDisallow: /n/*/history.csv\nDisallow: /*?range=\n\n"
                             f"User-agent: *\nAllow: /\n{_KEEP_OUT}Sitemap: {pp.SITE}/sitemap.xml\n# Agents: see {pp.SITE}/llms.txt\n")


_hiring = {"at": 0.0, "rows": []}


def _hiring_rows():
    """Open roles now and about a year ago, for every company whose job board has a reading from then: [(metric, then, now, times)],
    fastest growing first. 'A year ago' is the reading closest to twelve months before the latest one, at most 75 days off. Kept an hour."""
    if time.time() - _hiring["at"] < 3600 and _hiring["rows"]:
        return _hiring["rows"]
    out = []
    for m in db.q("SELECT * FROM metrics WHERE skill LIKE 'free|jobs|%' OR title LIKE '% · open roles, all teams' OR title LIKE '% · open job postings'"):
        pts = core.series(m["id"])
        if len(pts) < 2 or not pts[-1]["value"]:
            continue
        end = datetime.strptime(pts[-1]["at"][:10], "%Y-%m-%d")
        gap = lambda p: abs((end - datetime.strptime(p["at"][:10], "%Y-%m-%d")).days - 365)
        then = min(pts[:-1], key=gap)
        if gap(then) <= 75 and then["value"] >= 10:  # from a handful of postings any change is a large multiple and says little
            out.append((m, then, pts[-1], pts[-1]["value"] / then["value"]))
    _hiring.update(at=time.time(), rows=sorted(out, key=lambda r: -r[3]))
    return _hiring["rows"]


_stars = {"at": 0.0, "rows": []}


def _stars_rows():
    """GitHub stars now and about a year ago for every tracked project with at least 1,000 stars then: [(metric, then, now, times)],
    fastest growing first. Same rule for 'a year ago' as the hiring finding. Kept an hour."""
    if time.time() - _stars["at"] < 3600 and _stars["rows"]:
        return _stars["rows"]
    out = []
    for m in db.q("SELECT * FROM metrics WHERE skill LIKE 'free|gh|%|stargazers_count'"):
        pts = core.series(m["id"])
        if len(pts) < 2 or not pts[-1]["value"]:
            continue
        end = datetime.strptime(pts[-1]["at"][:10], "%Y-%m-%d")
        gap = lambda p: abs((end - datetime.strptime(p["at"][:10], "%Y-%m-%d")).days - 365)
        then = min(pts[:-1], key=gap)
        if gap(then) <= 75 and then["value"] >= 1000:
            out.append((m, then, pts[-1], pts[-1]["value"] / then["value"]))
    _stars.update(at=time.time(), rows=sorted(out, key=lambda r: -r[3]))
    return _stars["rows"]


_valuations = {"at": 0, "rows": []}


def _stale_ok(cache, build, ttl=3600):
    """Rows from an hourly cache without making a visitor wait for the rebuild: a stale copy is served while one
    background thread rebuilds it. Only the very first call (nothing cached yet) builds inline."""
    if cache["rows"] and time.time() - cache["at"] >= ttl and not cache.get("busy"):
        cache["busy"] = True

        def run():
            try:
                build()
            finally:
                cache["busy"] = False
        threading.Thread(target=run, daemon=True).start()
    return cache["rows"] if cache["rows"] else build()
# Left out of the valuation finding until the record has every round: a missing round overstates the change.
# Names in lower case. Harvey was held on 2026-11-23 until its $5B and $8B rounds were on record.
_VALUATION_HOLD = set()


def _valuation_rows(today=None):
    return _stale_ok(_valuations, _build_valuations) if today is None else _build_valuations(today)


def _build_valuations(today=None):
    """Private companies whose valuation was set again in the past twelve months, with the valuation that stood a year ago:
    [(metric, then, now, times)], biggest multiple first. "Then" is the last valuation on record dated a year or more
    before today; a company with no valuation that old is left out, and so is one with nothing new in the year. Kept an hour."""
    day = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ago = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=365)).strftime("%Y-%m-%d")
    out = []
    for m in db.q("SELECT * FROM metrics WHERE lower(title) LIKE '% · latest valuation'"):
        steps = []
        for p in core.series(m["id"]):
            if p["value"] and (not steps or steps[-1]["value"] != p["value"]):
                steps.append(p)
        before = [p for p in steps if p["at"][:10] <= ago]
        if len(steps) >= 2 and before and steps[-1]["at"][:10] > ago and pp.subject(m).lower() not in _VALUATION_HOLD:
            out.append((m, before[-1], steps[-1], steps[-1]["value"] / before[-1]["value"]))
    rows = sorted(out, key=lambda r: -r[3])
    if today is None:
        _valuations.update(at=time.time(), rows=rows)
    return rows



# How private companies' revenue is reported: each source's own name for it is kept (ARR, run-rate and annualized are not one thing).
_REVENUE = ("arr", "annual recurring revenue", "annual recurring revenue (arr)", "annual recurring revenue (run rate)", "run-rate revenue",
            "annual run-rate revenue", "annualized revenue", "annualized revenue run rate")
_revenues = {"at": 0.0, "rows": []}


def _revenue_rows():
    return _stale_ok(_revenues, _build_revenues)


def _build_revenues():
    """Private companies' reported revenue run-rates: [(metric, first, latest, times)], the largest latest figure first. A company
    needs two different values on record. Kept an hour."""
    out = []
    for m in db.q("SELECT * FROM metrics WHERE title LIKE '% · %' AND (lower(title) LIKE '%revenue%' OR lower(title) LIKE '% · arr')"):
        if m["title"].split(" · ", 1)[1].strip().lower() not in _REVENUE or publication.pending(m["id"]):
            continue
        steps = []
        for p in core.series(m["id"]):
            if p["value"] and (not steps or steps[-1]["value"] != p["value"]):
                steps.append(p)
        if len(steps) >= 2:
            out.append((m, steps[0], steps[-1], steps[-1]["value"] / steps[0]["value"]))
    rows = sorted(out, key=lambda r: -r[2]["value"])
    _revenues.update(at=time.time(), rows=rows)
    return rows

_cover = {"at": 0.0, "sets": []}


def _coverage():
    if time.time() - _cover["at"] > 600:
        valued = {r["metric_id"] for r in db.q("SELECT DISTINCT metric_id FROM observations WHERE value IS NOT NULL")}
        _cover.update(at=time.time(), sets=coverage.table(db.q("SELECT id, title, company FROM metrics WHERE title LIKE '% · %'"), valued))
    return _cover["sets"]


_asked_by = {}  # visitor address -> when they asked, to keep one visitor from taking every research slot


class Ask(BaseModel):
    text: str
    site: str = ""  # left empty by people; a script that fills every field gives itself away
    email: str = ""  # optional: one message when the research is finished


@app.get("/request")
def public_request(q: str = ""):
    """Not an entrance of its own: the search box sends what is not on record here, and the page files it and moves on."""
    if not q.strip():
        return RedirectResponse("/", 302)
    return HTMLResponse(pp.request_page(), headers={"X-Robots-Tag": "noindex"})


@app.post("/api/request")
def api_request(body: Ask, request: Request):
    text = " ".join((body.text or "").split())[:200]
    if body.site or len(text) < 3 or not _human(request) or re.search(r"https?://|<|>", text):
        raise HTTPException(422, "Name a company, or a figure about one, in a few words.")
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
    mine = [t for t in _asked_by.get(ip, []) if t > time.time() - 86400]
    if len(mine) >= 10 or sum(t > time.time() - 3600 for t in mine) >= 4:  # one visitor: four an hour, ten a day; kept in memory only, never stored
        raise HTTPException(429, "That is a lot of research for one day. The ones you asked for are still on their pages; please come back later for more.")
    if len(_asked_by) > 5000:
        _asked_by.clear()
    _asked_by[ip] = mine + [time.time()]
    if db.one("SELECT COUNT(*) n FROM requests WHERE created_at>=?", (db.now()[:10],))["n"] >= 60:
        raise HTTPException(429, "Tally has taken all the requests it can research today. Please come back tomorrow.")
    email = (body.email or "").strip()[:200]
    if email and not re.match(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[A-Za-z]{2,}$", email):
        raise HTTPException(422, "That email address does not look right. Leave it empty to follow the request on its page.")
    same = db.one("SELECT token FROM requests WHERE lower(text)=? AND status IN ('received','researching')", (text.lower(),))
    token = same["token"] if same else secrets.token_urlsafe(9)
    if not same:
        db.run("INSERT INTO requests(token,text,status,created_at,email) VALUES(?,?,?,?,?)", (token, text, "received", db.now(), email or None))
    return {"path": f"/request/{token}"}


def _request_state(r, figures=False):
    st = {"text": r["text"], "status": r["status"], "state": pp.REQUEST_STATES.get(r["status"], r["status"]), "note": r.get("note") or "",
          "steps": json.loads(r.get("steps") or "[]")[-40:], "links": [l for l in (r.get("links") or "").split("\n") if l.startswith("/")]}
    company = next((l[3:] for l in st["links"] if l.startswith("/c/") and "/" not in l[3:]), None)
    if figures and company and r["status"] == "researching":  # the figures already on record, drawn while the rest is still researched
        st["figures"] = []
        for m, t, n in _subject_rows(company)[1]:
            if t.get("value") is not None:
                pts = core.series(m["id"])
                st["figures"].append({"figure": m["title"].split(" · ", 1)[-1], "path": pp.number_path(m), "value": " ".join(x for x in pp.fmt(t["value"], t["unit"]) if x),
                                      "points": len(pts), "spark": pp.spark(pts, 220, 44) if len(pts) > 1 else ""})
    return st


@app.get("/api/request/open")
def api_request_open():
    """How many requests wait for research. A count only: the machine that does the research asks this every few seconds."""
    return {"n": db.one("SELECT COUNT(*) n FROM requests WHERE status='received'")["n"]}


class More(BaseModel):
    text: str


@app.post("/api/request/{token}/more")
def api_request_more(token: str, body: More, request: Request):
    """Continue a finished research with a wish of the reader's own: more figures, another definition, further back. A Pro feature."""
    r = db.one("SELECT * FROM requests WHERE token=?", (token,))
    if not r or r["status"] not in ("delivered", "unverified"):
        raise HTTPException(404, "no finished research under that address")
    fetched("refine_ask")  # how many readers reach for this, signed in or not
    u = viewer(request)
    if not u:
        raise HTTPException(401, "Continuing a research in your own direction is part of Tally Pro. Sign in to go on.")
    if u["plan"] != "pro":
        raise HTTPException(402, "Continuing a research in your own direction is part of Tally Pro.")
    text = " ".join((body.text or "").split())[:300]
    if len(text) < 5 or re.search(r"https?://|<|>", text):
        raise HTTPException(422, "Say in a sentence what to add or change.")
    if db.one("SELECT COUNT(*) n FROM requests WHERE user=? AND created_at>=?", (u["id"], db.now()[:10]))["n"] >= 30:
        raise HTTPException(429, "That is today's allowance of follow-ups. They start again tomorrow.")
    root = r["parent"] or r["id"]
    new = secrets.token_urlsafe(9)
    db.run("INSERT INTO requests(token,text,status,created_at,parent,user,links) VALUES(?,?,?,?,?,?,?)", (new, text, "received", db.now(), root, u["id"], r.get("links")))
    return {"path": f"/request/{new}"}


@app.get("/request/{token}.json")
def api_request_state(token: str):
    r = db.one("SELECT * FROM requests WHERE token=?", (token,))
    if not r:
        raise HTTPException(404, "no such request")
    return JSONResponse(_request_state(r, figures=True), headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})


@app.get("/request/{token}")
def public_request_status(token: str):
    r = db.one("SELECT * FROM requests WHERE token=?", (token,))
    if not r:
        raise HTTPException(404, "no such request")
    st = _request_state(r)
    versus = next((l for l in st["links"] if l.startswith("/vs/")), None)
    if r["status"] == "delivered" and versus:  # a comparison was asked for: its page is the result
        return RedirectResponse(versus, 302)
    company = next((l[3:] for l in st["links"] if l.startswith("/c/") and "/" not in l[3:]), None)
    if r["status"] == "delivered" and company:  # the finished research is a page of its own: the figures, what they say, what was not found
        name, rows = _subject_rows(company)
        if rows:
            return HTMLResponse(pp.delivery_page(r, st, name, [(m, t, core.series(m["id"])) for m, t, _ in rows]), headers={"X-Robots-Tag": "noindex"})
    return HTMLResponse(pp.request_status_page(r, st), headers={"X-Robots-Tag": "noindex"})


@app.get("/coverage")
def public_coverage():
    return HTMLResponse(pp.coverage_page(_coverage()))


@app.get("/findings")
def public_findings():
    return HTMLResponse(pp.findings_page(_hiring_rows(), _stars_rows(), _valuation_rows(), _revenue_rows()))


@app.get("/findings/ai-valuations")
def public_finding_valuations():
    rows = _valuation_rows()
    return HTMLResponse(pp.valuations_page(rows, [(m, tile(m, None), core.series(m["id"])) for m, _, _, _ in rows[:6]]))


@app.get("/findings/ai-revenue")
def public_finding_revenue():
    rows = _revenue_rows()
    return HTMLResponse(pp.revenue_page(rows, [(m, tile(m, None), core.series(m["id"])) for m, _, _, _ in rows[:6]]))


@app.get("/findings/ai-revenue.csv")
def public_finding_revenue_csv():
    """Every point behind the finding, with the page it was read from: one file to chart or cite."""
    import csv
    import io
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["company", "figure", "date", "value", "unit", "source", "tally_page"])
    for m, _, _, _ in _revenue_rows():
        for p in core.series(m["id"]):
            w.writerow([pp.subject(m), m["title"].split(" · ", 1)[1], p["at"][:10], p["value"], m["unit"], p.get("url") or "", pp.SITE + pp.number_path(m)])
    return RawResponse(out.getvalue(), media_type="text/csv", headers={**OPEN, "Content-Disposition": "attachment; filename=ai-revenue-run-rates.csv"})


@app.get("/findings/open-source-stars")
def public_finding_stars():
    rows = _stars_rows()
    return HTMLResponse(pp.stars_page(rows, [(m, tile(m, None), core.series(m["id"])) for m, _, _, _ in rows[:6]]))


@app.get("/findings/ai-hiring")
def public_finding_hiring():
    rows = _hiring_rows()
    return HTMLResponse(pp.hiring_page(rows, [(m, tile(m, None), core.series(m["id"])) for m, _, _, _ in rows[:6]]))


@app.get("/api/_mem")
def _mem(request: Request):
    """What the process is holding, for finding what grows. Answered only to the machine itself."""
    if (request.client.host if request.client else "") != "127.0.0.1" or request.headers.get("x-forwarded-for"):
        raise HTTPException(404)
    import collections
    import gc
    import sys
    import cards
    import free_sources
    kinds = collections.Counter(type(o).__name__ for o in gc.get_objects())
    big = sorted(((sys.getsizeof(o), type(o).__name__, len(o)) for o in gc.get_objects() if isinstance(o, (dict, list, set, str, bytes)) and sys.getsizeof(o) > 1 << 20), reverse=True)[:12]
    return {"objects": sum(kinds.values()), "kinds": kinds.most_common(14), "over_1mb": big,
            "caches": {"free_sources": len(free_sources._cache), "cards": len(cards._cache), "main_cards": len(_cards), "seen": len(_seen["ids"])},
            "card_bytes": sum(len(v[1]) for v in _cards.values()) + sum(len(v[1]) for v in cards._cache.values() if isinstance(v[1], (bytes, bytearray)))}


@app.get("/growth")
def public_growth():
    return HTMLResponse(pp.growth_page([(m, core.series(m["id"])) for m in db.q("SELECT * FROM metrics WHERE skill LIKE 'free|tally|%' ORDER BY id")]))


@app.get("/agents")
def public_agents():
    return HTMLResponse(pp.agents_page())


@app.get("/corrections")
def public_corrections():
    return HTMLResponse(pp.corrections_page(publication.corrections() + db.q("SELECT * FROM corrections ORDER BY at DESC, id DESC LIMIT 500")))


@app.get("/privacy")
def privacy():
    return page("privacy.html")


@app.get("/terms")
def terms():
    return page("terms.html")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(os.path.join(HERE, "static", "img", "favicon-32.png"), media_type="image/png")  # the current logo, in a format every browser shows


# ---------- catalog and boards ----------

QUESTION_WORDS = {"what", "how", "when", "which", "who", "why", "is", "are", "does", "do", "many", "much", "price", "count", "number"}


def looks_like_company(text):
    words = text.split()
    return 0 < len(words) <= 3 and "?" not in text and not any(w.lower() in QUESTION_WORDS for w in words)


@app.get("/api/search")
def search(request: Request, q: str = ""):
    """One box: what the catalog already has, a company pack if the text looks like a company, and create-new last."""
    u = viewer(request)
    ids = live_ids(u)
    text = " ".join(q.split())[:120]
    words = [w for w in text.lower().split() if w]
    found, total = [], 0
    if words:  # matched on the search index; tiles only for the few shown (a tile for each of 10,000 matches was the cost)
        need = _matcher(words)
        hits = [mid for mid, _, hay in _search_index()["rows"] if all(any(f in hay for f in forms) for forms in need)]
        total = len(hits)
        follows = {r["metric_id"]: r["n"] for r in db.q("SELECT metric_id, COUNT(*) n FROM board_items GROUP BY metric_id")}
        for mid in sorted(hits, key=lambda i: -follows.get(i, 0))[:8]:
            m = core.metric(mid)
            t = tile(m, u, ids)
            found.append({k: t[k] for k in ("id", "title", "question", "kind", "unit", "value", "followers", "live", "on_board", "curated")} | publication.status(m["id"]))
    pack = None
    if text and looks_like_company(text):
        have = db.one("SELECT COUNT(*) n FROM metrics WHERE lower(company)=? AND template_id IS NOT NULL", (text.lower(),))["n"]
        pack = {"company": text, "metrics": len([t for t in TEMPLATES if t.get("pack", "company") == "company"]), "in_catalog": have}
    return {"q": text, "catalog": found[:8], "catalog_total": total, "pack": pack, "create": {"text": text} if text else None}


TEMPLATES = json.load(open(os.path.join(HERE, "templates.json")))


STARTERS = [("Cursor", "company"), ("Lovable", "company"), ("Y Combinator", "accelerator"), ("Linear", "company"), ("LangChain", "company"), ("Tavily", "company"),
            ("Supabase", "company"), ("PostHog", "company")]
BLURBS = [("total funding raised", "{} raised"), ("open engineering roles", "{} open roles"), ("github stars", "{} GitHub stars"), ("latest valuation", "valued at {}"), ("valuation at ipo", "valued at {} at its IPO"), ("valuation at acquisition", "{} acquisition price"),
          ("launches this quarter", "{} launches this quarter"), ("pypi downloads, weekly", "{} PyPI downloads a week"), ("npm downloads, weekly", "{} npm downloads a week")]


@app.get("/api/starters")
def starters():
    """Names a newcomer can start with in one click: each already has numbers in the catalog. Two of them are shown as a preview."""
    out = []
    for name, pack in STARTERS:
        bits = []
        if pack == "accelerator":
            for title, text in (("YC · companies in the current batch", "{} companies in the current batch"), ("YC · AI companies", "{} AI companies funded")):
                m = db.one("SELECT * FROM metrics WHERE title=?", (title,))
                t = tile(m, None) if m else None
                if t and t["value"] is not None:
                    bits.append(text.format(pp.fmt(t["value"], t["unit"])[0]))
            if len(bits) < 2:  # the newest full batch, from the open directory
                m = db.one("SELECT * FROM metrics WHERE skill LIKE 'free|yc|batches|%' ORDER BY id LIMIT 1")
                t = tile(m, None) if m else None
                if t and t["value"] is not None:
                    bits.insert(0, f'{pp.fmt(t["value"], t["unit"])[0]} in the {m["title"].split(" · ")[1].replace(" batch size", "")} batch')
        else:
            ms = {m["title"].split(" · ", 1)[1].lower(): m for m in db.q("SELECT * FROM metrics WHERE title LIKE ?", (name + " · %",))}
            for suffix, text in BLURBS:
                t = tile(ms[suffix], None) if suffix in ms else None
                if t and t["value"] is not None:
                    bits.append(text.format(pp.fmt(t["value"], t["unit"])[0]))
                if len(bits) == 2:
                    break
        if bits:
            out.append({"name": name, "type": pack, "blurb": bits[:2]})
    return {"starters": out[:6]}


@app.get("/api/templates")
def templates():
    return {"templates": [{"id": t["id"], "name": t["title"].replace("{company} · ", "").replace(", {mon}", ", this month").replace("{mon} ", "this month's "), "kind": t["kind"],
                           "pack": t.get("pack", "company"), "view": t.get("view"), "question": t["question"]} for t in TEMPLATES]}


CATALOG_TOP, CATALOG_HITS = 2000, 200
_api_catalog = {"at": 0.0, "rows": []}
_api_catalog_lock = threading.Lock()


def _catalog_row(m, t, board):
    return ({k: t[k] for k in ("id", "title", "question", "kind", "unit", "value", "followers", "last_checked", "monitor", "live", "curated")}
            | {"on_board": m["id"] in board} | publication.status(m["id"]))


@app.get("/api/catalog")
def catalog(request: Request, q: str = "", sort: str = ""):
    """The shared catalog for the app: with words, the first CATALOG_HITS numbers matching them; without, the CATALOG_TOP most
    followed and curated, kept for ten minutes. It used to build a tile for every number on each call: at 73,000 numbers the
    app's page load asked for it, and a few at once took the server past its memory (2026-11-30)."""
    u = viewer(request)
    board = {r["metric_id"] for r in db.q("SELECT metric_id FROM board_items WHERE user=?", (u["id"],))} if u else set()
    words = [w for w in q.lower().split() if w]
    if words:
        need = _matcher(words)
        ids = [mid for mid, title, hay in _search_index()["rows"] if all(any(f in hay for f in forms) for forms in need)][:CATALOG_HITS]
        out = []
        for mid in ids:
            m = core.metric(mid)
            if m:
                out.append(_catalog_row(m, tile(m, None), board))
    else:
        with _api_catalog_lock:
            if time.time() - _api_catalog["at"] > 600 or not _api_catalog["rows"]:
                rows = db.q("SELECT m.* FROM metrics m LEFT JOIN (SELECT metric_id, COUNT(*) n FROM board_items GROUP BY metric_id) f ON f.metric_id=m.id "
                            "ORDER BY COALESCE(f.n,0) DESC, m.curated DESC, m.id LIMIT ?", (CATALOG_TOP,))
                _api_catalog.update(at=time.time(), rows=[(m, tile(m, None)) for m in rows])
        out = [_catalog_row(m, t, board) for m, t in _api_catalog["rows"]]
    if sort == "popular":
        out.sort(key=lambda t: -t["followers"])
    return {"metrics": out, "total": db.one("SELECT COUNT(*) n FROM metrics")["n"]}


@app.get("/api/board")
def board(request: Request):
    u = viewer(request)
    owner = u["id"] if u else FEATURED
    ids = live_ids(u)
    ms = db.q("SELECT m.* FROM metrics m JOIN board_items b ON b.metric_id=m.id WHERE b.user=? ORDER BY b.rowid", (owner,))
    return {"featured": u is None, "tiles": [tile(m, u, ids) for m in ms]}


class AddMetric(BaseModel):
    question: str


@app.post("/api/metrics")
def add_metric(body: AddMetric, request: Request):
    """Ask for a number from inside the app: the same lifecycle as the public page, published as soon as it is proven."""
    u = need_user(request)
    try:
        r = lifecycle.state(u, lifecycle.start(u, body.question, wait=True))
        if r["status"] == "matched":
            mid = pp.paths()["by_path"][r["path"]]
            core.follow(u["id"], mid)
            return {"metric": tile(core.metric(mid), u), "matched": True, "path": r["path"]}
        if r["status"] != "ready":
            raise HTTPException(422, "No source could be quoted for this number, so it was not added. It is on the wanted list: " + "; ".join(r.get("reasons", []))[:300])
        m = lifecycle.publish(u, r["draft"])
    except lifecycle.Refused as e:
        raise HTTPException(402, str(e))
    return {"metric": tile(m, u), "matched": False, "path": pp.number_path(m)}


class Draft(BaseModel):
    question: str


class Publish(BaseModel):
    draft: int


@app.post("/api/numbers/draft")
def number_draft(body: Draft, request: Request):
    """Start creating a number. The research runs in the background; read its steps and its result from the address below."""
    u = need_user(request)
    try:
        return {"draft": lifecycle.start(u, body.question), "left": lifecycle.left_today(u)}
    except lifecycle.Refused as e:
        raise HTTPException(402, str(e))


@app.get("/api/numbers/draft/{did}")
def number_draft_state(did: int, request: Request):
    u = need_user(request)
    try:
        return lifecycle.state(u, did)
    except lifecycle.Refused as e:
        raise HTTPException(404, str(e))


@app.post("/api/numbers/publish")
def number_publish(body: Publish, request: Request):
    u = need_user(request)
    try:
        m = lifecycle.publish(u, body.draft)
    except lifecycle.Refused as e:
        raise HTTPException(400, str(e))
    _featured["at"] = 0.0
    return {"path": pp.number_path(m), "title": m["title"]}


@app.get("/unsubscribe")
@app.post("/unsubscribe")
def unsubscribe(u: str = "", t: str = ""):
    """Stop alert emails, from the link in every message. The link carries its own proof, so no sign-in is needed."""
    import hmac as _hmac
    ok = bool(u) and _hmac.compare_digest(t, alerts.token(u))
    if ok:
        db.run("UPDATE users SET email_alerts=0 WHERE id=?", (u,))
    body = ('<h1 style="margin-top:22px">Alert emails are off</h1><p class="q">You will not get emails about numbers you follow. They stay on your board, and you can turn emails back on there.</p>'
            if ok else '<h1 style="margin-top:22px">That link did not work</h1><p class="q">Open the link from the most recent email, or turn alerts off from your board.</p>')
    return HTMLResponse(pp.shell("Alert emails | Tally", "Turn Tally alert emails off.", "/unsubscribe", body + '<div class="cta"><a class="btn" href="/app">Your board</a></div>'))


class EmailAlerts(BaseModel):
    on: bool


@app.post("/api/alerts/email")
def email_alerts(body: EmailAlerts, request: Request):
    u = need_user(request)
    db.run("UPDATE users SET email_alerts=? WHERE id=?", (1 if body.on else 0, u["id"]))
    return {"on": body.on}


@app.get("/wanted")
def wanted_page():
    return HTMLResponse(pp.wanted_page(lifecycle.wanted()))


class Pack(BaseModel):
    company: str
    pack: str = "company"          # company | accelerator | sector | investor
    view: str | None = None        # company packs: investor | product; None = everything
    only: list[str] | None = None  # a subset of recipe ids, for tracking one number
    phrase: str | None = None      # how the subject reads inside a sentence ("AI agent" for the sector "AI agents")
    replace_board: bool = False    # start the board over with this pack (first-run setup)
    hide_empty: bool = False       # leave numbers with no value yet in the catalog, off the board


@app.post("/api/packs")
def add_pack(body: Pack, request: Request):
    """Add competitor: every curated template metric for one company, reusing what the catalog already tracks."""
    u = need_user(request)
    company = body.company.strip()
    if not company:
        raise HTTPException(400, "company is empty")
    if body.pack not in ("company", "accelerator", "sector", "investor"):
        raise HTTPException(400, "unknown pack")
    if body.replace_board:
        db.run("DELETE FROM board_items WHERE user=?", (u["id"],))
    ms, created, skipped = core.add_pack(u["id"], company, can_create=u["plan"] == "pro" and not (is_guest(u) and guest_cap_reached()),
                                         pack=body.pack, view=body.view, only=body.only, phrase=(body.phrase or "").strip()[:60] or None)
    if not ms and u["plan"] != "pro":
        raise HTTPException(402, "The catalog doesn't track this yet. Building new curated numbers is part of Pro.")
    ids = live_ids(u)
    tiles = [tile(m, u, ids) for m in ms]
    empty = [t for t in tiles if t["value"] is None] if body.hide_empty else []
    for t in empty:
        db.run("DELETE FROM board_items WHERE user=? AND metric_id=?", (u["id"], t["id"]))
    tiles = [t for t in tiles if t not in empty]
    return {"company": company, "tiles": tiles, "created": created, "matched": len(ms) - created, "skipped": skipped, "empty": len(empty)}


@app.post("/api/changes/{cid}/reject")
def reject_change(cid: int, request: Request):
    u = need_user(request)
    mid = core.reject_change(u["id"], cid)
    if mid is None:
        raise HTTPException(404, "no such change")
    return {"ok": True, "metric_id": mid}


@app.post("/api/metrics/{mid}/follow")
def follow(mid: int, request: Request):
    u = need_user(request)
    if not core.metric(mid):
        raise HTTPException(404, "no such metric")
    core.follow(u["id"], mid)
    return {"ok": True, "live": is_live(u, mid)}


@app.post("/api/metrics/{mid}/unfollow")
def unfollow(mid: int, request: Request):
    u = need_user(request)
    db.run("DELETE FROM board_items WHERE user=? AND metric_id=?", (u["id"], mid))
    return {"ok": True}


def trace_summary(mid):
    """Everything Telem did for one metric: calls by endpoint, providers that answered, latency, estimated search cost."""
    calls = db.q("SELECT endpoint, providers_json, latency_ms, est_cost FROM telem_calls WHERE metric_id=?", (mid,))
    by_endpoint, by_provider = {}, {}
    for c in calls:
        by_endpoint[c["endpoint"]] = by_endpoint.get(c["endpoint"], 0) + 1
        for p in json.loads(c["providers_json"] or "[]"):
            by_provider[p] = by_provider.get(p, 0) + 1
    lat = [c["latency_ms"] for c in calls if c["latency_ms"]]
    followers = db.one("SELECT COUNT(*) n FROM board_items WHERE metric_id=?", (mid,))["n"]
    refreshes = (db.one("SELECT refreshes FROM metrics WHERE id=?", (mid,)) or {}).get("refreshes") or 0
    return {"calls": len(calls), "by_endpoint": by_endpoint, "by_provider": by_provider,
            "avg_latency_ms": round(sum(lat) / len(lat)) if lat else None,
            "est_search_cost": round(sum(c["est_cost"] or 0 for c in calls), 4),
            "saved_by_sharing": max(followers - 1, 0) * refreshes}


@app.get("/api/metrics/{mid}")
def evidence(mid: int, request: Request):
    m = core.metric(mid)
    if not m:
        raise HTTPException(404, "no such metric")
    u = viewer(request)
    t = tile(m, u)
    if not t["live"]:
        return {"metric": t, "locked": True}
    out = {"metric": t, "locked": False, "monitor_query": m["monitor_query"], "search_query": m["search_query"],
           "telem_monitor_id": m["telem_monitor_id"], "reducer": m.get("reducer") or ("count" if m["kind"] == "count" else "value"), "field": m.get("field"), "skill": m.get("skill"), "skill_text": core.skill_text(m),
           "source_url": m["source_url"],
           "trace": db.q("SELECT endpoint, providers_json, latency_ms, est_cost, at FROM telem_calls WHERE metric_id=? AND endpoint!='monitors.changes' ORDER BY id DESC LIMIT 10", (mid,)),
           "trace_summary": trace_summary(mid),
           "changes": db.q("SELECT * FROM changes WHERE metric_id=? AND COALESCE(status,'accepted')='accepted' ORDER BY at DESC, id DESC LIMIT 30", (mid,))}
    out["changes"] = [c for c in out["changes"] if publication.visible_change(c)]
    out.update(publication.status(mid))
    if m["kind"] == "count":
        new_ids = {c["entry_id"] for c in out["changes"] if c["entry_id"]}
        cond, vals = core.period_sql(m)
        es = db.q("SELECT id,title,url,first_seen_at,seeded,found_via,date,value FROM entries WHERE metric_id=? AND held_out=0" + cond + " ORDER BY first_seen_at DESC, id DESC", (mid,) + vals)
        for e in es:
            e["is_new"] = e["id"] in new_ids
        out["entries"] = es
    else:
        out["observation"] = None if publication.pending(mid) else core.latest_obs(mid)
    return out


@app.post("/api/metrics/{mid}/run")
def run(mid: int, request: Request):
    u = need_user(request)
    if not core.metric(mid):
        raise HTTPException(404, "no such metric")
    m = core.metric(mid)
    if u["plan"] != "pro" and m.get("created_by") != u["id"] and not free_sources.is_free(m):
        raise HTTPException(402, "Checking a number on demand runs a search, so it is part of Pro. Every number is still checked automatically.")
    return core.run_now(mid)


@app.post("/api/sync")
def sync(request: Request):
    need_user(request)
    return core.sync_all()


class Feedback(BaseModel):
    action: str


@app.post("/api/metrics/{mid}/feedback")
def feedback(mid: int, body: Feedback, request: Request):
    u = need_user(request)
    if body.action not in ("wrong_source", "mute"):
        raise HTTPException(400, "action must be wrong_source or mute")
    if body.action == "wrong_source" and not is_live(u, mid):
        raise HTTPException(402, "Upgrade to Pro to re-resolve the source of a delayed metric.")
    return core.feedback(u["id"], mid, body.action)


@app.get("/api/changes")
def changes(request: Request, since: str | None = None):
    u = viewer(request)
    ids = live_ids(u)
    sql = ("SELECT c.*, m.title, m.kind AS metric_kind, m.unit FROM changes c JOIN metrics m ON m.id=c.metric_id "
           "JOIN board_items b ON b.metric_id=m.id AND b.user=? AND b.muted=0 ")
    args = [u["id"] if u else FEATURED]
    sql += "WHERE COALESCE(c.status,'accepted')='accepted' "
    if since:
        sql += "AND c.at>=? "
        args.append(since)
    rows = db.q(sql + "ORDER BY c.at DESC, c.id DESC LIMIT 200", args)
    return {"changes": [c for c in rows if publication.visible_change(c) and (ids is None or c["metric_id"] in ids)]}


@app.get("/api/traces")
def traces():
    calls = db.q("SELECT endpoint, providers_json, latency_ms, est_cost, at, metric_id FROM telem_calls ORDER BY id DESC")
    by_endpoint, by_provider = {}, {}
    for c in calls:
        by_endpoint[c["endpoint"]] = by_endpoint.get(c["endpoint"], 0) + 1
        for p in json.loads(c["providers_json"] or "[]"):
            by_provider[p] = by_provider.get(p, 0) + 1
    lat = [c["latency_ms"] for c in calls if c["latency_ms"]]
    saved = db.one("SELECT COALESCE(SUM((f.n-1)*m.refreshes),0) s FROM metrics m JOIN "
                   "(SELECT metric_id, COUNT(*) n FROM board_items GROUP BY metric_id) f ON f.metric_id=m.id")["s"]
    mon = db.one("SELECT COUNT(*) n FROM changes WHERE origin='monitor' AND COALESCE(status,'accepted')='accepted'")["n"]
    return {"metrics": db.one("SELECT COUNT(*) n FROM metrics")["n"], "monitor_changes": mon,
            "calls": len(calls), "by_endpoint": by_endpoint, "by_provider": by_provider,
            "avg_latency_ms": round(sum(lat) / len(lat)) if lat else None,
            "est_search_cost": round(sum(c["est_cost"] or 0 for c in calls), 4),
            "calls_saved_by_sharing": saved, "recent": calls[:12]}


# ---------- self-paced updates ----------
# Numbers keep themselves current: once a minute the server reads every Telem monitor's change feed,
# gives any metric without a monitor its own, and ticks the monitors whose next check is due (core.pace).

_sync_lock = threading.Lock()


SYNC_EVERY = int(os.environ.get("TALLY_SYNC_SECONDS", "300"))  # was 60: 590 feed reads an hour for 10 monitors bought nothing


def _autosync():
    while True:
        time.sleep(SYNC_EVERY)
        if _sync_lock.acquire(blocking=False):  # never overlap two runs
            try:
                core.sync_all()
                core.refresh_free()
                core.refresh_sec()
                try:
                    growth.inspect_some(_sitemap_kinds())
                except Exception as e:  # Google being slow or a revoked key must not hold up the round
                    print("inspection failed:", str(e)[:120])
                core.roll_periods()
                if os.environ.get("TALLY_DAILY_READ", "1") != "0" and not llm.QUEUE:  # with the queue on they are read in one pass when the worker comes (batchread.py)
                    core.refresh_searched()
                lifecycle.retire_stale()
                lifecycle.repair_due()
                lifecycle.resource_due()
                import indexnow
                pinged = indexnow.flush()
                if pinged:
                    print("indexnow, addresses sent:", pinged)
                n = alerts.flush()
                if n:
                    print("alert emails sent:", n)
                if os.environ.get("TALLY_DEMAND", "1") != "0":
                    looked = demand.due(_in_record, lambda q: lifecycle.create_curated(q)[:2])
                    if looked:
                        print("demand, looked up:", looked, flush=True)
                grew = growth.daily(_in_record, _gsc_totals)
                if grew:
                    print("growth, daily:", grew, flush=True)
                added = popular.daily()
                if added:
                    print("popular, added today:", added)
                interest.refresh(sorted({pp.subject(m) for m in db.q("SELECT title, company FROM metrics WHERE COALESCE(skill,'') NOT LIKE 'free|%'")}), limit=12)
                if os.environ.get("TALLY_PACER", "1") != "0":
                    r = core.pace()
                    if r["created"] or r["ticked"]:
                        print("pacer:", r)
            except Exception as e:
                print("autosync failed:", e)
            finally:
                _sync_lock.release()


if os.environ.get("TALLY_AUTOSYNC", "1") != "0":
    threading.Thread(target=_autosync, daemon=True).start()
    try:
        _resumed = lifecycle.resume()
        if _resumed:
            print("creations restarted after a restart:", _resumed)
    except Exception as e:  # never keep the server from starting
        print("could not resume creations:", str(e)[:120])


# ---------- billing (Stripe Checkout) ----------

def _stripe(method, path, data=None):
    r = httpx.request(method, "https://api.stripe.com/v1" + path, data=data, auth=(STRIPE_KEY, ""), timeout=30)
    if r.status_code >= 400:
        raise HTTPException(502, "Stripe: " + (r.json().get("error", {}).get("message") or r.text[:200]))
    return r.json()


def _base(request: Request):
    if PUBLIC_URL:
        return PUBLIC_URL
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host')}"


@app.post("/api/billing/checkout")
def checkout(request: Request):
    u = need_user(request)
    if not STRIPE_KEY:
        raise HTTPException(503, "Billing is not configured")
    if u["plan"] == "pro":
        return {"already": True}
    base = _base(request)
    data = {"mode": "subscription", "client_reference_id": u["id"], "line_items[0][quantity]": 1,
            "success_url": base + "/app?checkout=success&session_id={CHECKOUT_SESSION_ID}", "cancel_url": base + "/app?checkout=cancel",
            "allow_promotion_codes": "true"}
    if "@" in u["id"] and not u["id"].endswith("@tally"):
        data["customer_email"] = u["id"]
    if STRIPE_PRICE_ID:
        data["line_items[0][price]"] = STRIPE_PRICE_ID
    else:
        data |= {"line_items[0][price_data][currency]": "usd", "line_items[0][price_data][unit_amount]": PRICE_USD * 100,
                 "line_items[0][price_data][recurring][interval]": "month",
                 "line_items[0][price_data][product_data][name]": "Tally Pro"}
    return {"url": _stripe("POST", "/checkout/sessions", data)["url"]}


def _upgrade(session):
    if session.get("status") == "complete" and session.get("payment_status") in ("paid", "no_payment_required") and session.get("client_reference_id"):
        db.run("UPDATE users SET plan='pro', stripe_customer_id=? WHERE id=?", (session.get("customer"), session["client_reference_id"]))
        return True
    return False


@app.get("/api/billing/confirm")
def confirm(session_id: str, request: Request):
    u = need_user(request)
    s = _stripe("GET", "/checkout/sessions/" + session_id)
    if s.get("client_reference_id") != u["id"]:
        raise HTTPException(403, "That checkout belongs to another account")
    return {"pro": _upgrade(s)}


@app.post("/api/stripe/webhook")
async def stripe_webhook(request: Request):
    """Optional. Each event is re-read from Stripe by id, so a forged body cannot upgrade anyone."""
    ev = await request.json()
    if STRIPE_KEY and ev.get("type") == "checkout.session.completed":
        sid = (ev.get("data") or {}).get("object", {}).get("id")
        if sid:
            _upgrade(_stripe("GET", "/checkout/sessions/" + sid))
    if STRIPE_KEY and ev.get("type") == "customer.subscription.deleted":
        cust = (ev.get("data") or {}).get("object", {}).get("customer")
        sub = (ev.get("data") or {}).get("object", {}).get("id")
        if cust and sub and _stripe("GET", "/subscriptions/" + sub).get("status") == "canceled":
            db.run("UPDATE users SET plan='free' WHERE stripe_customer_id=?", (cust,))
    return {"received": True}


app.add_middleware(i18n.LangPrefix)  # added last, so outermost: /zh/<page> reaches the English route for /<page> with the language set
