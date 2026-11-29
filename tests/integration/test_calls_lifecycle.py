"""FR-CALL-6 to FR-CALL-9, Spec 7.5: voice call start, reconnect window, end reasons and media tokens."""

import asyncio
import base64
import hashlib
import json
import secrets
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
import uvicorn
from pydantic import SecretStr
from sqlalchemy import delete
from websockets.asyncio.client import connect

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.utils.settings import settings
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.profiles.profile import Profile
from api.v1.schemas.calls.calls import CallEndReason
from api.v1.services.auth.sessions import issue_session
from api.v1.services.calls import calls as calls_service
from api.v1.services.calls.calls import end_call_with_reason
from main import app

pytestmark = pytest.mark.integration

_WEBHOOK_KEY = "test-livekit-key"
_WEBHOOK_SIGNING = secrets.token_urlsafe(32)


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


def _sign_webhook(raw_body: bytes) -> str:
    digest = base64.b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
    now = datetime.now(UTC)
    return jwt.encode(
        {"iss": _WEBHOOK_KEY, "iat": now, "exp": now + timedelta(minutes=5), "sha256": digest},
        _WEBHOOK_SIGNING,
        algorithm="HS256",
    )


@pytest.fixture(autouse=True)
async def clean_calls(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(Call))
            await connection.execute(delete(CallRequest))
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
        for pattern in (
            "presence:*",
            "cloud:open*",
            "ws:ticket:*",
            "lock:callee:*",
            "lock:caller:*",
            "cooldown:*",
            "ratelimit:call_requests:*",
        ):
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


async def create_open_user(client: httpx.AsyncClient, *, name: str) -> tuple[User, dict[str, str]]:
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
                "languages": ["en"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": None,
                "ui_language": "en",
            },
        )
    ).status_code == 200
    assert (await client.put("/api/v1/presence", headers=headers, json={})).status_code == 200
    return user, headers


async def test_accept_creates_call_issues_tokens_and_end_records_reason_privately(
    live_server: tuple[str, str],
) -> None:
    """FR-CALL-6 to FR-CALL-8: accept starts call with tokens, end is idempotent and hides end_reason."""
    http_base, ws_base = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        _, caller_headers = await create_open_user(client, name="Ada")
        callee, callee_headers = await create_open_user(client, name="Tolu")
        _, outsider_headers = await create_open_user(client, name="Outsider")

        caller_ticket = (await client.post("/api/v1/ws/tickets", headers=caller_headers)).json()["ticket"]
        async with connect(f"{ws_base}/api/v1/ws") as ws_caller:
            await ws_caller.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": caller_ticket}})
            )
            _ = await asyncio.wait_for(ws_caller.recv(), timeout=2.0)

            req = (
                await client.post(
                    "/api/v1/call-requests",
                    headers=caller_headers,
                    json={"callee_id": str(callee.id), "source": "browse"},
                )
            ).json()
            accepted = await client.post(f"/api/v1/call-requests/{req['id']}/accept", headers=callee_headers)
            assert accepted.status_code == 200
            body = accepted.json()
            call_id = body["call"]["id"]
            assert body["call"]["recorded"] is True
            assert len(body["call"]["participants"]) == 2
            assert body["media"]["room"] == f"call_{call_id}"

            # Both users moved to in_call.
            assert (await client.get("/api/v1/presence", headers=caller_headers)).json()["state"] == "in_call"
            assert (await client.get("/api/v1/presence", headers=callee_headers)).json()["state"] == "in_call"

            # Caller receives call.request_accepted and call.started with media token.
            seen = [
                json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0)),
                json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0)),
            ]
            started = next(e for e in seen if e["event"] == "call.started")
            assert started["data"]["call"]["id"] == call_id
            assert started["data"]["media"]["room"] == f"call_{call_id}"

            # Reconnect media token allowed for participants, 404 for outsider.
            assert (
                await client.post(f"/api/v1/calls/{call_id}/media-token", headers=caller_headers)
            ).status_code == 200
            assert (
                await client.post(f"/api/v1/calls/{call_id}/media-token", headers=outsider_headers)
            ).status_code == 404

            # GET /calls/{id} allowed for participants, 404 for outsider.
            assert (await client.get(f"/api/v1/calls/{call_id}", headers=caller_headers)).status_code == 200
            assert (await client.get(f"/api/v1/calls/{call_id}", headers=outsider_headers)).status_code == 404

            # Caller ends call -> hangup_caller stored, end_reason never leaked, idempotent.
            ended = await client.post(f"/api/v1/calls/{call_id}/end", headers=caller_headers)
            assert ended.status_code == 200
            assert ended.json()["ended_at"] is not None
            assert "end_reason" not in ended.json()

            ended_again = await client.post(f"/api/v1/calls/{call_id}/end", headers=callee_headers)
            assert ended_again.status_code == 200
            assert ended_again.json()["ended_at"] == ended.json()["ended_at"]

            # Ended call refuses media token refresh with 409 call.ended.
            stale_media = await client.post(f"/api/v1/calls/{call_id}/media-token", headers=caller_headers)
            assert stale_media.status_code == 409
            assert stale_media.json()["error"]["code"] == "call.ended"

            ws_ended = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0))
            assert ws_ended == {"event": "call.ended", "v": 1, "data": {"call_id": call_id}}

            async with AsyncSessionLocal() as db:
                row = await db.get(Call, UUID(call_id))
                assert row is not None and row.end_reason == "hangup_caller"


