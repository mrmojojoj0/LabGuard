from contextlib import asynccontextmanager
import asyncio
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from labguard_server.api import router
from labguard_server.core.config import Settings
from labguard_server.core.db import make_session_factory
from labguard_server.core.events import AdminEventHub
from labguard_server.api.websocket import (
    router as websocket_router,
    status_monitor,
    transient_gui_decision_monitor,
)
from labguard_server.features.software.jobs import software_job_monitor
from labguard_server.features.screenshots.service import screenshot_retention_monitor
from labguard_server.features.exams.management import exam_monitor, exam_evidence_monitor
from labguard_server.features.cameras.monitoring import camera_evidence_retention_monitor, lab_camera_monitor
from labguard_server.features.files.uploads import file_upload_retention_monitor
from labguard_server.features.terminal.api import router as terminal_router
from labguard_server.features.screenshots.stream_api import router as screen_stream_router
from labguard_server.features.remote_desktop.api import (
    router as remote_desktop_router,
    stop_remote_desktop,
)
from labguard_server.features.session0_tab_probe.api import (
    router as session0_tab_probe_router,
)
from labguard_server.features.terminal.sessions import (
    shutdown_terminal_sessions,
    terminal_session_monitor,
)


def _configure_gui_interaction_file_logging() -> Path:
    configured_directory = os.getenv("LABGUARD_LOG_DIR")
    log_directory = (
        Path(configured_directory).expanduser()
        if configured_directory
        else Path(__file__).resolve().parents[2] / "logs"
    ).resolve()
    log_directory.mkdir(parents=True, exist_ok=True)
    log_path = log_directory / "gui-interactions.log"

    logger = logging.getLogger("labguard_server.gui_interactions")
    handler = next((item for item in logger.handlers
                    if getattr(item, "_labguard_gui_interaction_file", False)
                    and Path(item.baseFilename).resolve() == log_path), None)
    if handler is None:
        for item in tuple(logger.handlers):
            if getattr(item, "_labguard_gui_interaction_file", False):
                logger.removeHandler(item)
                item.close()
        handler = RotatingFileHandler(
            log_path,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        handler._labguard_gui_interaction_file = True
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.info("GUI interaction file logging enabled path=%s", log_path)
    return log_path


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        settings.validate()
        _configure_gui_interaction_file_logging()
        engine, factory = make_session_factory(settings.database_url)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        application.state.engine = engine
        application.state.session_factory = factory
        application.state.admin_events = AdminEventHub()
        application.state.admin_events.bind(asyncio.get_running_loop())
        application.state.active_devices = {}
        application.state.active_device_send_locks = {}
        application.state.screen_streams = {}
        application.state.remote_desktop_sessions = {}
        application.state.remote_desktop_session_lock = asyncio.Lock()
        application.state.session0_tab_probe_requests = {}
        application.state.session0_tab_probe_locks = {}
        application.state.terminal_sessions = {}
        application.state.terminal_session_lock = asyncio.Lock()
        application.state.transient_gui_decisions = {}
        application.state.software_refresh_requests = {}
        application.state.live_telemetry = {}
        application.state.live_peripherals = {}
        application.state.live_software_inventory = {}
        application.state.live_network_interface_requests = {}
        application.state.storage_requests = {}
        application.state.storage_scans = {}
        application.state.storage_downloads = {}
        application.state.device_shutdown_requests = {}
        application.state.device_restart_requests = {}
        application.state.camera_frames = {}
        monitor = asyncio.create_task(status_monitor(application))
        transient_gui_monitor = asyncio.create_task(
            transient_gui_decision_monitor(application))
        software_monitor = asyncio.create_task(software_job_monitor(application))
        screenshot_monitor = asyncio.create_task(screenshot_retention_monitor(application))
        exam_schedule_monitor = asyncio.create_task(exam_monitor(application))
        exam_evidence_task = asyncio.create_task(exam_evidence_monitor(application))
        camera_monitor_task = asyncio.create_task(lab_camera_monitor(application))
        camera_evidence_retention_task = asyncio.create_task(camera_evidence_retention_monitor(application))
        file_upload_monitor = asyncio.create_task(file_upload_retention_monitor(application))
        terminal_monitor = asyncio.create_task(terminal_session_monitor(application))
        try:
            yield
        finally:
            for device_id, session in list(
                application.state.remote_desktop_sessions.items(),
            ):
                await stop_remote_desktop(
                    application,
                    device_id,
                    session.id,
                    "server_shutdown",
                )
            await shutdown_terminal_sessions(application)
            monitor.cancel()
            transient_gui_monitor.cancel()
            software_monitor.cancel()
            screenshot_monitor.cancel()
            exam_schedule_monitor.cancel()
            exam_evidence_task.cancel()
            camera_monitor_task.cancel()
            camera_evidence_retention_task.cancel()
            file_upload_monitor.cancel()
            terminal_monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass
            try:
                await transient_gui_monitor
            except asyncio.CancelledError:
                pass
            try:
                await software_monitor
            except asyncio.CancelledError:
                pass
            try:
                await screenshot_monitor
            except asyncio.CancelledError:
                pass
            try:
                await exam_schedule_monitor
            except asyncio.CancelledError:
                pass
            try:
                await exam_evidence_task
            except asyncio.CancelledError:
                pass
            try:
                await camera_monitor_task
            except asyncio.CancelledError:
                pass
            try:
                await camera_evidence_retention_task
            except asyncio.CancelledError:
                pass
            try:
                await file_upload_monitor
            except asyncio.CancelledError:
                pass
            try:
                await terminal_monitor
            except asyncio.CancelledError:
                pass
            engine.dispose()

    application = FastAPI(title="LabGuard Server", version="0.1.0", lifespan=lifespan)
    application.state.settings = settings
    application.include_router(router)
    application.include_router(websocket_router)
    application.include_router(terminal_router, prefix="/api/v1")
    application.include_router(screen_stream_router)
    application.include_router(remote_desktop_router)
    application.include_router(session0_tab_probe_router)

    @application.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request.state.request_id = request.headers.get("x-request-id", str(uuid4()))[:100]
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        fields = [{"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"error": {"code": "validation_error", "message": "Request validation failed",
                                  "request_id": request.state.request_id, "details": fields}})

    from fastapi import HTTPException

    @application.exception_handler(HTTPException)
    async def http_error_handler(request: Request, exc: HTTPException):
        detail = exc.detail
        if isinstance(detail, dict) and "code" in detail:
            code, message, details = detail["code"], detail["message"], detail.get("details", {})
        else:
            code, message, details = "http_error", str(detail), {}
        headers = exc.headers or {}
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": code, "message": message,
                                   "request_id": request.state.request_id, "details": details}}, headers=headers)

    @application.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception):
        logging.getLogger("labguard_server").exception("Unhandled request error", exc_info=exc)
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error", "message": "Internal server error",
                                   "request_id": request.state.request_id, "details": {}}})

    @application.get("/api/v1/health/live")
    def live():
        return {"status": "ok"}

    @application.get("/api/v1/health/ready")
    def ready(request: Request):
        engine = getattr(request.app.state, "engine", None)
        if engine is None:
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status": "ready"}

    return application


app = create_app()
