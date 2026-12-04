"""The daily reads, done in one go while a worker is attached (TALLY_LLM_QUEUE=1).

With the queue on, the model's part of a daily read is answered by a worker that is there only while its scheduled run
lasts (infra/llm_worker.py, llm.py), so the reads cannot be spread over the day two at a time as core.refresh_searched
does. When the worker arrives it starts one pass here: every number whose read is due, a few at a time, until none is
left or the worker has gone. A read that found no worker leaves its number due for the next pass; nothing is held against it."""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import core
import llm

PARALLEL = int(os.environ.get("TALLY_BATCH_PARALLEL", "3"))  # reads in hand at once: each is a search, a few page fetches and two or three questions
_lock = threading.Lock()
_pass = {"running": False, "started": None, "ended": None, "due": 0, "read": 0, "failed": 0, "waiting": 0, "left": 0, "error": None}


def _one(m):
    if not llm.worker_alive():  # the worker has gone: the rest of the pass ends at once instead of each read waiting for it
        return "waiting"
    with llm.batch():
        return core.read_searched(m)


def _run():
    try:
        due = [m for m, is_due in core.searched_due() if is_due]
        _pass.update(due=len(due), left=len(due))
        with ThreadPoolExecutor(PARALLEL) as pool:
            for outcome in pool.map(_one, due):
                _pass[outcome] += 1
                _pass["left"] -= 1
    except Exception as e:  # the pass ends; the worker's report shows why
        _pass["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        print("batch read failed:", _pass["error"], flush=True)
    finally:
        _pass.update(running=False, ended=time.time())
        print("batch read:", {k: _pass[k] for k in ("due", "read", "failed", "waiting")}, flush=True)


def start():
    """Start a pass unless one is running. True when this call started it."""
    with _lock:
        if _pass["running"] or not llm.QUEUE:
            return False
        _pass.update(running=True, started=time.time(), ended=None, due=0, read=0, failed=0, waiting=0, left=0, error=None)
    threading.Thread(target=_run, daemon=True).start()
    return True


def state():
    return dict(_pass) | {"parallel": PARALLEL, "queue": llm.queue_state()}
