"""Command line entry point of the twin service.

python -m digital_twin.twin --port 8000
"""

import argparse
import logging

import uvicorn

from ..logs import configure_logging
from ..ml.model import AnomalyModel
from ..settings import Settings, env
from ..track.geometry import TrackGeometry
from .api import create_app
from .service import TwinService
from .state import TwinState

log = logging.getLogger(__name__)


def main() -> None:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Run the digital twin and its dashboard.")
    parser.add_argument("--host", default=env("WEB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(env("WEB_PORT", "8000")))
    args = parser.parse_args()
    configure_logging()

    model = AnomalyModel.load(settings.model_dir)
    if model is None:
        log.warning("no trained model: the twin runs without anomaly detection")
    track = TrackGeometry.load()
    if track is None:
        log.warning("no track reference file: the bend of track segments is unknown")
    service = TwinService(TwinState(model, track), settings.mqtt_host, settings.mqtt_port)
    uvicorn.run(create_app(service), host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
