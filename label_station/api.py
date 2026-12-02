"""HTTP API and web UI (FastAPI)."""
from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import quote
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .auth import COOKIE, Authenticator, AuthUnavailable, RateLimiter, SessionSigner, SocketVerifier, parse_basic
from .batch import MAX_ROWS, parse_rows
from .images import MAX_UPLOAD_BYTES, ImageError
from contextlib import asynccontextmanager

from .config import Config
from .network import NetworkScanner
from .printers import PrinterError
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


class LoginRequest(BaseModel):
    user: str = Field(max_length=64)
    password: str = Field(max_length=512)


class SettingRequest(BaseModel):
    value: Any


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


# reachable without logging in
PUBLIC_PATHS = {"/login.html", "/style.css", "/api/login", "/api/logout", "/api/health"}


def create_app(config: Config, verifier=None) -> FastAPI:
    """``verifier`` overrides the PAM helper socket (tests, development)."""
    service = LabelService(config)
    scanner = NetworkScanner()

    @asynccontextmanager
    async def lifespan(_app):
        service.queue.start()
        yield
        service.queue.stop()

    app = FastAPI(title="label-station", version=__version__, lifespan=lifespan)
    app.state.service = service

    # -- login ------------------------------------------------------------------------
    auth_on = config.auth.enabled
    if auth_on:
        authenticator = Authenticator(verifier or SocketVerifier(config.auth.socket), config.auth.users)
        signer = SessionSigner.from_file(config.data_dir / "session.key")
        limiter = RateLimiter()

    def client_of(request: Request) -> str:
        return request.client.host if request.client else "?"

    async def check_password(request: Request, user: str, password: str) -> JSONResponse | None:
        """None if the credentials are good, else the error response to send."""
        client = client_of(request)
        wait = limiter.blocked_for(client)
        if wait:
            return JSONResponse({"detail": f"Too many failed logins – try again in {int(wait // 60) + 1} min"}, 429)
        try:
            ok = await run_in_threadpool(authenticator.check, user, password)
        except AuthUnavailable as exc:
            return JSONResponse({"detail": str(exc)}, 503)
        if ok:
            limiter.success(client)
            return None
        limiter.failure(client)
        return JSONResponse({"detail": "Wrong user name or password"}, 401)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        if not auth_on or request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        user = signer.user(request.cookies.get(COOKIE))
        if not user:
            creds = parse_basic(request.headers.get("authorization"))
            if creds:  # scripts: curl -u pi:password ...
                error = await check_password(request, *creds)
                if error is not None:
                    if error.status_code == 401:
                        error.headers["WWW-Authenticate"] = 'Basic realm="label-station"'
                    return error
                user = creds[0]
        if not user:
            if request.url.path.startswith("/api/"):
                return JSONResponse({"detail": "Login required"}, 401)
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login.html?next={quote(target)}", 303)
        request.state.user = user
        return await call_next(request)

    @app.post("/api/login")
    async def login(req: LoginRequest, request: Request):
        if not auth_on:
            return {"user": None, "auth": False}
        error = await check_password(request, req.user.strip(), req.password)
        if error is not None:
            return error
        response = JSONResponse({"user": req.user.strip(), "auth": True})
        response.set_cookie(
            COOKIE, signer.make(req.user.strip(), config.auth.session_days),
            max_age=config.auth.session_days * 86400, httponly=True, samesite="lax",
            secure=request.url.scheme == "https", path="/",
        )
        return response

    @app.post("/api/logout")
    def logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/api/me")
    def me(request: Request):
        return {"user": getattr(request.state, "user", None), "auth": auth_on}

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

    def printer_or_404(printer_id: str):
        try:
            return service.printer(printer_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None

    @app.get("/api/printers/{printer_id}/settings")
    async def printer_settings(printer_id: str):
        """Settings stored in the printer itself (e.g. Brother QL-700 auto power-off)."""
        p = printer_or_404(printer_id)
        try:
            return await run_in_threadpool(p.settings)
        except (PrinterError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None

    @app.put("/api/printers/{printer_id}/settings/{key}")
    async def change_printer_setting(printer_id: str, key: str, req: SettingRequest):
        p = printer_or_404(printer_id)
        try:
            return await run_in_threadpool(p.change_setting, key, req.value)
        except ValueError as exc:
            raise bad_request(exc) from None
        except (PrinterError, OSError) as exc:
            raise HTTPException(409, str(exc)) from None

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
            "queued": bool(result.details.get("queued")),
            "message": result.message,
            "job_id": job_id,
            "printer": label.printer.id,
            "media": label.media.id,
            "size_mm": label.size_mm,
            "details": result.details,
        }
        if not result.ok:
            raise HTTPException(status_code=502, detail=body)
        return JSONResponse(body, status_code=202 if body["queued"] else 200)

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
            "queued": bool(result.details.get("queued")),
            "message": result.message,
            "job_id": job_id,
            "count": len(labels),
            "media": labels[0].media.id,
            "details": result.details,
        }
        if not result.ok:
            raise HTTPException(status_code=502, detail=body)
        return JSONResponse(body, status_code=202 if body["queued"] else 200)

    @app.get("/api/network/devices")
    async def network_devices(refresh: bool = False):
        try:
            devices = await run_in_threadpool(scanner.devices, refresh)
        except Exception as exc:  # e.g. `ip` missing, no network
            raise HTTPException(status_code=500, detail=f"Network scan failed: {exc}") from None
        return {"scanned_at": scanner.scanned_at, "devices": [d.to_dict() for d in devices]}

    @app.get("/api/queue")
    def queue_list():
        """Jobs waiting for their printer (oldest first)."""
        keys = ("id", "created_at", "template", "title", "printer", "media", "copies", "kind", "message")
        return [{k: job[k] for k in keys} for job in service.history.queued()]

    @app.post("/api/queue/{job_id}/cancel")
    def queue_cancel(job_id: int):
        if not service.queue.cancel(job_id):
            job = service.history.get(job_id)
            if not job:
                raise HTTPException(404, "job not found")
            raise HTTPException(409, f"job is not waiting (it is {job['state']})")
        return {"ok": True}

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
