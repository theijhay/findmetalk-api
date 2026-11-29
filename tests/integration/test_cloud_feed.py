"""FR-CLOUD-3 to FR-CLOUD-7: cloud feed browsing, filtering, block exclusion and live WebSocket updates."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from sqlalchemy import delete
from websockets.asyncio.client import connect

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.profiles.profile import Profile
from api.v1.models.profiles.settings import UserPrivacySettings
from api.v1.services.auth.sessions import issue_session
from api.v1.services.presence import cloud as cloud_service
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
async def clean_cloud(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(UserPrivacySettings))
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


async def create_person(
    client: httpx.AsyncClient,
    *,
    name: str,
    languages: list[str],
    interests: list[str],
    intent: str | None = "want_to_talk",
    country: str | None = "NG",
    show_country: bool = False,
) -> tuple[User, dict[str, str]]:
    email = f"{uuid4().hex}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(email_encrypted=encrypt_email(email), email_hash=keyed_hash("email", email.encode()))
        db.add(user)
        await db.flush()
        pair = await issue_session(db, user)
    headers = {"Authorization": f"Bearer {pair.access_token}"}
    reqs = (await client.get("/api/v1/consent/requirements")).json()
    assert (
        await client.post(
            "/api/v1/me/consent",
            headers=headers,
            json={
                "age_confirmed": True,
                "rules_version": reqs["rules_version"],
                "recording_notice_version": reqs["recording_notice_version"],
            },
        )
    ).status_code == 200
    assert (
        await client.put(
            "/api/v1/profile/me",
            headers=headers,
            json={
                "display_name": name,
                "avatar_id": "avatar_02",
                "languages": languages,
                "interests": interests,
                "intent": intent,
                "country": country,
                "ui_language": "en",
            },
        )
    ).status_code == 200
    if show_country:
        assert (
            await client.patch("/api/v1/me/settings", headers=headers, json={"show_country": True})
        ).status_code == 200
    return user, headers


async def test_cloud_feed_filters_pagination_privacy_and_block_exclusion(
    live_server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-CLOUD-4 to FR-CLOUD-7: browse while closed, filters, country privacy and blocks."""
    http_base, _ = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        viewer, viewer_headers = await create_person(
            client, name="Viewer", languages=["en"], interests=["music"]
        )
        tolu, tolu_headers = await create_person(
            client,
            name="Tolu",
            languages=["en", "yo"],
            interests=["music", "football"],
            intent="happy_to_listen",
            country="NG",
            show_country=True,
        )
        ada, ada_headers = await create_person(
            client,
            name="Ada",
            languages=["en", "fr"],
            interests=["books"],
            intent="want_to_talk",
            country="NG",
            show_country=False,
        )
        blocked_user, blocked_headers = await create_person(
            client,
            name="Blocked",
            languages=["en", "yo"],
            interests=["music"],
            intent="happy_to_listen",
            country="NG",
            show_country=True,
        )

        # Open Tolu, Ada and Blocked; Viewer stays closed (FR-CLOUD-7).
        for hdrs in (tolu_headers, ada_headers, blocked_headers):
            assert (await client.put("/api/v1/presence", headers=hdrs, json={})).status_code == 200

        async def fake_blocked(uid: UUID) -> set[UUID]:
            return {blocked_user.id} if uid == viewer.id else set()

        monkeypatch.setattr(cloud_service, "get_blocked_user_ids", fake_blocked)

        all_res = await client.get("/api/v1/cloud?limit=1", headers=viewer_headers)
        assert all_res.status_code == 200
        page1 = all_res.json()
        assert page1["open_count"] == 3
        assert len(page1["items"]) == 1
        assert page1["next_cursor"] is not None
        assert "photo_url" not in page1["items"][0]

        page2 = (
            await client.get(f"/api/v1/cloud?limit=1&cursor={page1['next_cursor']}", headers=viewer_headers)
        ).json()
        assert len(page2["items"]) == 1
        assert page2["next_cursor"] is None
        seen_ids = {item["user_id"] for item in page1["items"] + page2["items"]}
        assert seen_ids == {str(tolu.id), str(ada.id)}
        assert str(blocked_user.id) not in seen_ids

        # Country filter matches only opted-in users (Tolu, not Ada).
        by_country = (await client.get("/api/v1/cloud?country=NG", headers=viewer_headers)).json()
        assert [item["user_id"] for item in by_country["items"]] == [str(tolu.id)]

        # Language + interest + intent filters.
        by_filters = (
            await client.get(
                "/api/v1/cloud?language=yo&interests=football&intent=happy_to_listen",
                headers=viewer_headers,
            )
        ).json()
        assert [item["user_id"] for item in by_filters["items"]] == [str(tolu.id)]

        # Invalid filter returns 422.
        invalid = await client.get("/api/v1/cloud?language=zz&country=XX", headers=viewer_headers)
        assert invalid.status_code == 422


