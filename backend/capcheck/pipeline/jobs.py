"""Dispatches extraction jobs.

Extraction runs in two steps on two workers. The parsing worker reads the PDF and has no
internet access; when the AI label check is on, it hands the job to the LLM worker, which can
reach the model provider but never parses a PDF.

rq      Redis queues "parse" and "llm", consumed by the two workers (Docker / production)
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


def enqueue_label_check(job_id: UUID) -> None:
    _queue(LLM_QUEUE).enqueue(run_label_check_by_id, str(job_id), job_timeout=LLM_TIMEOUT_SECONDS)


def dispatch(job_id: UUID, *, repo, store, audit) -> None:
    backend = get_settings().job_backend
    if backend == "rq":
        _queue(PARSE_QUEUE).enqueue(run_job_by_id, str(job_id), job_timeout=JOB_TIMEOUT_SECONDS)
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
    anchor letter and the exchange's sheets). With Redis the parse queue keeps the order."""
    backend = get_settings().job_backend
    if backend == "rq":
        for job_id in job_ids:
            _queue(PARSE_QUEUE).enqueue(run_job_by_id, str(job_id), job_timeout=JOB_TIMEOUT_SECONDS)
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
