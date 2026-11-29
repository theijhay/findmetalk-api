"""Authenticated WebSocket tickets, connection lifecycle and event dispatch (Spec 10.1, TR-4)."""

import asyncio
import json
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from api.contract.events import EVENT_SCHEMA_VERSION
from api.core.auth_crypto import keyed_hash
from api.core.redis_client import redis_client
from api.utils.settings import settings
from api.v1.schemas.presence.ws import (
    WsAuthData,
    WsErrorData,
    WsSessionReadyData,
    WsTicketResponse,
)
from api.v1.services.auth.sessions import check_session_status
from api.v1.services.presence.realtime import (
    CONTROL_FRAME_KEY,
    cloud_channel,
    format_server_event,
    user_channel,
)

WS_CLOSE_UNAUTHENTICATED = 4001
WS_CLOSE_REVOKED_OR_SUSPENDED = 4003
WS_CLOSE_RATE_LIMITED = 4008
WS_CLOSE_REPLACED = 4009


@dataclass
class WsConnection:
    websocket: WebSocket
    user_id: UUID
    session_id: UUID
    cloud_channels: set[str] = field(default_factory=set)
    cloud_state: dict[str, Any] = field(default_factory=dict)
    _subscribe_queue: asyncio.Queue[tuple[str, set[str]]] = field(default_factory=asyncio.Queue)

    async def send_event(self, event: str, data: Any) -> None:
        await self.websocket.send_text(format_server_event(event, data))

    async def send_error(self, code: str, *, ref: str | None = None) -> None:
        await self.send_event("error", WsErrorData(code=code, ref=ref))

    async def set_cloud_shards(self, shards: set[str]) -> None:
        channels = {cloud_channel(shard) for shard in shards}
        await self._subscribe_queue.put(("set", channels))


ClientEventHandler = Callable[[WsConnection, dict[str, Any], str | None], Awaitable[None]]
CloudMessageFilter = Callable[[WsConnection, str, dict[str, Any]], Awaitable[bool]]
_client_handlers: dict[str, ClientEventHandler] = {}
_cloud_message_filter: CloudMessageFilter | None = None


def register_client_handler(event_name: str, handler: ClientEventHandler) -> None:
    _client_handlers[event_name] = handler


def register_cloud_message_filter(predicate: CloudMessageFilter) -> None:
    global _cloud_message_filter
    _cloud_message_filter = predicate


def _ticket_key(ticket: str) -> str:
    return f"ws:ticket:{keyed_hash('ws_ticket', ticket.encode('utf-8')).hex()}"


async def issue_ws_ticket(user_id: UUID, session_id: UUID) -> WsTicketResponse:
    ticket = secrets.token_urlsafe(32)
    payload = json.dumps({"user_id": str(user_id), "session_id": str(session_id)}, separators=(",", ":"))
    await redis_client.set(_ticket_key(ticket), payload, ex=settings.WS_TICKET_TTL_SECONDS)
    return WsTicketResponse(ticket=ticket, expires_in_seconds=settings.WS_TICKET_TTL_SECONDS)


async def consume_ws_ticket(ticket: str) -> tuple[UUID, UUID] | None:
    raw = await redis_client.getdel(_ticket_key(ticket))
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
        return UUID(parsed["user_id"]), UUID(parsed["session_id"])
    except (ValueError, KeyError, TypeError):
        return None


async def _authenticate(websocket: WebSocket) -> tuple[UUID, UUID] | int:
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=settings.WS_AUTH_TIMEOUT_SECONDS)
    except (TimeoutError, WebSocketDisconnect):
        return WS_CLOSE_UNAUTHENTICATED

    try:
        message = json.loads(raw)
    except ValueError:
        return WS_CLOSE_UNAUTHENTICATED

    if (
        not isinstance(message, dict)
        or message.get("event") != "auth"
        or message.get("v") != EVENT_SCHEMA_VERSION
        or not isinstance(message.get("data"), dict)
    ):
        return WS_CLOSE_UNAUTHENTICATED

    try:
        auth_data = WsAuthData.model_validate(message["data"])
    except ValidationError:
        return WS_CLOSE_UNAUTHENTICATED

    identity = await consume_ws_ticket(auth_data.ticket)
    if identity is None:
        return WS_CLOSE_UNAUTHENTICATED

    user_id, session_id = identity
    status = await check_session_status(user_id, session_id)
    if status == "revoked_or_suspended":
        return WS_CLOSE_REVOKED_OR_SUSPENDED
    if status != "active":
        return WS_CLOSE_UNAUTHENTICATED
    return user_id, session_id