async def test_two_clients_see_join_update_and_leave_in_real_time(
    live_server: tuple[str, str],
) -> None:
    """FR-CLOUD-3: two clients subscribed over WebSocket receive live join, status update and leave."""
    http_base, ws_base = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        _, alice_headers = await create_person(
            client, name="Alice", languages=["en", "yo"], interests=["music"]
        )
        bob, bob_headers = await create_person(
            client, name="Bob", languages=["en", "yo"], interests=["music"]
        )
        alice_ticket = (await client.post("/api/v1/ws/tickets", headers=alice_headers)).json()["ticket"]

        async with connect(f"{ws_base}/api/v1/ws") as ws_alice:
            await ws_alice.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": alice_ticket}})
            )
            _ = await asyncio.wait_for(ws_alice.recv(), timeout=2.0)

            await ws_alice.send(
                json.dumps(
                    {
                        "event": "cloud.subscribe",
                        "v": 1,
                        "id": str(uuid4()),
                        "data": {"filters": {"language": "yo", "interests": ["music"]}},
                    }
                )
            )
            await asyncio.sleep(0.25)

            # Bob opens to talk -> Alice receives cloud.entry_added.
            assert (
                await client.put(
                    "/api/v1/presence",
                    headers=bob_headers,
                    json={"status": {"preset": "cant_sleep", "custom": None}},
                )
            ).status_code == 200

            events_seen: list[dict[str, Any]] = []
            for _ in range(4):
                try:
                    msg = json.loads(await asyncio.wait_for(ws_alice.recv(), timeout=0.6))
                    events_seen.append(msg)
                    if any(e.get("event") == "cloud.entry_added" for e in events_seen):
                        break
                except TimeoutError:
                    break
            added = next(e for e in events_seen if e.get("event") == "cloud.entry_added")
            assert added["data"]["entry"]["user_id"] == str(bob.id)
            assert added["data"]["entry"]["status"] == {"preset": "cant_sleep", "custom": None}

            # Bob changes status -> Alice receives cloud.entry_updated.
            assert (
                await client.patch(
                    "/api/v1/presence/status",
                    headers=bob_headers,
                    json={"preset": None, "custom": "Ready to chat"},
                )
            ).status_code == 200
            updated = json.loads(await asyncio.wait_for(ws_alice.recv(), timeout=2.0))
            while updated.get("event") == "cloud.count":
                updated = json.loads(await asyncio.wait_for(ws_alice.recv(), timeout=2.0))
            assert updated["event"] == "cloud.entry_updated"
            assert updated["data"]["entry"]["status"] == {"preset": None, "custom": "Ready to chat"}

            # Bob closes presence -> Alice receives cloud.entry_removed.
            assert (await client.delete("/api/v1/presence", headers=bob_headers)).status_code == 204
            removed = json.loads(await asyncio.wait_for(ws_alice.recv(), timeout=2.0))
            while removed.get("event") == "cloud.count":
                removed = json.loads(await asyncio.wait_for(ws_alice.recv(), timeout=2.0))
            assert removed == {"event": "cloud.entry_removed", "v": 1, "data": {"user_id": str(bob.id)}}
