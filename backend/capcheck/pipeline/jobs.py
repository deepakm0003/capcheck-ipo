"""Dispatches extraction jobs.

Extraction runs in two steps on two workers. The parsing worker reads the PDF and has no
internet access; when the AI label check is on, it hands the job to the LLM worker, which can
reach the model provider but never parses a PDF.

rq      Redis queues "parse" and "llm", consumed by the workers (Docker / production); run more parse workers for more
        IPOs at a time
thread  background thread in the API process (local development without Redis)
inline  run before returning (tests)
"""

from __future__ import annotations

import threading
from uuid import UUID

from capcheck.config import get_settings
from capcheck.pipeline.extraction import run_job, run_job_by_id, run_label_check_by_id, run_label_check_job

PARSE_QUEUE = "parse"
LLM_QUEUE = "llm"
JOB_TIMEOUT_SECONDS = 3600  # a 2,000-page file, or one with many scanned pages
LLM_TIMEOUT_SECONDS = 300


def _queue(name: str):
    from redis import Redis
    from rq import Queue

    return Queue(name, connection=Redis.from_url(get_settings().redis_url))


def _enqueue_in_order(job_ids: list[UUID], repo) -> None:
    """Puts jobs on the parse queue so that the documents of one IPO are read one after another,
    while other IPOs are read by any free worker at the same time. Each job waits for the last one
    queued for its IPO, whether that one succeeds or fails."""
    from rq.job import Dependency, Job

    queue = _queue(PARSE_QUEUE)
    redis = queue.connection
    for job_id in job_ids:
        ipo = repo.get_job(job_id).ipo_id
        key = f"capcheck:last-parse:{ipo}"
        with redis.lock(f"{key}:lock", timeout=30):
            last = redis.get(key)
            last = last.decode() if isinstance(last, bytes) else last
            waits = Dependency([last], allow_failure=True) if last and Job.exists(last, connection=redis) else None
            queued = queue.enqueue(run_job_by_id, str(job_id), job_timeout=JOB_TIMEOUT_SECONDS, depends_on=waits)
            redis.set(key, queued.id, ex=24 * 3600)


def enqueue_label_check(job_id: UUID) -> None:
    _queue(LLM_QUEUE).enqueue(run_label_check_by_id, str(job_id), job_timeout=LLM_TIMEOUT_SECONDS)


def dispatch(job_id: UUID, *, repo, store, audit) -> None:
    backend = get_settings().job_backend
    if backend == "rq":
        _enqueue_in_order([job_id], repo)
        return

    def then(jid: UUID) -> None:
        run_label_check_job(jid, repo=repo, audit=audit)

    kwargs = {"repo": repo, "store": store, "audit": audit, "after": then}
    if backend == "thread":
        threading.Thread(target=run_job, args=(job_id,), kwargs=kwargs, daemon=True).start()
    else:
        run_job(job_id, **kwargs)


def dispatch_many(job_ids: list[UUID], *, repo, store, audit) -> None:
    """Several documents, read one after another in the order given. The order matters: each
    document is cross-checked against the ones read before it (the RHP first, then the ad, the
    anchor letter and the exchange's sheets). With Redis each job waits for the one before it."""
    backend = get_settings().job_backend
    if backend == "rq":
        _enqueue_in_order(job_ids, repo)
        return

    def then(jid: UUID) -> None:
        run_label_check_job(jid, repo=repo, audit=audit)

    def run_all() -> None:
        for job_id in job_ids:
            run_job(job_id, repo=repo, store=store, audit=audit, after=then)

    if backend == "thread":
        threading.Thread(target=run_all, daemon=True).start()
    else:
        run_all()
