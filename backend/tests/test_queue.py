"""Documents of one IPO are read in order; other IPOs need not wait for them.

The last test needs a real Redis (CAPCHECK_TEST_REDIS_URL, set by scripts/test-db.sh); it is skipped otherwise."""

import os
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from capcheck.pipeline import jobs

READ: list[str] = []


def record_reading(job_id: str) -> None:
    READ.append(job_id)
    if job_id.endswith("0"):
        raise RuntimeError("this document could not be read")


class FakeRedis(dict):
    def lock(self, name, timeout):
        return nullcontext()

    def set(self, key, value, ex=None):
        self[key] = value


def repo_of(ipo_of: dict):
    return SimpleNamespace(get_job=lambda j: SimpleNamespace(ipo_id=ipo_of[j]))


def test_each_document_waits_for_the_last_one_of_its_ipo(monkeypatch):
    sent = []
    redis = FakeRedis()

    def enqueue(fn, job_id, job_timeout, depends_on):
        sent.append((job_id, depends_on.dependencies if depends_on else None, depends_on and depends_on.allow_failure))
        return SimpleNamespace(id=f"rq-{job_id}")

    monkeypatch.setattr(jobs, "_queue", lambda name: SimpleNamespace(connection=redis, enqueue=enqueue))
    monkeypatch.setattr("rq.job.Job.exists", lambda job_id, connection: True)
    a1, a2, b1, a3 = (uuid4() for _ in range(4))
    repo = repo_of({a1: "A", a2: "A", b1: "B", a3: "A"})
    jobs._enqueue_in_order([a1, a2, b1], repo)
    jobs._enqueue_in_order([a3], repo)  # a later upload to the same IPO
    assert [(j, d) for j, d, _ in sent] == [
        (str(a1), None), (str(a2), [f"rq-{a1}"]), (str(b1), None), (str(a3), [f"rq-{a2}"])]
    assert sent[1][2] is True  # a file that cannot be read must not block the next one


def test_an_expired_job_does_not_hold_up_the_next(monkeypatch):
    sent, redis = [], FakeRedis({"capcheck:last-parse:A": b"rq-old"})

    def enqueue(fn, job_id, job_timeout, depends_on):
        sent.append(depends_on)
        return SimpleNamespace(id="rq-new")

    monkeypatch.setattr(jobs, "_queue", lambda name: SimpleNamespace(connection=redis, enqueue=enqueue))
    monkeypatch.setattr("rq.job.Job.exists", lambda job_id, connection: False)
    job = uuid4()
    jobs._enqueue_in_order([job], repo_of({job: "A"}))
    assert sent == [None] and redis["capcheck:last-parse:A"] == "rq-new"


@pytest.mark.skipif("CAPCHECK_TEST_REDIS_URL" not in os.environ, reason="needs Redis")
def test_the_order_holds_in_a_real_queue(monkeypatch):
    from redis import Redis
    from rq import Queue, SimpleWorker
    from rq.registry import DeferredJobRegistry
    from rq.timeouts import TimerDeathPenalty

    class Worker(SimpleWorker):
        death_penalty_class = TimerDeathPenalty  # signals do not exist on Windows

    connection = Redis.from_url(os.environ["CAPCHECK_TEST_REDIS_URL"])
    queue = Queue(f"parse-test-{uuid4()}", connection=connection)
    monkeypatch.setattr(jobs, "_queue", lambda name: queue)
    monkeypatch.setattr(jobs, "run_job_by_id", record_reading)
    first = str(uuid4())[:-1] + "0"  # fails
    ids = [first, *(str(uuid4())[:-1] + "1" for _ in range(3))]
    ipos = {ids[0]: "A", ids[1]: "A", ids[2]: "B", ids[3]: "A"}
    READ.clear()
    prefix = uuid4()
    jobs._enqueue_in_order(ids, SimpleNamespace(get_job=lambda j: SimpleNamespace(ipo_id=f"{prefix}{ipos[j]}")))
    assert queue.count == 2 and DeferredJobRegistry(queue=queue).count == 2  # A's first and B's are ready now
    Worker([queue], connection=connection).work(burst=True)
    assert [j for j in READ if ipos[j] == "A"] == [ids[0], ids[1], ids[3]] and ids[2] in READ
