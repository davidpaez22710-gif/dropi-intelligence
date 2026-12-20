from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import STATIC_DIR, router
from app.config import Settings, settings as default_settings
from app.db.database import Database

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _apply_security_headers(response) -> None:
    response.headers["Content-Security-Policy"] = CSP_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"


def create_app(db_path: Path | str | None = None, cfg: Settings | None = None) -> FastAPI:
    app_settings = cfg or default_settings
    resolved_db_path = Path(db_path) if db_path is not None else app_settings.db_path

    db = Database(resolved_db_path)
    db.initialize()

    app = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        description=(
            "MVP Opción A — Panel web y motor determinista local de inteligencia comercial "
            "para Dropi Ecuador (Solo Lectura)."
        ),
    )
    app.state.db = db
    app.state.settings = app_settings
    app.state.csrf_token = secrets.token_urlsafe(32)

    allowed_hosts = frozenset(
        {
            "127.0.0.1",
            "localhost",
            "127.0.0.1:8000",
            "localhost:8000",
            f"127.0.0.1:{app_settings.port}",
            f"localhost:{app_settings.port}",
            "testserver",
        }
    )
    allowed_origins = frozenset(
        {
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            f"http://127.0.0.1:{app_settings.port}",
            f"http://localhost:{app_settings.port}",
        }
    )

    @app.middleware("http")
    async def local_security_and_headers(request: Request, call_next):
        host_hdr = (request.headers.get("host") or "").strip().lower()
        if host_hdr and host_hdr not in allowed_hosts:
            resp = JSONResponse(
                status_code=403,
                content={"detail": "Host no autorizado en servidor local."},
            )
            _apply_security_headers(resp)
            return resp

        if request.method.upper() in WRITE_METHODS:
            origin_hdr = (request.headers.get("origin") or "").strip().lower()
            fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            referer_hdr = (request.headers.get("referer") or "").strip()

            if origin_hdr and origin_hdr not in allowed_origins:
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": "Origen externo no autorizado (Origin)."},
                )
                _apply_security_headers(resp)
                return resp

            if fetch_site and fetch_site not in ("same-origin", "none"):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": "Origen externo no autorizado (Sec-Fetch-Site)."},
                )
                _apply_security_headers(resp)
                return resp

            is_browser_write = bool(origin_hdr or fetch_site or referer_hdr)
            is_phase2b_write = "/external-evidence" in request.url.path
            if is_browser_write or is_phase2b_write:
                provided_csrf = (request.headers.get("x-dropi-csrf") or "").strip()
                expected_csrf = str(request.app.state.csrf_token)
                if not provided_csrf or not secrets.compare_digest(provided_csrf, expected_csrf):
                    resp = JSONResponse(
                        status_code=403,
                        content={"detail": "Token CSRF local (X-Dropi-CSRF) ausente o inválido."},
                    )
                    _apply_security_headers(resp)
                    return resp

        response = await call_next(request)
        _apply_security_headers(response)
        return response

    @app.exception_handler(sqlite3.Error)
    async def handle_sqlite_error(request: Request, exc: sqlite3.Error) -> JSONResponse:
        # Manejo controlado de errores de BD sin exponer rutas ni detalles internos sensibles
        return JSONResponse(
            status_code=503,
            content={
                "error": "database_unavailable",
                "detail": "Error controlado al consultar la base de datos local SQLite.",
            },
        )

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.include_router(router)
    return app


app = create_app()


if __name__ == "__main__":
    # Bind estricto a localhost (127.0.0.1)
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=default_settings.port,
        reload=False,
    )
