"""HTTP API and web UI (FastAPI)."""
from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import quote
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .batch import MAX_ROWS, parse_rows
from .images import MAX_UPLOAD_BYTES, ImageError
from .config import Config
from .network import NetworkScanner
from .service import LabelService
from .templates import all_templates, get_template

STATIC_DIR = Path(__file__).parent / "static"


class RenderRequest(BaseModel):
    template: str
    data: dict[str, Any] = Field(default_factory=dict)
    printer: str | None = None
    media: str | None = None
    orientation: Literal["auto", "banner", "across"] = "auto"
    length_mm: float | None = Field(default=None, ge=0, le=1000)


class PrintRequest(RenderRequest):
    copies: int = Field(default=1, ge=1, le=100)
    cut: bool = True


class BatchParseRequest(BaseModel):
    template: str
    text: str = Field(max_length=500_000)
    mapping: dict[str, str | None] | None = None  # {field: column header}


class BatchPrintRequest(BaseModel):
    template: str
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_ROWS)
    printer: str | None = None
    media: str | None = None
    orientation: Literal["auto", "banner", "across"] = "auto"
    length_mm: float | None = Field(default=None, ge=0, le=1000)
    copies: int = Field(default=1, ge=1, le=20)
    cut: bool = True


class FavoriteRequest(BaseModel):
    favorite: bool


