"""HTTP and websocket API of the twin; serves the dashboard."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import REPLAY_SPEED_MAX, REPLAY_SPEED_MIN
from .service import TwinService

STATIC = Path(__file__).parent / "static"
PUSH_EVERY_S = 0.25
ONLINE_STATES = ("waiting", "running", "stopped", "finished")  # the replay accepts commands


class SpeedRequest(BaseModel):
    speed: float = Field(ge=REPLAY_SPEED_MIN, le=REPLAY_SPEED_MAX)


class ControlRequest(BaseModel):
    action: Literal["start", "stop", "restart"]


def create_app(service: TwinService) -> FastAPI:
    state = service.state

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service.start()
        yield
        service.stop()

    app = FastAPI(title="Train digital twin", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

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
