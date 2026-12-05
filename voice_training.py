"""Spoken "training" message for the AI phone hotline.

When the model backend is unavailable, callers hear that the assistant is
busy training a new model, plus a resume estimate when a live training
status file provides one. Pure helpers only (stdlib), safe to unit test
without importing the gateway.
"""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TRAINING_STATUS_PATH = "/root/myserver/training-status.json"
EASTERN = ZoneInfo("America/Detroit")
# An ETA further in the past than this is stale news; do not speak it.
ETA_STALE_AFTER = timedelta(hours=1)

BASE_MESSAGE = (
    "We're sorry. The AI assistant is busy training a new model right now "
    "and can't take your call."
)


def _parse_iso(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _spoken_eta(eta: datetime) -> str:
    local = eta.astimezone(EASTERN)
    weekday = local.strftime("%A")
    hour = local.strftime("%I").lstrip("0") or "12"
    if local.minute:
        clock = f"{hour}:{local.strftime('%M')} {local.strftime('%p')}"
    else:
        clock = f"{hour} {local.strftime('%p')}"
    return f"{weekday} at {clock} Eastern"


def training_resume_estimate(now: datetime | None = None) -> str | None:
    """Spoken resume estimate from the training status file, or None.

    The estimate is spoken only when the status file exists, is marked
    active, and carries a parseable ETA that is not more than about an
    hour in the past.
    """
    try:
        with open(TRAINING_STATUS_PATH, "r", encoding="utf-8") as handle:
            status = json.load(handle)
    except Exception:
        return None
    if not isinstance(status, dict) or not status.get("active"):
        return None
    eta = _parse_iso(status.get("eta"))
    if eta is None:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if eta < current - ETA_STALE_AFTER:
        return None
    return _spoken_eta(eta)


def voice_training_message(now: datetime | None = None) -> str:
    estimate = training_resume_estimate(now)
    if estimate:
        return (
            f"{BASE_MESSAGE} Service is expected to resume around {estimate}. "
            "Please try again then. Goodbye!"
        )
    return f"{BASE_MESSAGE} Please try again later. Goodbye!"
