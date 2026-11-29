"""Unit tests for MediaProvider LiveKit grants, room controls and webhooks (TR-5, FR-CALL-6)."""

import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from pydantic import SecretStr

from api.utils.settings import settings
from api.v1.services.media_tokens import livekit as livekit_service
from api.v1.services.media_tokens.livekit import (
    LiveKitMediaProvider,
    register_livekit_webhook_handler,
)
from main import app

_TEST_KEY = "test-livekit-key"
_TEST_SIGNING_MATERIAL = secrets.token_urlsafe(32)


def _sign_webhook(raw_body: bytes, *, key: str = _TEST_KEY, signing_key: str = _TEST_SIGNING_MATERIAL) -> str:
    digest = base64.b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
    now = datetime.now(UTC)
    return jwt.encode(
        {"iss": key, "iat": now, "exp": now + timedelta(minutes=5), "sha256": digest},
        signing_key,
        algorithm="HS256",
    )


async def test_livekit_token_grants_are_strictly_audio_only_and_room_scoped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TR-5, FR-CALL-6: tokens grant audio-only microphone access for one room, never video or data."""
    monkeypatch.setattr(settings, "LIVEKIT_URL", "wss://media.example.livekit.cloud")
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", SecretStr(_TEST_KEY))
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", SecretStr(_TEST_SIGNING_MATERIAL))

    provider = LiveKitMediaProvider()
    user_id = uuid4()
    room = f"call_{uuid4()}"
    issued = await provider.issue_token(room, user_id, ttl_seconds=600)

    assert issued.url == "wss://media.example.livekit.cloud"
    assert issued.room == room
    claims = jwt.decode(issued.token, _TEST_SIGNING_MATERIAL, algorithms=["HS256"], issuer=_TEST_KEY)
    assert claims["sub"] == str(user_id)
    assert claims["exp"] - claims["iat"] == 600
    assert claims["video"] == {
        "roomJoin": True,
        "room": room,
        "canPublish": True,
        "canSubscribe": True,
        "canPublishData": False,
        "canPublishSources": ["microphone"],
    }


async def test_livekit_provider_twirp_room_and_recording_operations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spec 10.4: room create, mute, subscription, remove, end and recording call LiveKit Twirp endpoints."""
    monkeypatch.setattr(settings, "LIVEKIT_URL", "wss://media.example.livekit.cloud")
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", SecretStr(_TEST_KEY))
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", SecretStr(_TEST_SIGNING_MATERIAL))

    calls_seen: list[tuple[str, dict[str, Any]]] = []

    async def fake_transport(url: str, payload: dict[str, Any], auth_token: str) -> dict[str, Any]:
        jwt.decode(auth_token, _TEST_SIGNING_MATERIAL, algorithms=["HS256"], issuer=_TEST_KEY)
        calls_seen.append((url, payload))
        if url.endswith("StartRoomCompositeEgress"):
            return {"egress_id": "EG_123"}
        return {}

    provider = LiveKitMediaProvider(transport=fake_transport)
    uid1, uid2 = uuid4(), uuid4()
    await provider.create_room("call_1", max_participants=2)
    await provider.mute_participant("call_1", uid1)
    await provider.set_subscription("call_1", uid1, uid2, subscribed=False)
    await provider.remove_participant("call_1", uid1)
    egress = await provider.start_recording("call_1", object_key="rec/call_1.ogg")
    assert egress == "EG_123"
    await provider.stop_recording(egress)
    await provider.end_room("call_1")

    methods = [url.rsplit("/", 1)[1] for url, _ in calls_seen]
    assert methods == [
        "CreateRoom",
        "MutePublishedTrack",
        "UpdateSubscriptions",
        "RemoveParticipant",
        "StartRoomCompositeEgress",
        "StopEgress",
        "DeleteRoom",
    ]


async def test_livekit_webhook_refuses_unsigned_or_tampered_and_accepts_signed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TR-5: POST /webhooks/livekit refuses unsigned/tampered payloads with 401 and dispatches valid ones."""
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", SecretStr(_TEST_KEY))
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", SecretStr(_TEST_SIGNING_MATERIAL))

    received: list[dict[str, Any]] = []

    async def handler(payload: dict[str, Any]) -> None:
        received.append(payload)

    register_livekit_webhook_handler(handler)
    try:
        raw = json.dumps({"event": "participant_left", "room": {"name": "call_1"}}).encode("utf-8")
        valid_token = _sign_webhook(raw)
        tampered_token = _sign_webhook(b'{"event":"other"}')
        wrong_key_token = _sign_webhook(raw, signing_key=secrets.token_urlsafe(32))

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            unsigned = await client.post("/api/v1/webhooks/livekit", content=raw)
            assert unsigned.status_code == 401

            bad_sig = await client.post(
                "/api/v1/webhooks/livekit",
                content=raw,
                headers={"Authorization": f"Bearer {wrong_key_token}"},
            )
            assert bad_sig.status_code == 401

            bad_hash = await client.post(
                "/api/v1/webhooks/livekit",
                content=raw,
                headers={"Authorization": f"Bearer {tampered_token}"},
            )
            assert bad_hash.status_code == 401

            ok = await client.post(
                "/api/v1/webhooks/livekit",
                content=raw,
                headers={"Authorization": f"Bearer {valid_token}"},
            )
            assert (ok.status_code, ok.content) == (204, b"")
            assert received == [{"event": "participant_left", "room": {"name": "call_1"}}]
    finally:
        livekit_service._webhook_handlers.remove(handler)
