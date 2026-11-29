"""Low-level Redis presence hash and cloud-index helpers (FR-CLOUD-1, FR-CLOUD-2, TR-1)."""

import json
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from api.core.redis_client import redis_client
from api.v1.schemas.presence.presence import PresenceStateValue
from api.v1.schemas.profiles.profile import PresenceStatusSummary

CLOUD_OPEN_KEY = "cloud:open"


def presence_key(user_id: UUID) -> str:
    return f"presence:{user_id}"


def cloud_lang_key(language: str) -> str:
    return f"cloud:open:{language}"


@dataclass(frozen=True)
class PresenceRecord:
    state: PresenceStateValue
    status: PresenceStatusSummary | None
    opened_at: datetime
    device: str
    languages: tuple[str, ...]


def serialize_status(status: PresenceStatusSummary | None) -> str:
    if status is None or (status.preset is None and status.custom is None):
        return ""
    return status.model_dump_json()


def deserialize_status(raw: str | None) -> PresenceStatusSummary | None:
    if not raw:
        return None
    try:
        parsed = PresenceStatusSummary.model_validate_json(raw)
        if parsed.preset is None and parsed.custom is None:
            return None
        return parsed
    except ValueError:
        return None


async def read_presence_record(user_id: UUID) -> PresenceRecord | None:
    raw = await redis_client.hgetall(presence_key(user_id))
    if not raw:
        return None
    fields = {str(k): v.decode("utf-8") if isinstance(v, bytes) else str(v) for k, v in raw.items()}
    if "state" not in fields or "opened_at" not in fields:
        return None
    try:
        opened_at = datetime.fromisoformat(fields["opened_at"])
        languages_raw = json.loads(fields.get("languages", "[]"))
        languages = tuple(str(lang) for lang in languages_raw if isinstance(lang, str))
    except (ValueError, TypeError):
        return None
    state = cast(PresenceStateValue, fields["state"])
    return PresenceRecord(
        state=state,
        status=deserialize_status(fields.get("status")),
        opened_at=opened_at,
        device=fields.get("device", ""),
        languages=languages,
    )


async def get_live_status(user_id: UUID) -> PresenceStatusSummary | None:
    record = await read_presence_record(user_id)
    if record is None or record.state == "closed":
        return None
    return record.status


async def get_live_statuses(user_ids: list[UUID]) -> dict[UUID, PresenceStatusSummary]:
    if not user_ids:
        return {}
    pipe = redis_client.pipeline()
    for uid in user_ids:
        pipe.hget(presence_key(uid), "status")
    raw_statuses = await pipe.execute()
    result: dict[UUID, PresenceStatusSummary] = {}
    for uid, raw in zip(user_ids, raw_statuses, strict=True):
        parsed = deserialize_status(raw if isinstance(raw, str) else None)
        if parsed is not None:
            result[uid] = parsed
    return result


async def write_presence_record(
    user_id: UUID,
    *,
    state: Literal["open", "in_call", "in_circle"],
    status: PresenceStatusSummary | None,
    opened_at: datetime,
    device: str,
    languages: list[str],
    ttl_seconds: int,
) -> None:
    key = presence_key(user_id)
    expires_at = time.time() + ttl_seconds
    member = str(user_id)
    pipe = redis_client.pipeline()
    pipe.hset(
        key,
        mapping={
            "state": state,
            "status": serialize_status(status),
            "opened_at": opened_at.isoformat(),
            "device": device,
            "languages": json.dumps(languages),
        },
    )
    pipe.expire(key, ttl_seconds)
    if state == "open":
        pipe.zadd(CLOUD_OPEN_KEY, {member: expires_at})
        for lang in languages:
            pipe.zadd(cloud_lang_key(lang), {member: expires_at})
    else:
        pipe.zrem(CLOUD_OPEN_KEY, member)
        for lang in languages:
            pipe.zrem(cloud_lang_key(lang), member)
    await pipe.execute()


async def remove_presence_record(user_id: UUID, *, languages: tuple[str, ...] = ()) -> None:
    member = str(user_id)
    pipe = redis_client.pipeline()
    pipe.delete(presence_key(user_id))
    pipe.zrem(CLOUD_OPEN_KEY, member)
    for lang in languages:
        pipe.zrem(cloud_lang_key(lang), member)
    await pipe.execute()


async def refresh_presence_ttl(user_id: UUID, *, session_id: UUID, ttl_seconds: int) -> PresenceRecord | None:
    record = await read_presence_record(user_id)
    if record is None or record.device != str(session_id):
        return None
    expires_at = time.time() + ttl_seconds
    member = str(user_id)
    pipe = redis_client.pipeline()
    pipe.expire(presence_key(user_id), ttl_seconds)
    if record.state == "open":
        pipe.zadd(CLOUD_OPEN_KEY, {member: expires_at})
        for lang in record.languages:
            pipe.zadd(cloud_lang_key(lang), {member: expires_at})
    await pipe.execute()
    return record


async def set_presence_activity(
    user_id: UUID, *, state: Literal["open", "in_call", "in_circle"], ttl_seconds: int
) -> PresenceRecord | None:
    record = await read_presence_record(user_id)
    if record is None:
        return None
    await write_presence_record(
        user_id,
        state=state,
        status=record.status,
        opened_at=record.opened_at,
        device=record.device,
        languages=list(record.languages),
        ttl_seconds=ttl_seconds,
    )
    return await read_presence_record(user_id)


async def list_live_open_user_ids(*, language: str | None = None) -> list[UUID]:
    """Prune expired entries and return currently open user ids from Redis."""
    now = time.time()
    key = cloud_lang_key(language) if language else CLOUD_OPEN_KEY
    pipe = redis_client.pipeline()
    pipe.zremrangebyscore(key, "-inf", now)
    pipe.zrange(key, 0, -1)
    _, members = await pipe.execute()
    ids: list[UUID] = []
    for raw in members:
        if isinstance(raw, str):
            try:
                ids.append(UUID(raw))
            except ValueError:
                continue
    return ids


async def count_live_open_users() -> int:
    now = time.time()
    pipe = redis_client.pipeline()
    pipe.zremrangebyscore(CLOUD_OPEN_KEY, "-inf", now)
    pipe.zcard(CLOUD_OPEN_KEY)
    _, count = await pipe.execute()
    return int(count)
