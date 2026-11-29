"""FR-CLOUD-1, FR-CLOUD-2, FR-AUTH-5, TR-1: Open to talk presence, heartbeats and takeover."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
import uvicorn
from sqlalchemy import delete
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.profiles.profile import Profile
from api.v1.services.auth.sessions import issue_session
from api.v1.services.presence import presence as presence_service
from api.v1.services.presence.store import (
    CLOUD_OPEN_KEY,
    list_live_open_user_ids,
    presence_key,
)
from main import app

pytestmark = pytest.mark.integration


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()


@pytest.fixture(autouse=True)
async def clean_presence(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
        for pattern in ("presence:*", "cloud:open*", "ws:ticket:*"):
            keys = [key async for key in redis_client.scan_iter(match=pattern)]
            if keys:
                await redis_client.delete(*keys)

    await clean()
    try:
        yield
    finally:
        await clean()


@pytest.fixture
async def live_server(migrated_database: None) -> AsyncIterator[tuple[str, str]]:
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = _Server(config)
    task = asyncio.create_task(server.serve())
    await asyncio.wait_for(server.ready.wait(), timeout=5.0)
    try:
        yield f"http://127.0.0.1:{port}", f"ws://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def create_user_device(
    client: httpx.AsyncClient,
    *,
    with_consent: bool = True,
    with_profile: bool = True,
    existing_user: User | None = None,
) -> tuple[User, dict[str, str]]:
    if existing_user is None:
        email = f"{uuid4().hex}@example.com"
        async with AsyncSessionLocal.begin() as db:
            user = User(email_encrypted=encrypt_email(email), email_hash=keyed_hash("email", email.encode()))
            db.add(user)
            await db.flush()
            pair = await issue_session(db, user)
    else:
        user = existing_user
        async with AsyncSessionLocal.begin() as db:
            pair = await issue_session(db, user)
    headers = {"Authorization": f"Bearer {pair.access_token}"}
    if with_consent and existing_user is None:
        res = await client.post(
            "/api/v1/me/consent",
            headers=headers,
            json={"age_confirmed": True, "rules_version": "1", "recording_notice_version": "1"},
        )
        assert res.status_code == 200
    if with_profile and existing_user is None:
        res = await client.put(
            "/api/v1/profile/me",
            headers=headers,
            json={
                "display_name": "Ada",
                "avatar_id": "avatar_02",
                "languages": ["en", "yo"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": "NG",
                "ui_language": "en",
            },
        )
        assert res.status_code == 200
    return user, headers


async def test_presence_requires_consent_and_profile_and_switches_off_cleanly(
    live_server: tuple[str, str],
) -> None:
    """FR-CLOUD-1, FR-AUTH-2: opening requires consent + profile; switching off removes immediately."""
    http_base, _ = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        _, no_consent = await create_user_device(client, with_consent=False, with_profile=False)
        res_no_consent = await client.put("/api/v1/presence", headers=no_consent, json={})
        assert res_no_consent.status_code == 403
        assert res_no_consent.json()["error"]["code"] == "consent.required"

        _, no_profile = await create_user_device(client, with_consent=True, with_profile=False)
        res_no_profile = await client.put("/api/v1/presence", headers=no_profile, json={})
        assert res_no_profile.status_code == 404
        assert res_no_profile.json()["error"]["code"] == "profile.not_created"

        user, headers = await create_user_device(client)
        _, viewer_headers = await create_user_device(client)

        initial = await client.get("/api/v1/presence", headers=headers)
        assert initial.status_code == 200
        assert initial.json()["state"] == "closed"

        opened = await client.put(
            "/api/v1/presence",
            headers=headers,
            json={"status": {"preset": "cant_sleep", "custom": None}, "take_over": False},
        )
        assert opened.status_code == 200
        assert opened.json()["state"] == "open"
        assert opened.json()["status"] == {"preset": "cant_sleep", "custom": None}
        assert user.id in await list_live_open_user_ids()
        assert user.id in await list_live_open_user_ids(language="yo")

        # ProfileCard reflects live status while open.
        card = (await client.get(f"/api/v1/profiles/{user.id}", headers=viewer_headers)).json()
        assert card["status"] == {"preset": "cant_sleep", "custom": None}

        # Status update enforces text checks and length cap.
        bad_status = await client.patch(
            "/api/v1/presence/status",
            headers=headers,
            json={"preset": None, "custom": "what the fuck"},
        )
        assert bad_status.status_code == 422
        assert bad_status.json()["error"]["fields"] == [{"field": "custom", "code": "text.profanity"}]

        too_long = await client.patch(
            "/api/v1/presence/status",
            headers=headers,
            json={"preset": None, "custom": "x" * 61},
        )
        assert too_long.status_code == 422

        updated = await client.patch(
            "/api/v1/presence/status",
            headers=headers,
            json={"preset": None, "custom": "Up late revising, say hi"},
        )
        assert updated.status_code == 200
        assert updated.json()["status"] == {"preset": None, "custom": "Up late revising, say hi"}

        # Switching off removes from Redis immediately.
        closed = await client.delete("/api/v1/presence", headers=headers)
        assert closed.status_code == 204
        assert (await client.get("/api/v1/presence", headers=headers)).json()["state"] == "closed"
        assert user.id not in await list_live_open_user_ids()
        assert await redis_client.exists(presence_key(user.id)) == 0
        assert await redis_client.zscore(CLOUD_OPEN_KEY, str(user.id)) is None


async def test_lapsed_heartbeat_expires_presence_and_ws_heartbeat_refreshes_ttl(
    live_server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-CLOUD-2: WebSocket heartbeat refreshes TTL; lapsing removes the user from the cloud."""
    http_base, ws_base = live_server

    async def short_ttl() -> int:
        return 2

    monkeypatch.setattr(presence_service, "_heartbeat_ttl_seconds", short_ttl)

    async with httpx.AsyncClient(base_url=http_base) as client:
        user, headers = await create_user_device(client)
        ticket = (await client.post("/api/v1/ws/tickets", headers=headers)).json()["ticket"]
        opened = await client.put("/api/v1/presence", headers=headers, json={})
        assert opened.status_code == 200

        async with connect(f"{ws_base}/api/v1/ws") as ws:
            await ws.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": ticket}})
            )
            _ = await asyncio.wait_for(ws.recv(), timeout=2.0)

            await asyncio.sleep(1.0)
            await ws.send(json.dumps({"event": "presence.heartbeat", "v": 1, "id": str(uuid4()), "data": {}}))
            await asyncio.sleep(1.2)
            # Still alive thanks to heartbeat refresh.
            assert (await client.get("/api/v1/presence", headers=headers)).json()["state"] == "open"
            assert user.id in await list_live_open_user_ids()

        # Without further heartbeats, presence lapses within ~2 seconds.
        await asyncio.sleep(2.2)
        assert (await client.get("/api/v1/presence", headers=headers)).json()["state"] == "closed"
        assert user.id not in await list_live_open_user_ids()


