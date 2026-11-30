"""Work out the site-wide lists in a process of their own, and leave them where the web process reads them (main._prebuilt).

Rankings (overall and within each industry), likeness between subjects, comparison pairs, listed peers, each subject's alternatives, the week's moves, each kind's comparable numbers, the year pages offered for indexing, the pages with translations, the site
map and the subjects' types (taxonomy.py) each read every number. Inside the web process they competed with every page for the interpreter; at 37,000 numbers
each took ten seconds or more. Here they are built one after another on a timer (infra: tally-prebuild.timer), at low
priority, and each is written whole before it replaces the last (a reader never sees half a file).

    TALLY_PREBUILT_DIR=/path python prebuild.py
"""
import os
import pickle
import sys
import time

import env  # noqa: E402,F401  the app's .env first: under systemd it is where TALLY_PREBUILT_DIR comes from

OUT = os.environ.get("TALLY_PREBUILT_DIR", "")
os.environ["TALLY_PREBUILT_DIR"] = ""  # this process works everything out afresh, never from the last run's files
os.environ.setdefault("TALLY_AUTOSYNC", "0")

import main  # noqa: E402
import public_pages as pp  # noqa: E402
import taxonomy  # noqa: E402


def save(name, value):
    path = os.path.join(OUT, name + ".pkl")
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        pickle.dump(value, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)


def build():
    """[(name, seconds)] for each list, in the order the later ones need the earlier."""
    os.makedirs(OUT, exist_ok=True)
    took = []

    def step(name, make, into=None):
        t = time.time()
        value = make()
        if into is not None:  # later steps in this process read the fresh value through the usual caches
            into.update({"rows": value, "at": time.time()} if "rows" in into else {"set": value, "at": time.time()})
        save(name, value)
        took.append((name, round(time.time() - t, 1)))
        return value

    main._years.update(at=0.0)
    step("years", main._indexed_years, main._years)
    step("rankings", main._rankings0, main._ranks)
    step("sectors", main._sector_rankings0, main._sectors_cache)
    step("alike", main._alike0, main._alike_cache)
    step("pairs", lambda: main._pairs0(3), main._pairs_cache)
    step("peers", main._peer_pairs0, main._peers_cache)  # listed companies beside their industry's nearest in size, offered for the index
    step("week", lambda: pp.moved_page(*main._moved_this_week()))
    step("i18n", main._top_set0, main._i18n_top)  # the numbers and subjects whose pages are translated: the site map's language files need it
    step("comparables", main._comparables_all)
    step("catalog2", main._catalog0, main._catalog_cache)  # each number's latest value for the catalog's table (/numbers)
    step("taxonomy", taxonomy.build)  # every subject's type and every number's category: under a second, but once a minute in the web process otherwise
    step("alternatives", main._alternatives0, main._alt_cache)  # each company's, project's and model maker's nearest alike, from the catalog's values: the site map needs it
    step("sitemap", main._shards)
    t = time.time(); main.bulk_write(OUT); took.append(("bulk", round(time.time() - t, 1)))  # /data/numbers.csv and history.csv
    return took


if __name__ == "__main__":
    if not OUT:
        sys.exit("TALLY_PREBUILT_DIR is not set")
    print("prebuilt:", build(), flush=True)
