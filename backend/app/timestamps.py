"""UTC timestamps used as optimistic concurrency versions."""

from datetime import datetime, timedelta, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def next_timestamp(previous: str) -> str:
    current = now()
    if current > previous:
        return current
    # Preserve a unique, increasing version even if the system clock moves back
    # or two writes occur within the same clock tick.
    next_time = datetime.fromisoformat(previous.replace("Z", "+00:00")) + timedelta(microseconds=1)
    return next_time.isoformat(timespec="microseconds").replace("+00:00", "Z")
