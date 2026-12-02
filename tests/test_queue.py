import time

import pytest
from fastapi.testclient import TestClient

from label_station.api import create_app
from label_station.printers.base import PrinterStatus, PrintResult
from label_station.printers.virtual import VirtualPrinter
from label_station.service import LabelService


class SwitchablePrinter(VirtualPrinter):
    """Virtual printer that can be switched off, and can fail the next print."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.on = True
        self.fail_next = None  # None | "off" (switches off while printing) | "error"
        self.printed = 0

    def _read_status(self):
        if self.on:
            return PrinterStatus(online=True, ready=True, message="Ready")
        return PrinterStatus(online=False, ready=False, message="switched off")

    def _print(self, rasters, media, cut):
        if self.fail_next == "off":
            self.fail_next, self.on = None, False
            return PrintResult(False, "printer went away")
        if self.fail_next == "error":
            self.fail_next = None
            return PrintResult(False, "paper jam")
        self.printed += len(rasters)
        return super()._print(rasters, media, cut)


@pytest.fixture
def svc(config, tmp_path):
    s = LabelService(config)
    p = SwitchablePrinter("sw", "Switchable", {"emulate": "QL-700", "directory": str(tmp_path / "out")}, "62")
    p.status_max_age = 0
    s.printers["sw"] = p
    return s, p


def test_queued_while_off_then_printed_in_order(svc):
    s, p = svc
    p.on = False
    _, r1, j1 = s.print("text", {"text": "first"}, "sw")
    _, r2, j2 = s.print("text", {"text": "second"}, "sw", copies=2)
    assert r1.details["queued"] and r2.details["queued"] and "switched off" in r1.message
    assert [j["id"] for j in s.history.queued("sw")] == [j1, j2]
    s.queue.run_once()  # still off: nothing happens
    assert p.printed == 0 and s.history.get(j1)["message"] == "Waiting: switched off"
    p.on = True
    s.queue.run_once()
    assert p.printed == 3
    assert [s.history.get(j)["state"] for j in (j1, j2)] == ["printed", "printed"]
    assert "after waiting" in s.history.get(j1)["message"]


def test_new_jobs_wait_behind_queued_ones(svc):
    s, p = svc
    p.on = False
    _, _, j1 = s.print("text", {"text": "old"}, "sw")
    p.on = True  # back on, but the old job hasn't printed yet
    _, r2, j2 = s.print("text", {"text": "new"}, "sw")
    assert r2.details["queued"]  # keeps the order
    s.queue.run_once()
    assert p.printed == 2 and s.history.get(j2)["state"] == "printed"


def test_cancel(svc):
    s, p = svc
    p.on = False
    _, _, j1 = s.print("text", {"text": "x"}, "sw")
    assert s.queue.cancel(j1)
    assert not s.queue.cancel(j1)  # only waiting jobs can be cancelled
    p.on = True
    s.queue.run_once()
    assert p.printed == 0 and s.history.get(j1)["state"] == "cancelled"


def test_printer_goes_away_while_printing_keeps_job(svc):
    s, p = svc
    p.on = False
    _, _, j1 = s.print("text", {"text": "a"}, "sw")
    _, _, j2 = s.print("text", {"text": "b"}, "sw")
    p.on, p.fail_next = True, "off"
    s.queue.run_once()
    assert [s.history.get(j)["state"] for j in (j1, j2)] == ["queued", "queued"]
    p.on = True
    s.queue.run_once()
    assert [s.history.get(j)["state"] for j in (j1, j2)] == ["printed", "printed"]


def test_real_errors_fail_instead_of_waiting(svc):
    s, p = svc
    p.fail_next = "error"
    _, result, job_id = s.print("text", {"text": "x"}, "sw")
    assert not result.ok and s.history.get(job_id)["state"] == "failed"


def test_direct_print_switched_off_mid_job_is_queued(svc):
    s, p = svc
    p.fail_next = "off"
    _, result, job_id = s.print("text", {"text": "x"}, "sw")
    assert result.details.get("queued") and s.history.get(job_id)["state"] == "queued"


def test_expiry(svc):
    s, p = svc
    p.on = False
    _, _, j1 = s.print("text", {"text": "x"}, "sw")
    s.history.update(j1, created_at=time.time() - 25 * 3600)
    s.queue.run_once()
    job = s.history.get(j1)
    assert job["state"] == "cancelled" and "Expired" in job["message"]


def test_batch_is_queued_and_printed(svc):
    s, p = svc
    p.on = False
    _, result, job_id = s.print_batch("serial", [{"serial": "A"}, {"serial": "B"}], "sw")
    assert result.details["queued"]
    p.on = True
    s.queue.run_once()
    assert p.printed == 2 and s.history.get(job_id)["state"] == "printed"


def test_interrupted_printing_is_not_repeated(svc):
    s, p = svc
    p.on = False
    _, _, j1 = s.print("text", {"text": "x"}, "sw")
    s.history.update(j1, state="printing")  # as if the service died while printing it
    s.queue.start()
    s.queue.stop()
    assert s.history.get(j1)["state"] == "failed"


def test_api(config, tmp_path):
    app = create_app(config)
    s = app.state.service
    p = SwitchablePrinter("sw", "Switchable", {"emulate": "QL-700", "directory": str(tmp_path / "o")}, "62")
    p.status_max_age, p.on = 0, False
    s.printers["sw"] = p
    c = TestClient(app)
    r = c.post("/api/print", json={"template": "text", "data": {"text": "x"}, "printer": "sw"})
    assert r.status_code == 202 and r.json()["queued"]
    q = c.get("/api/queue").json()
    assert len(q) == 1 and q[0]["printer"] == "sw" and q[0]["message"].startswith("Waiting")
    jid = q[0]["id"]
    assert c.post(f"/api/queue/{jid}/cancel").json()["ok"]
    assert c.post(f"/api/queue/{jid}/cancel").status_code == 409
    assert c.post("/api/queue/99999/cancel").status_code == 404
    assert c.get("/api/queue").json() == []
    assert c.get("/api/history").json()[0]["state"] == "cancelled"


def test_history_migration_adds_state(tmp_path):
    import json
    import sqlite3

    from label_station.history import History

    db = sqlite3.connect(tmp_path / "h.db")
    db.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL, template TEXT NOT NULL,
        title TEXT NOT NULL, data TEXT NOT NULL, printer TEXT NOT NULL, media TEXT NOT NULL, orientation TEXT NOT NULL DEFAULT 'auto',
        length_mm REAL, copies INTEGER NOT NULL DEFAULT 1, ok INTEGER NOT NULL, message TEXT NOT NULL DEFAULT '',
        favorite INTEGER NOT NULL DEFAULT 0, kind TEXT NOT NULL DEFAULT 'single')""")
    for ok in (1, 0):
        db.execute("INSERT INTO jobs (created_at, template, title, data, printer, media, ok) VALUES (1, 't', 't', ?, 'p', 'm', ?)",
                   (json.dumps({}), ok))
    db.commit()
    db.close()
    assert [j["state"] for j in History(tmp_path / "h.db").list()] in (["printed", "failed"], ["failed", "printed"])
