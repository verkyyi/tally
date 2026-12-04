#!/usr/bin/env python3
"""Answer the daily reads' questions with headless Claude Code on this machine's subscription.

The server keeps the questions of its own batch work (the daily reads of searched numbers and their evidence reviews)
in a queue when TALLY_LLM_QUEUE=1 (llm.py, batchread.py). This worker starts a pass of the reads that are due, takes the
questions as they come, answers each with one `claude -p` call that has no tools, and hands the answers back. The server
checks every answer against the pages it fetched, exactly as it checks the API's. Work a visitor starts never comes here.

It runs in rounds short enough for a scheduled agent session to wait on, and says on its last line what to do next:

    python3 infra/llm_worker.py              # one round of up to 8 minutes
    MORE left=212 ...                         -> run it again
    DONE read=287 failed=3 waiting=0 ...      -> the pass has ended

No key is stored here: the site's operator token is read at start from the parameter store with this machine's own AWS
credentials (or taken from TALLY_OPS_TOKEN), and Claude Code signs in the way this machine already does. On a fleet
machine that is the login's pool launcher, which gives each call a session credential of its own."""
import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SITE = os.environ.get("TALLY_SITE", "https://tallycatalog.com").rstrip("/")
POOL = os.path.expanduser("~/.claude/fleet/bin/fleet-pool-run.sh")
CLAUDE = shlex.split(os.environ["TALLY_CLAUDE"]) if os.environ.get("TALLY_CLAUDE") else ([POOL, "claude"] if os.access(POOL, os.X_OK) else ["claude"])
# Inside a fleet session these name the session's own credential, which a child process cannot use: without them the pool
# launcher gives the call a credential of its own, as it does for a command typed at this login's shell.
SESSION_ONLY = ("ANTHROPIC_BASE_URL", "FLEET_CRED_SID", "FLEET_WORKER_CRED", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION")
CALL_SECONDS = 150   # one question
STOP_AFTER = 5       # questions failing in a row before the round gives up (a spent limit, a lost login)
_lock = threading.Lock()
stats = {"answered": 0, "failed": 0, "in": 0, "out": 0, "usd": 0.0, "row": 0, "last_error": ""}


def token():
    if os.environ.get("TALLY_OPS_TOKEN"):
        return os.environ["TALLY_OPS_TOKEN"]
    env = dict(os.environ, AWS_PROFILE=os.environ.get("TALLY_AWS_PROFILE") or os.environ.get("AWS_PROFILE") or "admin", AWS_PAGER="")
    r = subprocess.run(["aws", "ssm", "get-parameter", "--region", "us-east-1", "--name", "/tally/ops-token", "--with-decryption",
                        "--query", "Parameter.Value", "--output", "text"], capture_output=True, text=True, timeout=60, env=env)
    if r.returncode or not r.stdout.strip():
        sys.exit("DONE could not read the operator token from the parameter store: " + r.stderr.strip()[-200:])
    return r.stdout.strip()


def post(path, body=None, tries=6):
    """POST to the site. A deploy switches copies of the app in a few seconds: those answers are tried again."""
    req = urllib.request.Request(SITE + path, data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json", "User-Agent": "tally-llm-worker"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                sys.exit("DONE the site refused the operator token, or does not have this version yet (404)")
            err = f"HTTP {e.code}"
        except (urllib.error.URLError, OSError, ValueError) as e:
            err = type(e).__name__
        time.sleep(min(30, 3 * (i + 1)))
    raise RuntimeError("the site did not answer: " + err)


def ask(job):
    """One question to Claude Code: (text, None) or (None, why not)."""
    system, user = job["system"], job["user"]
    if len(system.encode()) > 100000:  # a command line has a size limit; a very long instruction goes in with the question
        system, user = "Follow the instructions at the top of the message. Return only one JSON object, no prose.", system + "\n\n" + user
    env = {k: v for k, v in os.environ.items() if k not in SESSION_ONLY}
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(job.get("max_tokens") or 8000)
    cmd = CLAUDE + ["-p", "--model", job["model"], "--system-prompt", system, "--tools", "", "--effort", "low", "--output-format", "json",
                    "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence", "--setting-sources", "project,local"]
    try:
        r = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=CALL_SECONDS, env=env, cwd=WORK)
    except subprocess.TimeoutExpired:
        return None, "no answer in %d seconds" % CALL_SECONDS
    try:
        out = json.loads(r.stdout)
    except ValueError:
        return None, ("claude exited %d: " % r.returncode) + (r.stdout.strip() or r.stderr.strip())[-200:]
    u = out.get("usage") or {}
    with _lock:
        stats["in"] += sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        stats["out"] += u.get("output_tokens") or 0
        stats["usd"] += out.get("total_cost_usd") or 0
    if out.get("is_error") or not isinstance(out.get("result"), str):
        return None, str(out.get("result") or out.get("subtype") or "no result")[:200]
    return ("" if out.get("stop_reason") == "refusal" else out["result"]), None  # a declined question is an empty answer, as with the API


def answer(job):
    text, why = ask(job)
    with _lock:
        stats["answered" if why is None else "failed"] += 1
        stats["row"] = 0 if why is None else stats["row"] + 1
        if why:
            stats["last_error"] = why
    try:
        post("/ops/llm/done", {"id": job["id"], "text": text, "error": why})
    except RuntimeError as e:
        with _lock:
            stats["last_error"] = str(e)


def line(word, state):
    q = state.get("queue") or {}
    return (f"{word} read={state.get('read', 0)} failed={state.get('failed', 0)} waiting={state.get('waiting', 0)} left={state.get('left', 0)} of {state.get('due', 0)} due; "
            f"this round: {stats['answered']} questions answered, {stats['failed']} not, {stats['in']:,} tokens in, {stats['out']:,} out "
            f"(${stats['usd']:.2f} at API prices, paid by the subscription)"
            + (f"; last error: {stats['last_error']}" if stats["last_error"] else "") + (f"; pass error: {state['error']}" if state.get("error") else "")
            + (f"; questions still queued: {q.get('waiting', 0) + q.get('taken', 0)}" if q.get("waiting") or q.get("taken") else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=8, help="how long one round may last")
    ap.add_argument("--parallel", type=int, default=6, help="questions answered at once")
    a = ap.parse_args()
    began = time.time()
    stop_taking = began + a.minutes * 60 - CALL_SECONDS - 15  # what is in hand then still has time to finish inside the round
    state = post("/ops/llm/start")
    if not (state.get("queue") or {}).get("on"):
        print("DONE the queue is off on the server (TALLY_LLM_QUEUE): its batch work goes through the API key")
        return 0
    restarts, pool, hand = 0, ThreadPoolExecutor(a.parallel), set()
    while True:
        hand = {f for f in hand if not f.done()}
        halted = stats["row"] >= STOP_AFTER
        taking = time.time() < stop_taking and not halted
        state = post("/ops/llm/take?n=%d" % (a.parallel - len(hand) if taking else 0))
        for job in state.get("jobs") or []:
            hand.add(pool.submit(answer, job))
        q = state.get("queue") or {}
        if halted and not hand:
            print(line("DONE stopped after %d questions failed in a row;" % STOP_AFTER, state))
            return 2
        if not state.get("running") and not hand and not q.get("waiting") and not q.get("taken"):
            again = state.get("started") is None or (state.get("waiting") and state.get("read"))  # the app restarted mid-pass, or some reads lost their answer while others got theirs
            if again and restarts < 3 and taking:
                restarts += 1
                post("/ops/llm/start")
                continue
            print(line("DONE", state))
            return 0
        if not taking and not hand:
            print(line("MORE", state))
            return 0
        time.sleep(1 if state.get("jobs") else 2)


if __name__ == "__main__":
    TOKEN = token()
    WORK = tempfile.mkdtemp(prefix="tally-llm-")  # an empty directory: no project instructions or files for the session to pick up
    try:
        sys.exit(main())
    except RuntimeError as e:
        print("MORE " + str(e))
        sys.exit(0)