@pytest.mark.parametrize(
    "reason",
    ["hangup_callee", "blocked", "reported", "network", "timeout", "admin"],
)
async def test_every_end_reason_is_persisted_without_leaking(
    live_server: tuple[str, str], reason: CallEndReason
) -> None:
    """FR-CALL-8: every documented end reason is persisted accurately and omitted from client responses."""
    http_base, _ = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        _, caller_headers = await create_open_user(client, name="Ada")
        callee, callee_headers = await create_open_user(client, name="Tolu")
        req = (
            await client.post(
                "/api/v1/call-requests",
                headers=caller_headers,
                json={"callee_id": str(callee.id), "source": "browse"},
            )
        ).json()
        call_id = (
            await client.post(f"/api/v1/call-requests/{req['id']}/accept", headers=callee_headers)
        ).json()["call"]["id"]

        if reason == "hangup_callee":
            res = await client.post(f"/api/v1/calls/{call_id}/end", headers=callee_headers)
            assert res.status_code == 200
            assert "end_reason" not in res.json()
        else:
            result = await end_call_with_reason(UUID(call_id), reason=reason)
            assert result is not None and result.ended_at is not None

        async with AsyncSessionLocal() as db:
            row = await db.get(Call, UUID(call_id))
            assert row is not None and row.end_reason == reason


async def test_participant_drop_reconnect_and_window_expiry_ends_call(
    live_server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 7.5: dropped participant triggers reconnecting; returning cancels; unreturned drop ends call."""
    http_base, ws_base = live_server
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", SecretStr(_WEBHOOK_KEY))
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", SecretStr(_WEBHOOK_SIGNING))

    async def short_window() -> int:
        return 1

    monkeypatch.setattr(calls_service, "reconnect_window_seconds", short_window)

    async with httpx.AsyncClient(base_url=http_base) as client:
        _, caller_headers = await create_open_user(client, name="Ada")
        callee, callee_headers = await create_open_user(client, name="Tolu")

        caller_ticket = (await client.post("/api/v1/ws/tickets", headers=caller_headers)).json()["ticket"]
        async with connect(f"{ws_base}/api/v1/ws") as ws_caller:
            await ws_caller.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": caller_ticket}})
            )
            _ = await asyncio.wait_for(ws_caller.recv(), timeout=2.0)

            req = (
                await client.post(
                    "/api/v1/call-requests",
                    headers=caller_headers,
                    json={"callee_id": str(callee.id), "source": "browse"},
                )
            ).json()
            call_id = (
                await client.post(f"/api/v1/call-requests/{req['id']}/accept", headers=callee_headers)
            ).json()["call"]["id"]
            # Drain call.request_accepted + call.started.
            _ = await asyncio.wait_for(ws_caller.recv(), timeout=2.0)
            _ = await asyncio.wait_for(ws_caller.recv(), timeout=2.0)

            # Drop then rejoin within window -> reconnected, call stays active.
            left_body = json.dumps(
                {
                    "event": "participant_left",
                    "room": {"name": f"call_{call_id}"},
                    "participant": {"identity": str(callee.id)},
                }
            ).encode("utf-8")
            assert (
                await client.post(
                    "/api/v1/webhooks/livekit",
                    content=left_body,
                    headers={"Authorization": f"Bearer {_sign_webhook(left_body)}"},
                )
            ).status_code == 204
            reconnecting = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0))
            assert reconnecting == {
                "event": "call.participant_reconnecting",
                "v": 1,
                "data": {"call_id": call_id, "user_id": str(callee.id)},
            }

            joined_body = json.dumps(
                {
                    "event": "participant_joined",
                    "room": {"name": f"call_{call_id}"},
                    "participant": {"identity": str(callee.id)},
                }
            ).encode("utf-8")
            assert (
                await client.post(
                    "/api/v1/webhooks/livekit",
                    content=joined_body,
                    headers={"Authorization": f"Bearer {_sign_webhook(joined_body)}"},
                )
            ).status_code == 204
            reconnected = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0))
            assert reconnected == {
                "event": "call.participant_reconnected",
                "v": 1,
                "data": {"call_id": call_id, "user_id": str(callee.id)},
            }

            # Drop again and do not return -> ends gracefully with network reason.
            assert (
                await client.post(
                    "/api/v1/webhooks/livekit",
                    content=left_body,
                    headers={"Authorization": f"Bearer {_sign_webhook(left_body)}"},
                )
            ).status_code == 204
            _ = await asyncio.wait_for(ws_caller.recv(), timeout=2.0)  # reconnecting
            ended_ev = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=3.0))
            assert ended_ev == {"event": "call.ended", "v": 1, "data": {"call_id": call_id}}

            async with AsyncSessionLocal() as db:
                row = await db.get(Call, UUID(call_id))
                assert row is not None and row.end_reason == "network"