class UIStaticFiles(StaticFiles):
    """Static UI files that browsers revalidate on every load (ETag -> cheap 304), so an
    updated web app shows up on a normal refresh instead of a stale cached copy."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _status_dict(status) -> dict:
    """Status plus its age by the server's clock (viewers' clocks may be off)."""
    d = status.to_dict()
    d["age_s"] = max(0, round(time.time() - status.checked_at))
    return d


def create_app(config: Config) -> FastAPI:
    service = LabelService(config)
    scanner = NetworkScanner()
    app = FastAPI(title="label-station", version=__version__)
    app.state.service = service

    def bad_request(exc: Exception) -> HTTPException:
        return HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/templates")
    def templates():
        return [t.to_dict() for t in all_templates()]

    @app.get("/api/printers")
    def printers():
        out = []
        for p in service.printers.values():
            info = p.info()
            info["status"] = _status_dict(p.status())
            info["default"] = p.id == config.default_printer
            out.append(info)
        return out

    @app.get("/api/printers/{printer_id}/status")
    def printer_status(printer_id: str, fresh: bool = False):
        try:
            p = service.printer(printer_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        return _status_dict(p.status(max_age=0 if fresh else None))

    def png_response(label, extra: dict[str, str] | None = None) -> Response:
        w, h = label.size_mm
        return Response(
            content=label.png(),
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "X-Label-Width-Mm": str(w),
                "X-Label-Height-Mm": str(h),
                "X-Label-Media": label.media.id,
                # HTTP headers are ASCII-only: percent-encode ("12 × 40 mm labels")
                "X-Label-Media-Name": quote(label.media.name),
                **(extra or {}),
            },
        )

    @app.post("/api/preview")
    def preview(req: RenderRequest):
        try:
            label = service.render(req.template, req.data, req.printer, req.media, req.orientation, req.length_mm)
        except ValueError as exc:
            raise bad_request(exc) from None
        return png_response(label)

    @app.post("/api/print")
    async def do_print(req: PrintRequest):
        try:
            label, result, job_id = await run_in_threadpool(
                service.print, req.template, req.data, req.printer, req.media, req.orientation, req.length_mm, req.copies, req.cut
            )
        except ValueError as exc:
            raise bad_request(exc) from None
        body = {
            "ok": result.ok,
            "message": result.message,
            "job_id": job_id,
            "printer": label.printer.id,
            "media": label.media.id,
            "size_mm": label.size_mm,
            "details": result.details,
        }
        if not result.ok:
            raise HTTPException(status_code=502, detail=body)
        return body

    @app.post("/api/images")
    async def upload_image(request: Request):
        """Upload a picture as the raw request body (e.g. curl --data-binary @logo.png)."""
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "image too large")
        data = await request.body()
        try:
            return await run_in_threadpool(service.images.save, data)
        except ImageError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/images/{image_id}")
    def get_image(image_id: str):
        try:
            path = service.images.path(image_id)
        except ImageError as exc:
            raise HTTPException(400, str(exc)) from None
        if not path.exists():
            raise HTTPException(404, "image not found")
        return Response(path.read_bytes(), media_type="image/png", headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.post("/api/batch/parse")
    def batch_parse(req: BatchParseRequest):
        try:
            return parse_rows(get_template(req.template), req.text, req.mapping)
        except ValueError as exc:
            raise bad_request(exc) from None

    @app.post("/api/batch/print")
    async def batch_print(req: BatchPrintRequest):
        try:
            labels, result, job_id = await run_in_threadpool(
                service.print_batch, req.template, req.rows, req.printer, req.media, req.orientation, req.length_mm, req.copies, req.cut
            )
        except ValueError as exc:
            raise bad_request(exc) from None
        body = {
            "ok": result.ok,
            "message": result.message,
            "job_id": job_id,
            "count": len(labels),
            "media": labels[0].media.id,
            "details": result.details,
        }
        if not result.ok:
            raise HTTPException(status_code=502, detail=body)
        return body

    @app.get("/api/network/devices")
    async def network_devices(refresh: bool = False):
        try:
            devices = await run_in_threadpool(scanner.devices, refresh)
        except Exception as exc:  # e.g. `ip` missing, no network
            raise HTTPException(status_code=500, detail=f"Network scan failed: {exc}") from None
        return {"scanned_at": scanner.scanned_at, "devices": [d.to_dict() for d in devices]}

    @app.get("/api/history")
    def history(limit: int = Query(50, ge=1, le=500), favorites: bool = False, q: str = ""):
        return service.history.list(limit=limit, favorites=favorites, query=q)

    @app.get("/api/history/{job_id}/preview")
    def history_preview(job_id: int):
        """The label as it was printed (stored printer, roll and layout); first label of a batch."""
        job = service.history.get(job_id)
        if not job:
            raise HTTPException(404, "job not found")
        batch = job.get("kind") == "batch"
        data = job["data"]["rows"][0] if batch else job["data"]
        try:
            label = service.render(job["template"], data, job["printer"], job["media"], job["orientation"], job["length_mm"])
        except ValueError:
            try:  # printer or roll no longer configured: show it on the default printer
                label = service.render(job["template"], data, orientation=job["orientation"], length_mm=job["length_mm"])
            except ValueError as exc:
                raise bad_request(exc) from None
        count = len(job["data"]["rows"]) if batch else 1
        return png_response(label, {"X-Label-Count": str(count)})

    @app.post("/api/history/{job_id}/reprint")
    async def reprint(job_id: int, copies: int | None = Query(None, ge=1, le=100)):
        job = service.history.get(job_id)
        if not job:
            raise HTTPException(404, "job not found")
        try:
            printer = service.printer(job["printer"])
        except ValueError as exc:
            raise bad_request(exc) from None
        if job.get("kind") == "batch":
            return await batch_print(
                BatchPrintRequest(
                    template=job["template"],
                    rows=job["data"]["rows"],
                    printer=printer.id,
                    media=None if printer.detects_media else job["media"],
                    orientation=job["orientation"],
                    length_mm=job["length_mm"],
                    copies=min(copies or job["copies"], 20),
                )
            )
        req = PrintRequest(
            template=job["template"],
            data=job["data"],
            printer=printer.id,
            # printers that report their roll re-layout for whatever is loaded now
            media=None if printer.detects_media else job["media"],
            orientation=job["orientation"],
            length_mm=job["length_mm"],
            copies=copies or job["copies"],
        )
        return await do_print(req)

    @app.post("/api/history/{job_id}/favorite")
    def favorite(job_id: int, req: FavoriteRequest):
        if not service.history.set_favorite(job_id, req.favorite):
            raise HTTPException(404, "job not found")
        return {"ok": True}

    @app.delete("/api/history/{job_id}")
    def delete_job(job_id: int):
        if not service.history.delete(job_id):
            raise HTTPException(404, "job not found")
        return {"ok": True}

    app.mount("/", UIStaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app