async def test_second_device_takeover_notifies_and_closes_first_device_4009(
    live_server: tuple[str, str],
) -> None:
    """FR-AUTH-5: second device gets 409 until take_over=true, then first device closes with 4009."""
    http_base, ws_base = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        user, dev1_headers = await create_user_device(client)
        _, dev2_headers = await create_user_device(client, existing_user=user)
        ticket1 = (await client.post("/api/v1/ws/tickets", headers=dev1_headers)).json()["ticket"]

        assert (await client.put("/api/v1/presence", headers=dev1_headers, json={})).status_code == 200

        async with connect(f"{ws_base}/api/v1/ws") as ws1:
            await ws1.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": ticket1}})
            )
            _ = await asyncio.wait_for(ws1.recv(), timeout=2.0)

            conflict = await client.put("/api/v1/presence", headers=dev2_headers, json={"take_over": False})
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "presence.open_elsewhere"

            takeover = await client.put("/api/v1/presence", headers=dev2_headers, json={"take_over": True})
            assert takeover.status_code == 200

            notice = json.loads(await asyncio.wait_for(ws1.recv(), timeout=2.0))
            assert notice == {"event": "presence.taken_over", "v": 1, "data": {}}
            with pytest.raises(ConnectionClosed) as exc:
                await asyncio.wait_for(ws1.recv(), timeout=2.0)
            assert exc.value.rcvd is not None and exc.value.rcvd.code == 4009

            # Device 1 can no longer mutate status after takeover.
            stale_patch = await client.patch(
                "/api/v1/presence/status",
                headers=dev1_headers,
                json={"preset": "just_chat", "custom": None},
            )
            assert stale_patch.status_code == 409
            assert stale_patch.json()["error"]["code"] == "presence.not_open"
