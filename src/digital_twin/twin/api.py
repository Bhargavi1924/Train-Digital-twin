"""The twin service: subscribes to the broker, keeps the TwinState up to date and serves
the dashboard (HTTP + websocket).

    python -m uvicorn twin.app:app --host 0.0.0.0 --port 8000
"""
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import paho.mqtt.client as mqtt
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from common.anomaly import AnomalyModel
from common.config import STATUS_TOPIC, TOPIC_ROOT
from twin.state import TwinState

MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MODEL_DIR = os.environ.get("MODEL_DIR", "model")

model = AnomalyModel.load(MODEL_DIR)
state = TwinState(model)
print("ML model:", "loaded" if model else "NOT FOUND (run training first) - twin runs without ML",
      flush=True)

client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="twin")


def on_connect(c, userdata, flags, reason_code, properties):
    c.subscribe([(f"{TOPIC_ROOT}/#", 0), (STATUS_TOPIC, 0)])
    print("connected to broker, subscribed", flush=True)


def on_message(c, userdata, msg):
    try:
        d = json.loads(msg.payload)
        if msg.topic == STATUS_TOPIC:
            state.handle_status(d)
        else:
            state.handle(msg.topic, d["t"], d["v"])
    except Exception as e:                       # never let one bad message kill the thread
        print("bad message on", msg.topic, e, flush=True)


client.on_connect = on_connect
client.on_message = on_message


@asynccontextmanager
async def lifespan(app):
    client.connect_async(MQTT_HOST, MQTT_PORT)   # reconnects by itself if the broker is late
    client.loop_start()
    yield
    client.loop_stop()


app = FastAPI(lifespan=lifespan)
STATIC = Path(__file__).parent / "static"


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/state")
def api_state():
    return state.snapshot()


@app.get("/api/stats")
def api_stats():
    return state.stats()


@app.websocket("/ws")
async def ws(sock: WebSocket):
    await sock.accept()
    epoch = state.epoch
    cur = {"seg": 0, "win": 0, "evt": 0}
    first = True
    try:
        while True:
            if state.epoch != epoch:              # a new replay started: client reloads
                await sock.send_json({"type": "reset"})
                break
            delta, cur = state.delta(cur, init=first)
            await sock.send_json({"type": "init" if first else "tick",
                                  "state": state.snapshot(), **delta})
            first = False
            await asyncio.sleep(0.25)
    except (WebSocketDisconnect, RuntimeError):
        pass
