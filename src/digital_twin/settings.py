"""Deployment settings, read from environment variables."""

import os
from dataclasses import dataclass, field


def env(name: str, default: str) -> str:
    return os.environ.get(name) or default


@dataclass(frozen=True)
class Settings:
    mqtt_host: str = field(default_factory=lambda: env("MQTT_HOST", "localhost"))
    mqtt_port: int = field(default_factory=lambda: int(env("MQTT_PORT", "1883")))
    data_file: str = field(default_factory=lambda: env("DATA_FILE", "data/vibration_raw.csv"))
    model_dir: str = field(default_factory=lambda: env("MODEL_DIR", "model"))