def _session_matches(session_id: UUID, target: str | None, excluded: str | None) -> bool:
    sid = str(session_id)
    if target is not None and target != sid:
        return False
    if excluded is not None and excluded == sid:
        return False
    return True


async def handle_websocket(websocket: WebSocket) -> None:
    await websocket.accept()
    auth_result = await _authenticate(websocket)
    if isinstance(auth_result, int):
        await websocket.close(code=auth_result)
        return

    user_id, session_id = auth_result
    conn = WsConnection(websocket=websocket, user_id=user_id, session_id=session_id)
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(user_channel(user_id))

    try:
        await conn.send_event(
            "session.ready",
            WsSessionReadyData(
                user_id=user_id,
                heartbeat_interval_seconds=settings.WS_HEARTBEAT_INTERVAL_SECONDS,
            ),
        )
        stop = asyncio.Event()

        async def pump_pubsub() -> None:
            while not stop.is_set():
                while not conn._subscribe_queue.empty():
                    _, desired = conn._subscribe_queue.get_nowait()
                    to_add = desired - conn.cloud_channels
                    to_remove = conn.cloud_channels - desired
                    if to_add:
                        await pubsub.subscribe(*sorted(to_add))
                    if to_remove:
                        await pubsub.unsubscribe(*sorted(to_remove))
                    conn.cloud_channels = desired

                item = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.2)
                if item is None or item.get("type") != "message":
                    continue
                raw_data = item.get("data")
                if not isinstance(raw_data, str):
                    continue
                try:
                    parsed = json.loads(raw_data)
                except ValueError:
                    continue
                if isinstance(parsed, dict) and CONTROL_FRAME_KEY in parsed:
                    if not _session_matches(
                        session_id,
                        parsed.get("target_session_id"),
                        parsed.get("except_session_id"),
                    ):
                        continue
                    action = parsed[CONTROL_FRAME_KEY]
                    if action == "deliver" and isinstance(parsed.get("payload"), str):
                        await websocket.send_text(parsed["payload"])
                    elif action == "close":
                        final_payload = parsed.get("final_payload")
                        if isinstance(final_payload, str):
                            await websocket.send_text(final_payload)
                        close_code = int(parsed.get("close_code", WS_CLOSE_REVOKED_OR_SUSPENDED))
                        await websocket.close(code=close_code)
                        stop.set()
                        return
                else:
                    channel = item.get("channel")
                    if (
                        isinstance(channel, str)
                        and channel.startswith("cloud:")
                        and _cloud_message_filter is not None
                        and isinstance(parsed, dict)
                    ):
                        if not await _cloud_message_filter(conn, channel, parsed):
                            continue
                    await websocket.send_text(raw_data)

        async def pump_client() -> None:
            timestamps: deque[float] = deque()
            while not stop.is_set():
                raw = await websocket.receive_text()
                now = time.monotonic()
                while timestamps and now - timestamps[0] >= 1.0:
                    timestamps.popleft()
                msg_id: str | None = None
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    await conn.send_error("validation_failed")
                    continue
                if isinstance(parsed, dict) and isinstance(parsed.get("id"), str):
                    msg_id = parsed["id"]

                if len(timestamps) >= settings.WS_CLIENT_EVENTS_PER_SECOND:
                    await conn.send_error("too_many_requests", ref=msg_id)
                    await websocket.close(code=WS_CLOSE_RATE_LIMITED)
                    stop.set()
                    return
                timestamps.append(now)

                if (
                    not isinstance(parsed, dict)
                    or not isinstance(parsed.get("event"), str)
                    or parsed.get("v") != EVENT_SCHEMA_VERSION
                    or not isinstance(parsed.get("data"), dict)
                ):
                    await conn.send_error("validation_failed", ref=msg_id)
                    continue

                handler = _client_handlers.get(parsed["event"])
                if handler is None:
                    await conn.send_error("ws.unknown_event", ref=msg_id)
                    continue
                await handler(conn, parsed["data"], msg_id)

        pubsub_task = asyncio.create_task(pump_pubsub())
        client_task = asyncio.create_task(pump_client())
        done, pending = await asyncio.wait({pubsub_task, client_task}, return_when=asyncio.FIRST_COMPLETED)
        stop.set()
        for task in pending:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, WebSocketDisconnect):
                pass
        for task in done:
            try:
                task.result()
            except WebSocketDisconnect:
                pass
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.unsubscribe()
        # redis-py PubSub.aclose has no return type annotation in 8.1.0.
        await pubsub.aclose()  # type: ignore[no-untyped-call]
