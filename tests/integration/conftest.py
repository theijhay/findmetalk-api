"""Apply real revisions and install in-memory media provider before integration tests."""

import asyncio
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from api.core.media import MediaToken
from api.v1.services.calls.calls import cancel_all_reconnect_tasks
from api.v1.services.calls.requests import cancel_all_expiry_tasks
from api.v1.services.media_tokens.livekit import get_media_provider, set_media_provider


class FakeMediaProvider:
    def __init__(self) -> None:
        self.created_rooms: list[tuple[str, int]] = []
        self.ended_rooms: list[str] = []
        self.removed_participants: list[tuple[str, UUID]] = []
        self.muted_participants: list[tuple[str, UUID]] = []
        self.subscriptions: list[tuple[str, UUID, UUID, bool]] = []

    async def create_room(self, room: str, *, max_participants: int) -> None:
        self.created_rooms.append((room, max_participants))

    async def issue_token(self, room: str, user_id: UUID, *, ttl_seconds: int) -> MediaToken:
        return MediaToken(
            url="wss://media.example.livekit.cloud",
            token=f"fake-token-{room}-{user_id}",
            room=room,
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        )

    async def remove_participant(self, room: str, user_id: UUID) -> None:
        self.removed_participants.append((room, user_id))

    async def mute_participant(self, room: str, user_id: UUID) -> None:
        self.muted_participants.append((room, user_id))

    async def set_subscription(
        self, room: str, subscriber: UUID, publisher: UUID, *, subscribed: bool
    ) -> None:
        self.subscriptions.append((room, subscriber, publisher, subscribed))

    async def end_room(self, room: str) -> None:
        self.ended_rooms.append(room)

    async def start_recording(self, room: str, *, object_key: str) -> str:
        _ = room, object_key
        return f"egress_{uuid4().hex}"

    async def stop_recording(self, egress_id: str) -> None:
        _ = egress_id


@pytest.fixture(autouse=True)
async def _cleanup_background_tasks_and_media() -> AsyncIterator[FakeMediaProvider]:
    original = get_media_provider()
    fake = FakeMediaProvider()
    set_media_provider(fake)
    try:
        yield fake
    finally:
        await cancel_all_expiry_tasks()
        await cancel_all_reconnect_tasks()
        set_media_provider(original)


@pytest.fixture(scope="session")
async def migrated_database() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, (stdout + stderr).decode()
