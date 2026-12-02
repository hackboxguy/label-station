"""Print queue: jobs for printers that are switched off / need attention wait and print later.

Queued jobs are rows in the history database with state "queued" (so they survive restarts).
A background thread checks the printers that have waiting jobs and prints them, oldest first,
as soon as the printer is ready. Jobs can be cancelled while they wait; after MAX_AGE they expire.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import LabelService

log = logging.getLogger(__name__)

MAX_AGE = 24 * 3600  # don't print surprises a day later
INTERVAL = 5.0


class JobQueue:
    def __init__(self, service: "LabelService", interval: float = INTERVAL, max_age: float = MAX_AGE):
        self.service = service
        self.interval = interval
        self.max_age = max_age
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._run_lock = threading.Lock()

    # -- lifecycle --------------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        # a job that was being printed when the service stopped: don't risk printing it twice
        for job in self.service.history.list(limit=500):
            if job["state"] == "printing":
                self.service.history.update(job["id"], state="failed", message="Interrupted (the service restarted) – print it again if needed")
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="print-queue", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self.interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.run_once()
            except Exception:  # never let the worker die
                log.exception("print queue")

    # -- work -------------------------------------------------------------------------
    def cancel(self, job_id: int) -> bool:
        return self.service.history.update(job_id, only_if_state="queued", state="cancelled", message="Cancelled")

    def run_once(self) -> None:
        with self._run_lock:
            history = self.service.history
            now = time.time()
            by_printer: dict[str, list[dict]] = {}
            for job in history.queued():
                if now - job["created_at"] > self.max_age:
                    history.update(job["id"], only_if_state="queued", state="cancelled",
                                   message="Expired: the printer wasn't ready within 24 hours")
                    continue
                by_printer.setdefault(job["printer"], []).append(job)
            for printer_id, jobs in by_printer.items():
                self._run_printer(printer_id, jobs)

    def _run_printer(self, printer_id: str, jobs: list[dict]) -> None:
        history = self.service.history
        printer = self.service.printers.get(printer_id)
        if printer is None:
            for job in jobs:
                history.update(job["id"], only_if_state="queued", state="failed",
                               message=f"Printer '{printer_id}' is no longer configured")
            return
        ready, why = self.service.availability(printer, fresh=True)
        if not ready:
            for job in jobs:  # keep the reason current for the UI
                if job["message"] != f"Waiting: {why}":
                    history.update(job["id"], only_if_state="queued", message=f"Waiting: {why}")
            return
        for job in jobs:
            # claim it: a job cancelled a moment ago must not print
            if not history.update(job["id"], only_if_state="queued", message="Printing…", state="printing"):
                continue
            try:
                result = self.service.print_stored(job)
            except ValueError as exc:  # e.g. the template/image no longer exists
                history.update(job["id"], state="failed", ok=0, message=str(exc))
                continue
            if result.ok:
                history.update(job["id"], state="printed", ok=1, message=f"{result.message} (after waiting)")
                continue
            ready, why = self.service.availability(printer, fresh=True)
            if not ready:  # went away again: keep this and the remaining jobs
                history.update(job["id"], state="queued", message=f"Waiting: {why}")
                return
            history.update(job["id"], state="failed", ok=0, message=result.message)
