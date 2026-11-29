"""Opaque cursor pagination helpers shared across list endpoints (API conventions)."""

import base64
import binascii
import json
from datetime import datetime
from uuid import UUID

from api.core.errors import raise_validation_error


def encode_cursor(timestamp: datetime, item_id: UUID) -> str:
    payload = json.dumps({"t": timestamp.isoformat(), "id": str(item_id)}, separators=(",", ":")).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    padding = "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(cursor + padding)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError
        timestamp_str = parsed.get("t")
        item_id_str = parsed.get("id")
        if not isinstance(timestamp_str, str) or not isinstance(item_id_str, str):
            raise ValueError
        return datetime.fromisoformat(timestamp_str), UUID(item_id_str)
    except (ValueError, binascii.Error, UnicodeDecodeError, TypeError):
        raise_validation_error([("cursor", "pagination.cursor_invalid")])
