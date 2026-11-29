"""Spec 10.1, TR-4, TR-8: authenticated WebSocket tickets, close codes, rate limits and pub/sub fan-out."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
import uvicorn
from sqlalchemy import delete, update
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.utils.settings import settings
from api.v1.models.auth.auth import AuthSession, User
from api.v1.services.auth.sessions import issue_session
from api.v1.services.presence.realtime import publish_user_event
from main import app

pytestmark = pytest.mark.integration


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(autouse=True)
async def clean_ws_state(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
        keys = [key async for key in redis_client.scan_iter(match="ws:ticket:*")]
        if keys:
            await redis_client.delete(*keys)

    await clean()
    try:
        yield
    finally:
        await clean()


class _SignalingServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()


@pytest.fixture
async def live_server(migrated_database: None) -> AsyncIterator[tuple[str, str]]:
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = _SignalingServer(config)
    task = asyncio.create_task(server.serve())
    await asyncio.wait_for(server.ready.wait(), timeout=5.0)
    try:
        yield f"http://127.0.0.1:{port}", f"ws://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def create_user_headers() -> tuple[User, dict[str, str]]:
    email = f"{uuid4().hex}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(email_encrypted=encrypt_email(email), email_hash=keyed_hash("email", email.encode()))
        db.add(user)
        await db.flush()
        pair = await issue_session(db, user)
    return user, {"Authorization": f"Bearer {pair.access_token}"}


async def test_ws_ticket_is_single_use_hashed_and_delivers_cross_instance_events(
    live_server: tuple[str, str],
) -> None:
    """Spec 10.1, TR-4: single-use ticket authenticates WS and receives events published via Redis."""
    http_base, ws_base = live_server
    user, headers = await create_user_headers()

    async with httpx.AsyncClient(base_url=http_base) as client:
        unauth = await client.post("/api/v1/ws/tickets")
        assert unauth.status_code == 401

        ticket_res = await client.post("/api/v1/ws/tickets", headers=headers)
        assert ticket_res.status_code == 201
        ticket = ticket_res.json()["ticket"]
        assert ticket_res.json()["expires_in_seconds"] == settings.WS_TICKET_TTL_SECONDS

        # Raw ticket is never stored as a Redis key.
        assert await redis_client.get(f"ws:ticket:{ticket}") is None

    async with connect(f"{ws_base}/api/v1/ws") as ws:
        await ws.send(json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": ticket}}))
        ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
        assert ready == {
            "event": "session.ready",
            "v": 1,
            "data": {
                "user_id": str(user.id),
                "heartbeat_interval_seconds": settings.WS_HEARTBEAT_INTERVAL_SECONDS,
            },
        }

        # Reusing the same ticket from another connection fails with 4001.
        async with connect(f"{ws_base}/api/v1/ws") as ws_reuse:
            await ws_reuse.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": ticket}})
            )
            with pytest.raises(ConnectionClosed) as exc:
                await asyncio.wait_for(ws_reuse.recv(), timeout=2.0)
            assert exc.value.rcvd is not None and exc.value.rcvd.code == 4001

        # Cross-instance delivery via Redis pub/sub reaches the connected client.
        await publish_user_event(user.id, "error", {"code": "test.notice", "ref": None})
        delivered = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
        assert delivered == {
            "event": "error",
            "v": 1,
            "data": {"code": "test.notice", "ref": None},
        }

        # Logging out closes the live WebSocket with 4003.
        async with httpx.AsyncClient(base_url=http_base) as client:
            logout = await client.post("/api/v1/auth/logout", headers=headers)
            assert logout.status_code == 204
        with pytest.raises(ConnectionClosed) as closed_exc:
            await asyncio.wait_for(ws.recv(), timeout=2.0)
        assert closed_exc.value.rcvd is not None and closed_exc.value.rcvd.code == 4003


async def test_ws_auth_timeout_and_revoked_session_close_with_expected_codes(
    live_server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """TR-4: missing auth closes 4001; suspended or revoked session closes 4003."""
    http_base, ws_base = live_server
    monkeypatch.setattr(settings, "WS_AUTH_TIMEOUT_SECONDS", 0.3)

    async with connect(f"{ws_base}/api/v1/ws") as ws_timeout:
        with pytest.raises(ConnectionClosed) as exc:
            await asyncio.wait_for(ws_timeout.recv(), timeout=2.0)
        assert exc.value.rcvd is not None and exc.value.rcvd.code == 4001

    user, headers = await create_user_headers()
    async with httpx.AsyncClient(base_url=http_base) as client:
        ticket = (await client.post("/api/v1/ws/tickets", headers=headers)).json()["ticket"]

    async with AsyncSessionLocal.begin() as db:
        await db.execute(update(User).where(User.id == user.id).values(status="suspended"))

    async with connect(f"{ws_base}/api/v1/ws") as ws_suspended:
        await ws_suspended.send(
            json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": ticket}})
        )
        with pytest.raises(ConnectionClosed) as exc2:
            await asyncio.wait_for(ws_suspended.recv(), timeout=2.0)
        assert exc2.value.rcvd is not None and exc2.value.rcvd.code == 4003


async def test_ws_client_event_rate_limit_sends_error_and_closes_4008(
    live_server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """TR-4: exceeding client events per second returns error(too_many_requests) and closes 4008."""
    http_base, ws_base = live_server
    monkeypatch.setattr(settings, "WS_CLIENT_EVENTS_PER_SECOND", 3)
    _, headers = await create_user_headers()

    async with httpx.AsyncClient(base_url=http_base) as client:
        ticket = (await client.post("/api/v1/ws/tickets", headers=headers)).json()["ticket"]

    async with connect(f"{ws_base}/api/v1/ws") as ws:
        await ws.send(json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": ticket}}))
        _ = await asyncio.wait_for(ws.recv(), timeout=2.0)

        last_ref = ""
        for _ in range(4):
            last_ref = str(uuid4())
            await ws.send(json.dumps({"event": "noop", "v": 1, "id": last_ref, "data": {}}))

        messages: list[dict[str, object]] = []
        with pytest.raises(ConnectionClosed) as exc:
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                messages.append(json.loads(raw))
        assert exc.value.rcvd is not None and exc.value.rcvd.code == 4008
        assert any(
            msg.get("event") == "error" and msg.get("data") == {"code": "too_many_requests", "ref": last_ref}
            for msg in messages
        )
