"""HTTP and websocket API of the twin; serves the dashboard."""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import REPLAY_SPEED_MAX, REPLAY_SPEED_MIN
from .service import TwinService

DASHBOARD = Path(__file__).parent / "dashboard"
PUSH_EVERY_S = 0.25
ONLINE_STATES = ("waiting", "running", "stopped", "finished")  # the replay accepts commands


def dashboard_page() -> str:
    """index.html with the main script and the style addressed by their content, so a browser
    cannot combine the page with a copy it cached earlier. The modules the main script imports
    are revalidated because of the Cache-Control header below."""
    page = (DASHBOARD / "index.html").read_text(encoding="utf-8")
    for name in ("js/main.js", "style.css"):
        version = hashlib.sha256((DASHBOARD / name).read_bytes()).hexdigest()[:8]
        page = page.replace(f"/dashboard/{name}", f"/dashboard/{name}?v={version}")
    return page


class SpeedRequest(BaseModel):
    speed: float = Field(ge=REPLAY_SPEED_MIN, le=REPLAY_SPEED_MAX)


class ControlRequest(BaseModel):
    action: Literal["start", "stop", "restart"]


class PeriodRequest(BaseModel):
    start: str = Field(min_length=1, max_length=40)  # auto | begin | ISO time | epoch seconds
    end: str = Field(default="end", max_length=40)


def create_app(service: TwinService) -> FastAPI:
    state = service.state

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service.start()
        yield
        service.stop()

    app = FastAPI(title="Train digital twin", lifespan=lifespan)
    app.mount("/dashboard", StaticFiles(directory=DASHBOARD), name="dashboard")

    @app.middleware("http")
    async def revalidate(request, call_next):
        """Browsers must check for new files, or a page can run with an outdated script."""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"
        return response

    page = dashboard_page()

    @app.get("/")
    def index() -> HTMLResponse:
        return HTMLResponse(page)

    @app.get("/api/health")
    def health(response: Response) -> dict:
        ready = service.subscribed.is_set()
        if not ready:
            response.status_code = 503
        return {"ready": ready}

    @app.get("/api/state")
    def api_state() -> dict:
        return state.snapshot()

    @app.get("/api/stats")
    def api_stats() -> dict:
        return {**state.stats(), "queue_length": service.queue_length}

    @app.get("/api/structures")
    def structures() -> list[dict]:
        return [] if state.track is None else state.track.map_structures()

    @app.get("/api/evidence")
    def evidence(alert: int | None = None, section: int | None = None) -> dict:
        if (alert is None) == (section is None):
            raise HTTPException(422, "give either alert or section")
        found = (
            state.alert_evidence(alert) if alert is not None else state.section_evidence(section)
        )
        if found is None:
            raise HTTPException(404, "nothing recorded for it")
        return found

    def require_replay() -> None:
        if state.replay.get("state") not in ONLINE_STATES:
            raise HTTPException(409, "the replay service is not running")
        if not service.subscribed.is_set():
            raise HTTPException(503, "not connected to the broker")

    @app.post("/api/replay/speed", status_code=202)
    def set_speed(request: SpeedRequest) -> dict:
        require_replay()
        service.send_replay_command("set_speed", speed=request.speed)
        return {"requested": request.speed}

    @app.post("/api/replay/control", status_code=202)
    def control(request: ControlRequest) -> dict:
        require_replay()
        service.send_replay_command(request.action)
        return {"requested": request.action}

    @app.post("/api/replay/period", status_code=202)
    def set_period(request: PeriodRequest) -> dict:
        """The replay checks the period itself and reports a refusal in its status."""
        require_replay()
        service.send_replay_command("set_period", start=request.start, end=request.end or "end")
        return {"requested": {"start": request.start, "end": request.end}}

    @app.websocket("/ws")
    async def websocket(sock: WebSocket) -> None:
        await sock.accept()
        epoch = state.epoch
        cursor = None
        try:
            while True:
                if state.epoch != epoch:  # a new replay run: the client reloads
                    await sock.send_json({"type": "reset"})
                    break
                kind = "init" if cursor is None else "tick"
                changes, cursor = state.delta(cursor)
                snapshot = {**state.snapshot(), "queue_length": service.queue_length}
                await sock.send_json({"type": kind, "state": snapshot, **changes})
                await asyncio.sleep(PUSH_EVERY_S)
        except (WebSocketDisconnect, RuntimeError):
            pass

    return app
