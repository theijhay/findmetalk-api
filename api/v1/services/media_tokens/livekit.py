"""LiveKit MediaProvider implementation and signed webhook verification (Spec 10.4, TR-5, FR-CALL-6)."""

import asyncio
import base64
import hashlib
import hmac
import json
import urllib.request
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
from fastapi import HTTPException

from api.core.media import MediaProvider, MediaToken
from api.utils.settings import settings

TwirpTransport = Callable[[str, dict[str, Any], str], Awaitable[dict[str, Any]]]
WebhookHandler = Callable[[dict[str, Any]], Awaitable[None]]
CallRoomResolver = Callable[[UUID, UUID], Awaitable[str]]

_webhook_handlers: list[WebhookHandler] = []
_call_room_resolver: CallRoomResolver | None = None


def register_livekit_webhook_handler(handler: WebhookHandler) -> None:
    if handler not in _webhook_handlers:
        _webhook_handlers.append(handler)


def register_call_room_resolver(resolver: CallRoomResolver) -> None:
    global _call_room_resolver
    _call_room_resolver = resolver


def _ws_to_http_url(url: str) -> str:
    clean = url.rstrip("/")
    if clean.startswith("wss://"):
        return "https://" + clean[len("wss://") :]
    if clean.startswith("ws://"):
        return "http://" + clean[len("ws://") :]
    return clean


def _require_livekit_credentials() -> tuple[str, str]:
    key = settings.LIVEKIT_API_KEY
    secret = settings.LIVEKIT_API_SECRET
    if key is None or secret is None:
        raise RuntimeError("media.livekit_credentials_missing")
    return key.get_secret_value(), secret.get_secret_value()


async def _default_twirp_transport(url: str, payload: dict[str, Any], auth_token: str) -> dict[str, Any]:
    if not url.startswith(("https://", "http://")):
        raise ValueError("media.invalid_url")
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310 - scheme restricted to http/https above
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {auth_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    def _send() -> dict[str, Any]:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - scheme restricted above
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            return parsed if isinstance(parsed, dict) else {}

    return await asyncio.to_thread(_send)


class LiveKitMediaProvider:
    """LiveKit Cloud / self-hosted implementation of MediaProvider."""

    def __init__(self, *, transport: TwirpTransport | None = None) -> None:
        self._transport = transport or _default_twirp_transport

    def _sign_server_token(self, video_grants: dict[str, Any]) -> str:
        api_key, api_secret = _require_livekit_credentials()
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "iss": api_key,
                "iat": now,
                "nbf": now,
                "exp": now + timedelta(seconds=60),
                "video": video_grants,
            },
            api_secret,
            algorithm="HS256",
        )

    async def _twirp(
        self, service: str, method: str, payload: dict[str, Any], grants: dict[str, Any]
    ) -> dict[str, Any]:
        base = _ws_to_http_url(settings.LIVEKIT_URL)
        token = self._sign_server_token(grants)
        return await self._transport(f"{base}/twirp/{service}/{method}", payload, token)

    async def create_room(self, room: str, *, max_participants: int) -> None:
        await self._twirp(
            "livekit.RoomService",
            "CreateRoom",
            {"name": room, "max_participants": max_participants},
            {"roomCreate": True, "room": room},
        )

    async def issue_token(self, room: str, user_id: UUID, *, ttl_seconds: int) -> MediaToken:
        api_key, api_secret = _require_livekit_credentials()
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=ttl_seconds)
        # Audio-only grants: no video, no screen share, no data channel (P1, FR-CALL-6).
        token = jwt.encode(
            {
                "iss": api_key,
                "sub": str(user_id),
                "iat": now,
                "nbf": now,
                "exp": expires_at,
                "video": {
                    "roomJoin": True,
                    "room": room,
                    "canPublish": True,
                    "canSubscribe": True,
                    "canPublishData": False,
                    "canPublishSources": ["microphone"],
                },
            },
            api_secret,
            algorithm="HS256",
        )
        return MediaToken(url=settings.LIVEKIT_URL, token=token, room=room, expires_at=expires_at)

    async def remove_participant(self, room: str, user_id: UUID) -> None:
        await self._twirp(
            "livekit.RoomService",
            "RemoveParticipant",
            {"room": room, "identity": str(user_id)},
            {"roomAdmin": True, "room": room},
        )

    async def mute_participant(self, room: str, user_id: UUID) -> None:
        await self._twirp(
            "livekit.RoomService",
            "MutePublishedTrack",
            {"room": room, "identity": str(user_id), "muted": True},
            {"roomAdmin": True, "room": room},
        )

    async def set_subscription(
        self, room: str, subscriber: UUID, publisher: UUID, *, subscribed: bool
    ) -> None:
        await self._twirp(
            "livekit.RoomService",
            "UpdateSubscriptions",
            {
                "room": room,
                "identity": str(subscriber),
                "participant_tracks": [{"identity": str(publisher)}],
                "subscribe": subscribed,
            },
            {"roomAdmin": True, "room": room},
        )

    async def end_room(self, room: str) -> None:
        await self._twirp(
            "livekit.RoomService",
            "DeleteRoom",
            {"room": room},
            {"roomCreate": True, "roomAdmin": True, "room": room},
        )

    async def start_recording(self, room: str, *, object_key: str) -> str:
        response = await self._twirp(
            "livekit.Egress",
            "StartRoomCompositeEgress",
            {"room_name": room, "audio_only": True, "file": {"filepath": object_key}},
            {"roomRecord": True, "room": room},
        )
        egress_id = response.get("egress_id")
        return str(egress_id) if egress_id else uuid4().hex

    async def stop_recording(self, egress_id: str) -> None:
        await self._twirp(
            "livekit.Egress",
            "StopEgress",
            {"egress_id": egress_id},
            {"roomRecord": True},
        )


