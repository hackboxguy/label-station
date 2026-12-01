"""Run the web app: plain HTTP, or HTTPS plus an HTTP->HTTPS redirect."""
from __future__ import annotations

import threading

import uvicorn

from .api import create_app
from .config import Config


def redirect_app(https_port: int):
    """Tiny ASGI app that sends every request to the same URL on https://."""

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"localhost").decode("latin-1").rsplit(":", 1)[0] or "localhost"
        if host.startswith("[") and not host.endswith("]"):  # IPv6 literal without port
            host += "]"
        port = "" if https_port == 443 else f":{https_port}"
        query = scope.get("query_string") or b""
        url = f"https://{host}{port}{scope.get('path', '/')}" + (f"?{query.decode('latin-1')}" if query else "")
        await send({
            "type": "http.response.start", "status": 308,
            "headers": [(b"location", url.encode("latin-1")), (b"content-length", b"0")],
        })
        await send({"type": "http.response.body", "body": b""})

    return app


def serve(config: Config, host: str | None = None, port: int | None = None) -> None:
    host = host or config.host
    port = port or config.port
    app = create_app(config)
    if not config.tls:
        uvicorn.run(app, host=host, port=port)
        return
    https_port = config.tls.https_port
    if port and port != https_port:
        # the redirect runs in a background thread; the main server owns the signal handlers
        redirect = uvicorn.Server(uvicorn.Config(redirect_app(https_port), host=host, port=port, lifespan="off", log_level="warning"))
        threading.Thread(target=redirect.run, name="http-redirect", daemon=True).start()
    uvicorn.run(app, host=host, port=https_port, ssl_certfile=config.tls.cert, ssl_keyfile=config.tls.key)
