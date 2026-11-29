"""FR-CALL-1 to FR-CALL-4, TR-2, TR-3: call request lifecycle, atomic callee locks and neutral errors."""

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

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.profiles.profile import Profile
from api.v1.services.auth.sessions import issue_session
from api.v1.services.calls import requests as call_requests_service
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


async def create_open_user(
    client: httpx.AsyncClient, *, name: str, open_presence: bool = True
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
                "languages": ["en"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": None,
                "ui_language": "en",
            },
        )
    ).status_code == 200
    if open_presence:
        assert (await client.put("/api/v1/presence", headers=headers, json={})).status_code == 200
    return user, headers


async def test_concurrent_requests_to_one_callee_admit_exactly_one_ring(
    live_server: tuple[str, str],
) -> None:
    """TR-3: atomic SET NX PX callee lock ensures only one caller rings under concurrency."""
    http_base, _ = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        callee, _ = await create_open_user(client, name="Callee")
        callers = [await create_open_user(client, name=f"Caller{i}") for i in range(5)]

        responses = await asyncio.gather(
            *(
                client.post(
                    "/api/v1/call-requests",
                    headers=hdrs,
                    json={"callee_id": str(callee.id), "source": "browse"},
                )
                for _, hdrs in callers
            )
        )
        statuses = [res.status_code for res in responses]
        assert statuses.count(201) == 1
        assert statuses.count(409) == 4
        for res in responses:
            if res.status_code == 409:
                assert res.json()["error"]["code"] == "call.unavailable"


