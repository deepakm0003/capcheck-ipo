"""Dispatches extraction jobs.

rq      Redis queue consumed by the isolated parsing worker (Docker / production)
thread  background thread in the API process (local development without Redis)
inline  run before returning (tests)
"""

from __future__ import annotations

import threading
from uuid import UUID

from capcheck.config import get_settings
from capcheck.pipeline.extraction import run_job, run_job_by_id

PARSE_QUEUE = "parse"
JOB_TIMEOUT_SECONDS = 600


def dispatch(job_id: UUID, *, repo, store, audit) -> None:
    backend = get_settings().job_backend
    if backend == "rq":
        from redis import Redis
        from rq import Queue

        queue = Queue(PARSE_QUEUE, connection=Redis.from_url(get_settings().redis_url))
        queue.enqueue(run_job_by_id, str(job_id), job_timeout=JOB_TIMEOUT_SECONDS)
    elif backend == "thread":
        threading.Thread(target=run_job, args=(job_id,), kwargs={"repo": repo, "store": store, "audit": audit},
                         daemon=True).start()
    else:
        run_job(job_id, repo=repo, store=store, audit=audit)
