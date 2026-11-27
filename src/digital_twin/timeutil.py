"""Time conversion helpers. Dataset time is handled as UTC epoch seconds."""

from datetime import UTC, datetime


def parse_timestamp(text: str) -> float:
    """ISO 8601 timestamp with a time zone -> epoch seconds. Raises ValueError otherwise."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"timestamp without time zone: {text!r}")
    return moment.timestamp()


def format_utc(epoch_s: float, fmt: str = "%H:%M:%S") -> str:
    return datetime.fromtimestamp(epoch_s, UTC).strftime(fmt)
