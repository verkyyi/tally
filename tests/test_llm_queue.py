import os
os.environ['TALLY_AUTOSYNC'] = '0'
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import batchread
import core
import db
import evidence
import llm


class Worker(threading.Thread):
    """Stands in for infra/llm_worker.py: takes questions and answers each with `reply(job)`."""
    def __init__(self, reply):
        super().__init__(daemon=True)
        self.reply, self.stop, self.seen = reply, threading.Event(), []

    def run(self):
        while not self.stop.is_set():
            for job in llm.take(4):
                self.seen.append(job)
                text, error = self.reply(job)
                llm.done(job["id"], text, error)
            time.sleep(0.01)


class QueueTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.object(llm, "QUEUE", True), patch.object(llm, "_worker", {"seen": 0.0, "answered": 0, "failed": 0, "last_error": None}), patch.object(llm, "_jobs", {})):
            p.start(); self.addCleanup(p.stop)

    def worker(self, reply):
        w = Worker(reply); w.start()
        self.addCleanup(w.join, 2); self.addCleanup(w.stop.set)
        llm.take(0)
        return w

    def test_outside_a_batch_the_api_answers(self):
        self.worker(lambda job: ('{"from": "worker"}', None))
        with patch.object(llm, "_c") as c:
            c.return_value.beta.messages.create.return_value.stop_reason = "end_turn"
            c.return_value.beta.messages.create.return_value.content = [type("B", (), {"type": "text", "text": '{"from": "api"}'})()]
            self.assertEqual(llm.ask_json("s", "u"), {"from": "api"})

    def test_a_batch_question_is_answered_by_the_worker(self):
        w = self.worker(lambda job: ('```json\n{"value": 42}\n```', None))
        with llm.batch(), patch.object(llm, "_c", side_effect=AssertionError("the API must not be called")):
            self.assertEqual(llm.ask_json("system words", "user words", max_tokens=123), {"value": 42})
        job = w.seen[0]
        self.assertEqual((job["user"], job["max_tokens"], job["model"]), ("user words", 123, llm.MODEL))
        self.assertTrue(job["system"].startswith("system words") and job["system"].endswith("no prose."))
        self.assertEqual(llm.queue_state()["answered"], 1)
        self.assertEqual(llm._jobs, {})

    def test_the_switch_off_sends_batch_work_to_the_api(self):
        with patch.object(llm, "QUEUE", False), llm.batch(), patch.object(llm, "_ask_worker", side_effect=AssertionError("the queue is off")), patch.object(llm, "_c") as c:
            c.return_value.beta.messages.create.return_value.stop_reason = "refusal"
            self.assertIsNone(llm.ask_json("s", "u"))

    def test_no_worker_is_not_an_answer(self):
        with llm.batch():
            self.assertRaises(llm.Unavailable, llm.ask_json, "s", "u")

    def test_a_worker_that_cannot_answer(self):
        self.worker(lambda job: (None, "limit reached"))
        with llm.batch():
            self.assertRaisesRegex(llm.Unavailable, "limit reached", llm.ask_json, "s", "u")
        self.assertEqual(llm.queue_state()["failed"], 1)

    def test_a_worker_that_leaves(self):
        llm.take(0)  # it was here a moment ago, and takes nothing more
        with patch.object(llm, "GONE", 0.2), patch.object(llm, "POLL", 0.05), llm.batch():
            self.assertRaisesRegex(llm.Unavailable, "left before answering", llm.ask_json, "s", "u")
        self.assertEqual(llm._jobs, {})

    def test_an_answer_that_never_comes(self):
        w = Worker(lambda job: (None, None)); w.reply = None
        llm.take(0)
        with patch.object(llm, "WAIT", 0.2), patch.object(llm, "POLL", 0.05), llm.batch():
            self.assertRaisesRegex(llm.Unavailable, "no answer in time", llm.ask_json, "s", "u")

    def test_the_review_does_not_swallow_a_missing_worker(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        m = {"id": None, "title": "Acme · headcount", "question": "How many people work at Acme?", "unit": "people"}
        ex = {"value": 120, "quote": "Acme employs 120 people", "evidence_url": "https://acme.example/about"}
        with llm.batch():
            self.assertRaises(llm.Unavailable, evidence.assess, m, ex, "About us. Acme employs 120 people in two offices.")
        self.assertEqual(db.q("SELECT * FROM evidence_reviews"), [])  # nothing is held against the number


class ReadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        p = patch('db.DB_PATH', tmp.name + '/test.db'); p.start(); self.addCleanup(p.stop)
        db.init()
        for i, title in enumerate(("Acme · headcount", "Bolt · valuation", "Cord · price"), 1):
            db.run("INSERT INTO metrics(id,question,title,kind,created_by,created_at,refreshes) VALUES(?,?,?,'direct','t',?,0)", (i, title + "?", title, db.now()))

    def test_one_read(self):
        m = db.one("SELECT * FROM metrics WHERE id=1")
        with patch.object(core, "run_now", return_value={"found": False}):
            self.assertEqual(core.read_searched(m), "read")
        self.assertEqual(core.metric(1)["read_failures"], 1)
        with patch.object(core, "run_now", side_effect=llm.Unavailable("no worker")):
            self.assertEqual(core.read_searched(m), "waiting")
        self.assertEqual((core.metric(1)["read_failures"], core.metric(1)["last_checked_at"]), (1, None))  # still due, and not counted
        with patch.object(core, "run_now", side_effect=RuntimeError("boom")):
            self.assertEqual(core.read_searched(m), "failed")
        self.assertEqual(core.metric(1)["read_failures"], 2)
        self.assertIsNotNone(core.metric(1)["last_checked_at"])

    def test_a_round_reads_a_few_of_those_due(self):
        read = []

        def run_now(mid):
            read.append(mid)
            db.run("UPDATE metrics SET last_checked_at=? WHERE id=?", (db.now(), mid))
            return {"found": True}
        with patch.object(core, "run_now", side_effect=run_now):
            self.assertEqual(core.refresh_searched(limit=2), 2)
            self.assertEqual(core.refresh_searched(limit=2), 1)
            self.assertEqual(core.refresh_searched(limit=2), 0)
        self.assertEqual(sorted(read), [1, 2, 3])
        self.assertEqual([due for _, due in core.searched_due()], [False, False, False])

    def test_a_pass_reads_everything_due_while_the_worker_is_there(self):
        llm._worker["seen"] = time.time()
        calls = []

        def one(m):
            calls.append((m["id"], getattr(llm._local, "batch", False)))
            return {1: "read", 2: "failed", 3: "waiting"}[m["id"]]
        with patch.object(llm, "QUEUE", True), patch.object(core, "read_searched", side_effect=one):
            self.assertTrue(batchread.start())
            for _ in range(200):
                if not batchread.state()["running"]:
                    break
                time.sleep(0.01)
        s = batchread.state()
        self.assertEqual((s["due"], s["read"], s["failed"], s["waiting"], s["left"], s["running"]), (3, 1, 1, 1, 0, False))
        self.assertEqual(sorted(calls), [(1, True), (2, True), (3, True)])  # each read ran as batch work

    def test_a_pass_ends_at_once_when_the_worker_has_gone(self):
        llm._worker["seen"] = 0.0
        with patch.object(llm, "QUEUE", True), patch.object(core, "read_searched", side_effect=AssertionError("no read without a worker")):
            batchread.start()
            for _ in range(200):
                if not batchread.state()["running"]:
                    break
                time.sleep(0.01)
        self.assertEqual(batchread.state()["waiting"], 3)

    def test_no_pass_with_the_queue_off(self):
        with patch.object(llm, "QUEUE", False):
            self.assertFalse(batchread.start())


if __name__ == "__main__":
    unittest.main()