_provider: MediaProvider = LiveKitMediaProvider()


def get_media_provider() -> MediaProvider:
    return _provider


def set_media_provider(provider: MediaProvider) -> None:
    global _provider
    _provider = provider


def verify_livekit_webhook(raw_body: bytes, authorization: str | None) -> dict[str, Any]:
    if not authorization:
        raise HTTPException(401, detail="unauthorized")
    token = (
        authorization[7:].strip() if authorization.lower().startswith("bearer ") else authorization.strip()
    )
    if not token:
        raise HTTPException(401, detail="unauthorized")
    try:
        api_key, api_secret = _require_livekit_credentials()
    except RuntimeError:
        raise HTTPException(401, detail="unauthorized") from None
    try:
        claims = jwt.decode(
            token,
            api_secret,
            algorithms=["HS256"],
            issuer=api_key,
            options={"require": ["iss", "exp", "sha256"]},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(401, detail="unauthorized") from None

    expected_sha256 = base64.b64encode(hashlib.sha256(raw_body).digest()).decode("ascii")
    claimed_sha256 = claims.get("sha256")
    if not isinstance(claimed_sha256, str) or not hmac.compare_digest(claimed_sha256, expected_sha256):
        raise HTTPException(401, detail="unauthorized")

    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(401, detail="unauthorized") from None
    if not isinstance(parsed, dict):
        raise HTTPException(401, detail="unauthorized")
    return parsed


async def dispatch_livekit_webhook(payload: dict[str, Any]) -> None:
    for handler in list(_webhook_handlers):
        await handler(payload)


async def issue_call_media_token(call_id: UUID, user_id: UUID) -> MediaToken:
    if _call_room_resolver is None:
        raise HTTPException(404, detail="not_found")
    room = await _call_room_resolver(call_id, user_id)
    return await get_media_provider().issue_token(room, user_id, ttl_seconds=settings.MEDIA_TOKEN_TTL_SECONDS)
