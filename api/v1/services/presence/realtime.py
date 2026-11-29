"""Cross-instance Redis pub/sub fan-out for realtime WebSocket events (Spec 10.1, TR-4)."""

import json
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from redis.exceptions import RedisError

from api.contract.events import EVENT_SCHEMA_VERSION
from api.core.redis_client import redis_client
from api.utils.logger import logger

CONTROL_FRAME_KEY = "__ws_control__"


def user_channel(user_id: UUID) -> str:
    return f"user:{user_id}"


def cloud_channel(shard: str) -> str:
    return f"cloud:{shard}"


def format_server_event(event: str, data: BaseModel | dict[str, Any]) -> str:
    payload = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
    return json.dumps({"event": event, "v": EVENT_SCHEMA_VERSION, "data": payload}, separators=(",", ":"))


async def publish_user_event(
    user_id: UUID,
    event: str,
    data: BaseModel | dict[str, Any],
    *,
    target_session_id: UUID | None = None,
    except_session_id: UUID | None = None,
) -> None:
    envelope = format_server_event(event, data)
    message: str
    if target_session_id is not None or except_session_id is not None:
        message = json.dumps(
            {
                CONTROL_FRAME_KEY: "deliver",
                "target_session_id": str(target_session_id) if target_session_id else None,
                "except_session_id": str(except_session_id) if except_session_id else None,
                "payload": envelope,
            },
            separators=(",", ":"),
        )
    else:
        message = envelope
    try:
        await redis_client.publish(user_channel(user_id), message)
    except RedisError:
        logger.warning("realtime publish failed", extra={"channel_type": "user", "event": event})


async def publish_cloud_event(shard: str, event: str, data: BaseModel | dict[str, Any]) -> None:
    envelope = format_server_event(event, data)
    try:
        await redis_client.publish(cloud_channel(shard), envelope)
    except RedisError:
        logger.warning("realtime publish failed", extra={"channel_type": "cloud", "event": event})


async def publish_user_control(
    user_id: UUID,
    *,
    close_code: int,
    target_session_id: UUID | None = None,
    except_session_id: UUID | None = None,
    final_event: tuple[str, BaseModel | dict[str, Any]] | None = None,
) -> None:
    control: dict[str, Any] = {
        CONTROL_FRAME_KEY: "close",
        "close_code": close_code,
        "target_session_id": str(target_session_id) if target_session_id else None,
        "except_session_id": str(except_session_id) if except_session_id else None,
    }
    if final_event is not None:
        control["final_payload"] = format_server_event(final_event[0], final_event[1])
    try:
        await redis_client.publish(user_channel(user_id), json.dumps(control, separators=(",", ":")))
    except RedisError:
        logger.warning("realtime control publish failed", extra={"close_code": close_code})
