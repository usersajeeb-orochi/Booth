"""A single-worker job queue with progress, cancellation and change notification (for server-sent events)."""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable, Optional

from . import render
from .schemas import RenderParams

log = logging.getLogger("booth.jobs")


class Job:
    """A render job (params) or a generic task (fn(progress, cancel) -> result dict, e.g. transcription)."""

    def __init__(self, params: Optional[RenderParams] = None, kind: str = "render", title: str = "",
                 fn: Optional[Callable] = None) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.params = params
        self.kind = kind
        self.fn = fn
        self._title = title
        self.status = "queued"            # queued | running | done | error | cancelled
        self.stage = "Waiting in line"
        self.progress = 0.0
        self.detail = ""
        self.result: Optional[dict] = None
        self.error: Optional[str] = None
        self.created = time.time()
        self.started: Optional[float] = None
        self.finished: Optional[float] = None
        self.cancel = threading.Event()
        self.ver = 0
        self._cond = threading.Condition()

    def set(self, **kw: Any) -> None:
        with self._cond:
            for k, v in kw.items():
                setattr(self, k, v)
            self.ver += 1
            self._cond.notify_all()

    def wait(self, after: int, timeout: float = 15.0) -> int:
        with self._cond:
            if self.ver == after and self.status in ("queued", "running"):
                self._cond.wait(timeout)
            return self.ver

    def snapshot(self, queue_pos: int = 0) -> dict:
        elapsed = (self.finished or time.time()) - self.started if self.started else 0.0
        eta = None
        if self.status == "running" and self.progress > 0.06:
            eta = max(0.0, elapsed / self.progress - elapsed)
        return {"id": self.id, "status": self.status, "stage": self.stage, "progress": round(self.progress, 4),
                "detail": self.detail, "elapsed": round(elapsed, 1), "eta": None if eta is None else round(eta, 1),
                "queue_pos": queue_pos, "error": self.error,
                "result": self.result if self.status == "done" else None,
                "kind": self.kind,
                "title": self._title or (self.params and (self.params.title or " ".join(self.params.script.split()[:6]))) or ""}


class JobManager:
    def __init__(self) -> None:
        self._q: "queue.Queue[Job]" = queue.Queue()
        self._jobs: "OrderedDict[str, Job]" = OrderedDict()
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._run, name="booth-worker", daemon=True)
        self._worker.start()

    def submit(self, params: RenderParams) -> Job:
        return self._enqueue(Job(params))

    def submit_task(self, kind: str, title: str, fn: Callable) -> Job:
        """Queue any long task. fn(progress, cancel) returns the result dict shown to the page when it finishes."""
        return self._enqueue(Job(None, kind, title, fn))

    def _enqueue(self, job: Job) -> Job:
        with self._lock:
            self._jobs[job.id] = job
            while len(self._jobs) > 40:
                old_id, old = next(iter(self._jobs.items()))
                if old.status in ("queued", "running"):
                    break
                self._jobs.popitem(last=False)
        self._q.put(job)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def position(self, job: Job) -> int:
        if job.status != "queued":
            return 0
        with self._lock:
            waiting = [j for j in self._jobs.values() if j.status == "queued"]
        return (waiting.index(job) + 1) if job in waiting else 0

    def recent(self) -> list[dict]:
        with self._lock:
            jobs = list(self._jobs.values())[-12:]
        return [j.snapshot(self.position(j)) for j in reversed(jobs)]

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if not job or job.status not in ("queued", "running"):
            return False
        job.cancel.set()
        if job.status == "queued":
            job.set(status="cancelled", stage="Cancelled", finished=time.time())
        return True

    def busy(self) -> bool:
        with self._lock:
            return any(j.status in ("queued", "running") for j in self._jobs.values())

    def _run(self) -> None:
        while True:
            job = self._q.get()
            if job.status != "queued":          # cancelled while waiting
                continue
            job.set(status="running", stage="Starting", started=time.time())

            def progress(stage: str, frac: float, detail: str = "", _j=job) -> None:
                _j.set(stage=stage, progress=max(_j.progress, min(0.999, frac)), detail=detail)

            try:
                meta = job.fn(progress, job.cancel) if job.fn else render.render(job.params, progress, job.cancel)
                job.set(status="done", stage="Done", progress=1.0, detail="", result=meta, finished=time.time())
            except render.Cancelled:
                job.set(status="cancelled", stage="Cancelled", finished=time.time())
            except render.RenderError as e:
                job.set(status="error", stage="Failed", error=str(e), finished=time.time())
            except Exception as e:                                       # unexpected: log the trace, show a clean line
                log.exception("render failed")
                job.set(status="error", stage="Failed", error=f"Something went wrong: {e}", finished=time.time())
