"""Device ids in logs and reports: the last four characters only."""

from __future__ import annotations


def short_device(device_id: str | None) -> str:
    text = device_id or ""
    return f"…{text[-4:]}" if len(text) > 4 else text


def redact(text: str, device_id: str | None) -> str:
    """`text` with the full device id replaced by its short form."""
    if not device_id or device_id == "unknown":
        return text
    return text.replace(device_id, short_device(device_id))
