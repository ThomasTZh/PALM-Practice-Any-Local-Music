"""Application factory: settings, stores, routes and the built UI.

The server is deliberately thin: all domain rules live in ``media``,
``projects``, ``peaks`` and ``jobs``; the API package only parses requests and
maps errors. Importing this module must never pull in torch, demucs or the
analysis virtual environment.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from basseparate import __version__, analysis_jobs, setup, stems
from basseparate.api import export_routes, import_routes, job_routes, project_routes
from basseparate.api.errors import install_error_handlers
from basseparate.api.import_routes import register_import_job
from basseparate.config import Settings, runtime_build_id, runtime_paths
from basseparate.jobs import JobManager
from basseparate.projects import ProjectStore
from basseparate.setup.service import SetupService

LOCAL_UI_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173")

UI_PLACEHOLDER = """<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>basseparate</title></head>
  <body>
    <main style="font-family: system-ui, sans-serif; margin: 3rem">
      <h1>basseparate</h1>
      <p>The API is running, but the web UI has not been built yet.</p>
      <p>Run <code>make build</code>, then reload this page.</p>
      <p>Health: <a href="/api/health">/api/health</a></p>
    </main>
  </body>
</html>
"""


class _UiStaticFiles(StaticFiles):
    """Serve the Vite build while preventing browsers from caching stale index.html."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        media_type = getattr(response, "media_type", None) or ""
        if (
            path in {"", ".", "index.html"}
            or path.endswith("/index.html")
            or media_type.startswith("text/html")
        ):
            response.headers["cache-control"] = "no-cache"
        return response


def mount_ui(app: FastAPI, web_dir: Path) -> None:
    """Serve the Vite build when it exists; otherwise explain how to build it."""
    web_dir = Path(web_dir)
    if (web_dir / "index.html").is_file():
        app.mount("/", _UiStaticFiles(directory=web_dir, html=True), name="ui")
        return

    @app.get("/", include_in_schema=False)
    def ui_placeholder() -> HTMLResponse:
        return HTMLResponse(UI_PLACEHOLDER, headers={"cache-control": "no-cache"})


def create_app(
    settings: Settings | None = None,
    *,
    setup_service: SetupService | None = None,
) -> FastAPI:
    settings = settings if settings is not None else Settings()
    paths = settings.data_paths.ensure()
    active_runtime = runtime_paths(data_root=settings.data_dir)
    if active_runtime.packaged:
        from basseparate.setup.environments import repair_relocated_venv

        for variant in ("cuda", "cpu", "demucs"):
            repair_relocated_venv(
                active_runtime.environments_root / variant,
                active_runtime.bundled_python,
            )
    store = ProjectStore(paths.projects)
    jobs = JobManager()
    register_import_job(jobs, settings=settings, paths=paths, store=store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
        try:
            yield
        finally:
            jobs.cancel_all(wait_timeout=5.0)

    app = FastAPI(
        title="basseparate",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.paths = paths
    app.state.projects = store
    app.state.jobs = jobs
    app.state.setup = setup_service

    install_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(LOCAL_UI_ORIGINS),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health", tags=["meta"])
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "app_root": str(active_runtime.app_root),
            "build_id": runtime_build_id(active_runtime),
            "data_root": str(paths.root),
            "ui": (Path(settings.web_dir) / "index.html").is_file(),
        }

    @app.get("/api/capabilities", tags=["meta"])
    def capabilities() -> dict[str, Any]:
        from basseparate.peaks import PEAK_BUCKET_SIZES

        return {
            "sample_rates": [44_100, 48_000],
            "default_sample_rate": settings.sample_rate,
            "peak_bucket_sizes": list(PEAK_BUCKET_SIZES),
            "max_upload_bytes": settings.max_upload_bytes,
            "channels": [1, 2],
            "pcm_format": "f32le interleaved",
        }

    app.include_router(import_routes.router, prefix="/api")
    app.include_router(project_routes.router, prefix="/api")
    app.include_router(job_routes.router, prefix="/api")
    app.include_router(export_routes.router, prefix="/api")
    # The literal /doctor alias requested by the task and an operator-friendly
    # URL for the UI.
    app.include_router(export_routes.alias_router)
    setup.install(app)
    stems.install(app)
    analysis_jobs.install(app)
    mount_ui(app, settings.web_dir)
    return app


__all__ = ["create_app", "mount_ui"]