async def test_skip_and_expiry_are_indistinguishable_to_caller_and_idempotent(
    live_server: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-CALL-4, TR-2: skipped and expired requests look identical to caller; actions are idempotent."""
    http_base, ws_base = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        caller, caller_headers = await create_open_user(client, name="Caller")
        callee, callee_headers = await create_open_user(client, name="Callee")

        caller_ticket = (await client.post("/api/v1/ws/tickets", headers=caller_headers)).json()["ticket"]
        callee_ticket = (await client.post("/api/v1/ws/tickets", headers=callee_headers)).json()["ticket"]

        async with (
            connect(f"{ws_base}/api/v1/ws") as ws_caller,
            connect(f"{ws_base}/api/v1/ws") as ws_callee,
        ):
            for ws, t in ((ws_caller, caller_ticket), (ws_callee, callee_ticket)):
                await ws.send(
                    json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": t}})
                )
                _ = await asyncio.wait_for(ws.recv(), timeout=2.0)

            # 1) Skip path.
            req1 = (
                await client.post(
                    "/api/v1/call-requests",
                    headers=caller_headers,
                    json={"callee_id": str(callee.id), "source": "browse"},
                )
            ).json()
            incoming1 = json.loads(await asyncio.wait_for(ws_callee.recv(), timeout=2.0))
            assert incoming1["event"] == "call.incoming"
            assert incoming1["data"]["request_id"] == req1["id"]
            assert incoming1["data"]["caller"]["user_id"] == str(caller.id)

            skip_res = await client.post(f"/api/v1/call-requests/{req1['id']}/skip", headers=callee_headers)
            assert skip_res.status_code == 204
            # Idempotent repeat skip.
            assert (
                await client.post(f"/api/v1/call-requests/{req1['id']}/skip", headers=callee_headers)
            ).status_code == 204
            # Conflicting accept after skip returns 409 call.request_closed.
            closed = await client.post(f"/api/v1/call-requests/{req1['id']}/accept", headers=callee_headers)
            assert closed.status_code == 409
            assert closed.json()["error"]["code"] == "call.request_closed"

            skip_event = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0))
            skip_caller_view = (
                await client.get(f"/api/v1/call-requests/{req1['id']}", headers=caller_headers)
            ).json()
            skip_callee_view = (
                await client.get(f"/api/v1/call-requests/{req1['id']}", headers=callee_headers)
            ).json()
            assert skip_caller_view["state"] == "unavailable"
            assert skip_callee_view["state"] == "skipped"

            # 2) Expiry path with short timeout (clear skip cooldown so same pair can test expiry).
            await redis_client.delete(f"cooldown:{caller.id}:{callee.id}")

            async def short_timeout() -> int:
                return 1

            monkeypatch.setattr(call_requests_service, "ring_timeout_seconds", short_timeout)
            req2 = (
                await client.post(
                    "/api/v1/call-requests",
                    headers=caller_headers,
                    json={"callee_id": str(callee.id), "source": "browse"},
                )
            ).json()
            _ = await asyncio.wait_for(ws_callee.recv(), timeout=2.0)  # call.incoming

            withdrawn = json.loads(await asyncio.wait_for(ws_callee.recv(), timeout=3.0))
            assert withdrawn == {
                "event": "call.request_withdrawn",
                "v": 1,
                "data": {"request_id": req2["id"]},
            }
            expire_event = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=3.0))

            # Caller WS event and GET state are identical between skip and expiry.
            assert skip_event["event"] == expire_event["event"] == "call.request_unavailable"
            assert set(skip_event["data"]) == set(expire_event["data"]) == {"request_id"}
            expire_caller_view = (
                await client.get(f"/api/v1/call-requests/{req2['id']}", headers=caller_headers)
            ).json()
            assert expire_caller_view["state"] == skip_caller_view["state"] == "unavailable"


async def test_accept_and_cancel_flows_and_caller_not_open_rejection(
    live_server: tuple[str, str],
) -> None:
    """FR-CALL-1 to FR-CALL-3: closed caller gets 403; accept and cancel emit expected events."""
    http_base, ws_base = live_server
    async with httpx.AsyncClient(base_url=http_base) as client:
        _, closed_headers = await create_open_user(client, name="Closed", open_presence=False)
        _, caller_headers = await create_open_user(client, name="Caller")
        callee, callee_headers = await create_open_user(client, name="Callee")

        not_open = await client.post(
            "/api/v1/call-requests",
            headers=closed_headers,
            json={"callee_id": str(callee.id), "source": "browse"},
        )
        assert not_open.status_code == 403
        assert not_open.json()["error"]["code"] == "call.caller_not_open"

        # Cancel flow.
        req_cancel = (
            await client.post(
                "/api/v1/call-requests",
                headers=caller_headers,
                json={"callee_id": str(callee.id), "source": "browse"},
            )
        ).json()
        assert (
            await client.post(f"/api/v1/call-requests/{req_cancel['id']}/cancel", headers=caller_headers)
        ).status_code == 204
        assert (await client.get(f"/api/v1/call-requests/{req_cancel['id']}", headers=caller_headers)).json()[
            "state"
        ] == "cancelled"

        # Accept flow.
        caller_ticket = (await client.post("/api/v1/ws/tickets", headers=caller_headers)).json()["ticket"]
        async with connect(f"{ws_base}/api/v1/ws") as ws_caller:
            await ws_caller.send(
                json.dumps({"event": "auth", "v": 1, "id": str(uuid4()), "data": {"ticket": caller_ticket}})
            )
            _ = await asyncio.wait_for(ws_caller.recv(), timeout=2.0)

            req_ok = (
                await client.post(
                    "/api/v1/call-requests",
                    headers=caller_headers,
                    json={"callee_id": str(callee.id), "source": "recents"},
                )
            ).json()
            accepted = await client.post(
                f"/api/v1/call-requests/{req_ok['id']}/accept", headers=callee_headers
            )
            assert accepted.status_code == 200
            assert accepted.json()["request"]["state"] == "accepted"
            assert accepted.json()["call"]["request_id"] == req_ok["id"]
            assert accepted.json()["media"]["room"] == f"call_{accepted.json()['call']['id']}"

            ws_accepted = json.loads(await asyncio.wait_for(ws_caller.recv(), timeout=2.0))
            assert ws_accepted == {
                "event": "call.request_accepted",
                "v": 1,
                "data": {"request_id": req_ok["id"]},
            }
