"""SQLite storage for Tally. One file; reads keep one connection per thread, writes open their own."""
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

DB_PATH = os.environ.get("TALLY_DB", os.path.join(os.path.dirname(__file__), "tally.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics(
  id INTEGER PRIMARY KEY, question TEXT NOT NULL, title TEXT, kind TEXT NOT NULL,
  unit TEXT, source_url TEXT, search_query TEXT, monitor_query TEXT,
  telem_monitor_id TEXT, monitor_cursor INTEGER DEFAULT 0,
  last_checked_at TEXT, refreshes INTEGER DEFAULT 0,
  created_by TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS entries(
  id INTEGER PRIMARY KEY, metric_id INTEGER NOT NULL, key TEXT NOT NULL,
  title TEXT, url TEXT, first_seen_at TEXT, seeded INTEGER DEFAULT 0,
  held_out INTEGER DEFAULT 0, found_via TEXT,
  UNIQUE(metric_id, key));
CREATE TABLE IF NOT EXISTS observations(
  id INTEGER PRIMARY KEY, metric_id INTEGER NOT NULL, value REAL, as_of TEXT,
  evidence_url TEXT, origin TEXT, seeded INTEGER DEFAULT 0, quote TEXT);
CREATE TABLE IF NOT EXISTS changes(
  id INTEGER PRIMARY KEY, metric_id INTEGER NOT NULL, before TEXT, after TEXT,
  entry_id INTEGER, at TEXT, origin TEXT, kind TEXT, note TEXT, url TEXT);
CREATE TABLE IF NOT EXISTS board_items(
  user TEXT NOT NULL, metric_id INTEGER NOT NULL, muted INTEGER DEFAULT 0,
  PRIMARY KEY(user, metric_id));
CREATE TABLE IF NOT EXISTS users(
  id TEXT PRIMARY KEY, name TEXT, picture TEXT, plan TEXT DEFAULT 'free',
  stripe_customer_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT);
CREATE TABLE IF NOT EXISTS telem_calls(
  id INTEGER PRIMARY KEY, metric_id INTEGER, endpoint TEXT, providers_json TEXT,
  latency_ms INTEGER, est_cost REAL, at TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


MIGRATIONS = [
    "ALTER TABLE observations ADD COLUMN collected_at TEXT",
    "ALTER TABLE observations ADD COLUMN evidence_json TEXT",
    "CREATE TABLE IF NOT EXISTS evidence_reviews(id INTEGER PRIMARY KEY, metric_id INTEGER, collected_at TEXT, payload TEXT, reason TEXT)",
    "ALTER TABLE observations ADD COLUMN label TEXT",  # a few words naming the event that set this value ("Series F"), when its page names one
    "ALTER TABLE metrics ADD COLUMN curated INTEGER DEFAULT 0",
    "ALTER TABLE metrics ADD COLUMN template_id TEXT",
    "ALTER TABLE metrics ADD COLUMN skill TEXT",
    "ALTER TABLE metrics ADD COLUMN company TEXT",
    "ALTER TABLE changes ADD COLUMN status TEXT DEFAULT 'accepted'",
    "ALTER TABLE changes ADD COLUMN reason TEXT",
    "ALTER TABLE entries ADD COLUMN gone_at TEXT",
    "ALTER TABLE metrics ADD COLUMN reducer TEXT",  # count | sum | avg | max over the ledger
    "ALTER TABLE metrics ADD COLUMN field TEXT",    # the number read from each entry, for sum/avg/max
    "ALTER TABLE entries ADD COLUMN value REAL",
    "ALTER TABLE entries ADD COLUMN date TEXT",  # the item's own date (posted, launched, announced)  # for removing closed postings later
    "ALTER TABLE metrics ADD COLUMN paced INTEGER DEFAULT 0",       # 1 = this server paces the monitor's ticks
    "ALTER TABLE metrics ADD COLUMN check_interval_s INTEGER",    # current pace; shrinks after a change, grows when quiet
    "ALTER TABLE metrics ADD COLUMN next_tick_at TEXT",
    "ALTER TABLE metrics ADD COLUMN last_tick_at TEXT",
    "ALTER TABLE metrics ADD COLUMN baselined INTEGER DEFAULT 0",  # a paced monitor's first run is its baseline, not a change
    "ALTER TABLE users ADD COLUMN share_token TEXT",  # set = the board is readable at /b/<token>
    "ALTER TABLE users ADD COLUMN webhook_url TEXT",  # a Slack or Discord incoming webhook: changes on the board are posted there
    "CREATE TABLE IF NOT EXISTS visits(day TEXT, path TEXT, ref TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(day, path, ref))",  # page views per day; no IPs, no cookies
    "CREATE TABLE IF NOT EXISTS recipes(id INTEGER PRIMARY KEY, metric_id INTEGER NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL, author TEXT, note TEXT, "
    "status TEXT DEFAULT 'live', created_at TEXT, trial_json TEXT)",  # the wiki: every revision of every number's recipe, with the trial that decided it
    "ALTER TABLE metrics ADD COLUMN instructions TEXT",     # reading instructions from the live recipe; they replace the stock ones
    "ALTER TABLE metrics ADD COLUMN recipe_version INTEGER DEFAULT 1",
    "ALTER TABLE observations ADD COLUMN recipe_version INTEGER",
    "ALTER TABLE metrics ADD COLUMN period TEXT",     # 'month' or 'quarter': a lasting number whose value is counted inside the current period
    "ALTER TABLE metrics ADD COLUMN period_at TEXT",  # first day of the period its question and search currently name
    "CREATE TABLE IF NOT EXISTS gone(id INTEGER PRIMARY KEY, title TEXT, to_path TEXT, at TEXT)",  # numbers taken out of the record: their old address leads somewhere that still exists
    "CREATE TABLE IF NOT EXISTS lessons_source(kind TEXT, host TEXT, ok INTEGER DEFAULT 0, bad INTEGER DEFAULT 0, why TEXT, last_ok_url TEXT, at TEXT, PRIMARY KEY(kind, host))",  # how each site has done for each kind of number
    "CREATE TABLE IF NOT EXISTS lessons_entity(company TEXT PRIMARY KEY, pages_json TEXT, status TEXT, ticker TEXT, at TEXT)",  # a company's own pages that have stated numbers, and whether it is private, listed or acquired
    "CREATE TABLE IF NOT EXISTS demand(q TEXT PRIMARY KEY, at TEXT, status TEXT, metric_id INTEGER)",  # asks Tally went and looked up itself, and how each ended
    "CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, token TEXT UNIQUE, text TEXT, status TEXT, note TEXT, links TEXT, created_at TEXT, done_at TEXT)",  # what a visitor asked Tally to research: a company or a figure, and how it ended
    "CREATE TABLE IF NOT EXISTS gsc(day TEXT PRIMARY KEY, clicks INTEGER, impressions INTEGER)",  # Google Search Console, per day, as read from its performance report
    "CREATE TABLE IF NOT EXISTS asks(day TEXT, q TEXT, via TEXT, found INTEGER DEFAULT 0, n INTEGER DEFAULT 0, PRIMARY KEY(day, q, via))",  # what people and agents searched for, and whether the record had it; words only, nothing about who asked
    "CREATE TABLE IF NOT EXISTS fetches(day TEXT, kind TEXT, metric_id INTEGER DEFAULT 0, n INTEGER DEFAULT 0, PRIMARY KEY(day, kind, metric_id))",  # data addresses read by scripts and agents (json, md, csv, svg, embed, llms, search)
    "ALTER TABLE requests ADD COLUMN steps TEXT",  # what the research is doing, as it happens: a JSON list of short lines
    "ALTER TABLE requests ADD COLUMN analysis TEXT",  # what the figures show together, as the researcher wrote it; built only from the points
    "ALTER TABLE requests ADD COLUMN session TEXT",  # the research session, so a follow-up continues it and does not start over
    "ALTER TABLE requests ADD COLUMN parent INTEGER",  # a follow-up belongs to the request it continues
    "ALTER TABLE requests ADD COLUMN user TEXT",  # who asked a follow-up (a Pro feature); the first, free request has no account
    "ALTER TABLE requests ADD COLUMN now TEXT",  # a figure looked up for this reader alone (a share price today): shown on the request's page, never in the record
    "ALTER TABLE requests ADD COLUMN email TEXT",  # where to say the research is finished; erased once that message is sent
    "ALTER TABLE metrics ADD COLUMN read_failures INTEGER DEFAULT 0",  # daily reads in a row that produced no usable value; any good reading resets it
    "ALTER TABLE metrics ADD COLUMN repaired_at TEXT",                 # when an agent last tried to repair this number's recipe
    "ALTER TABLE metrics ADD COLUMN update_json TEXT",  # how to keep the number current, as the creating agent wrote it: method, address, how often
    "CREATE TABLE IF NOT EXISTS drafts(id INTEGER PRIMARY KEY, user TEXT, question TEXT, title TEXT, status TEXT, payload TEXT, created_at TEXT, metric_id INTEGER)",  # a requested number before it is published: what was asked, what the agent found
    "ALTER TABLE users ADD COLUMN email_alerts INTEGER DEFAULT 1",  # 1 = email this person when a number they follow moves
    "ALTER TABLE users ADD COLUMN alerted_at TEXT",                 # when the last alert email went out
    "CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)",
    "CREATE TABLE IF NOT EXISTS corrections(id INTEGER PRIMARY KEY, metric_id INTEGER, title TEXT, at TEXT, what TEXT, why TEXT)",  # the public log of what was removed or changed in the record, and why
    "CREATE TABLE IF NOT EXISTS paths(path TEXT PRIMARY KEY, metric_id INTEGER)",  # every address a number's page has had, so an old one still leads to it after a rename
    "CREATE TABLE IF NOT EXISTS sectors(subject TEXT PRIMARY KEY, cik TEXT, sic TEXT, label TEXT, office TEXT)",  # a listed company's industry as it files with the SEC (free_sources.sector)
    "CREATE TABLE IF NOT EXISTS indexnow_queue(path TEXT PRIMARY KEY)",  # addresses waiting to be announced (indexnow.flush)
    "CREATE TABLE IF NOT EXISTS aliases(alias TEXT PRIMARY KEY, subject TEXT, kind TEXT)",  # other names people search a company by: its stock ticker, a former or common name
    "CREATE TABLE IF NOT EXISTS views(day TEXT, metric_id INTEGER, n INTEGER DEFAULT 0, PRIMARY KEY(day, metric_id))",  # people opening a number's page, per day; no IPs, no cookies
    "CREATE TABLE IF NOT EXISTS interest(subject TEXT PRIMARY KEY, article TEXT, week REAL, base REAL, at TEXT)",  # how much each subject is being read about this week (Wikipedia page views)  # the recipe version that produced this reading (empty for readings older than this column)
    "CREATE TABLE IF NOT EXISTS landings(day TEXT, path TEXT, ref TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(day, path, ref))",  # the exact page reached from another site, or fetched by an assistant for a person (growth.py); no visitor details
    "CREATE TABLE IF NOT EXISTS inspections(path TEXT, kind TEXT, day TEXT, verdict TEXT, coverage TEXT, crawled TEXT, PRIMARY KEY(path, day))",  # Google's view of a sample of pages, per kind of page (growth.inspect_some)
    "CREATE TABLE IF NOT EXISTS gsc_rows(day TEXT, query TEXT, path TEXT, clicks INTEGER, impressions INTEGER, position REAL, PRIMARY KEY(day, query, path))",  # Search Console by query and page (growth.py)
    "CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY, metric_id INTEGER, change_id INTEGER, user TEXT, action TEXT, at TEXT)",
    # Every page reads a number's points and changes by its id: without these, each read scanned the whole table, and with
    # 190,000 points the home page took two minutes (2026-11-28, the day the SEC figures were added).
    "CREATE INDEX IF NOT EXISTS obs_metric ON observations(metric_id, as_of)",
    "CREATE INDEX IF NOT EXISTS changes_metric ON changes(metric_id, at)",
    "CREATE INDEX IF NOT EXISTS board_items_metric ON board_items(metric_id)",
    "CREATE INDEX IF NOT EXISTS recipes_metric ON recipes(metric_id, version)",  # every number page reads its recipe: a scan of 37,000 rows each time
]


def init():
    c = conn()
    with c:
        c.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                c.execute(m)
            except sqlite3.OperationalError:
                pass  # already applied
    c.close()


_local = threading.local()
READ_CACHE_KB = 2000  # each reading thread's page cache: small, since the server runs a few dozen threads on a 2 GB machine


def _reader():
    """This thread's reading connection. Opening and closing one per query was most of a page's time once the catalog grew
    (a page runs thousands of small queries); a cache this size keeps the memory that closing used to give back bounded."""
    c = getattr(_local, "c", None)
    if c is None or _local.path != DB_PATH:
        if c is not None:
            c.close()
        c = conn()
        c.execute(f"PRAGMA cache_size=-{READ_CACHE_KB}")
        _local.c, _local.path = c, DB_PATH
    return c


def q(sql, args=()):
    try:
        return [dict(r) for r in _reader().execute(sql, args).fetchall()]
    except sqlite3.ProgrammingError:  # the connection was closed under us: open it again once
        _local.c = None
        return [dict(r) for r in _reader().execute(sql, args).fetchall()]


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def run_many(sql, rows):
    """One statement over many rows, in one transaction (thousands of single writes each took a commit of their own)."""
    c = conn()
    try:
        with c:
            c.executemany(sql, rows)
    finally:
        c.close()


_sig = {"at": 0.0, "path": None, "value": None}


def catalog_sig():
    """What changes when the numbers do: how many, the newest id, and a version that renames and imports bump
    (bump_catalog). Looked at most every ten seconds. The lists built from every number (subjects, addresses, the search
    index) are built again only when this changes: rebuilding them every minute regardless, under a crawl, churned memory
    until the app was killed (2026-11-29)."""
    import time
    if _sig["path"] == DB_PATH and time.time() - _sig["at"] < 10:
        return _sig["value"]
    r = one("SELECT COUNT(*) n, MAX(id) top FROM metrics")
    v = one("SELECT v FROM settings WHERE k='catalog_version'")
    _sig.update(at=time.time(), path=DB_PATH, value=(DB_PATH, r["n"], r["top"], (v or {}).get("v")))
    return _sig["value"]


def bump_catalog():
    """Say that numbers were renamed or rewritten in place, so the lists built from them are built again."""
    run("INSERT INTO settings(k,v) VALUES('catalog_version',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (now(),))
    _sig["at"] = 0.0


def count(sql, args=()):
    """A counter's write. Once the web process has started batching (start_batching), it is kept in memory and written with
    the others every two seconds in one transaction; until then (a script, a test) it is written at once. Either way it is given
    up if the database stays busy: a visit count is not worth holding a request for.
    Each request used to write two or three counts, each its own transaction and disk flush, on the same six worker threads
    that build pages; under a 50-a-second crawl they queued behind the write lock and pages waited behind them (2026-12-05)."""
    if _batch["on"]:
        with _batch_lock:
            _batch["rows"].append((sql, args))
        return
    _write_counts([(sql, args)])


_batch = {"on": False, "rows": []}
_batch_lock = threading.Lock()


def _write_counts(rows):
    c = sqlite3.connect(DB_PATH, timeout=0.25 if len(rows) == 1 else 5)
    try:
        with c:
            for sql, args in rows:
                c.execute(sql, args)
    except sqlite3.OperationalError:
        pass
    finally:
        c.close()


def flush_counts():
    with _batch_lock:
        rows, _batch["rows"] = _batch["rows"], []
    if rows:
        _write_counts(rows)


def start_batching(every=2.0):
    """Keep counts in memory and write them every `every` seconds from a thread of their own (the web process, at startup)."""
    if _batch["on"]:
        return
    _batch["on"] = True
    import atexit

    def loop():
        while True:
            time.sleep(every)
            try:
                flush_counts()
            except Exception as e:  # counting must never stop
                print("count flush failed:", str(e)[:100])
    threading.Thread(target=loop, name="count-flush", daemon=True).start()
    atexit.register(flush_counts)


def run(sql, args=()):
    c = conn()
    try:
        with c:
            cur = c.execute(sql, args)
            return cur.lastrowid, cur.rowcount
    finally:
        c.close()
