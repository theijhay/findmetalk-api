"""MediaProvider abstraction for audio-only WebRTC calls and circles (Spec 10.4, TR-5, FR-CALL-6)."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel


class MediaToken(BaseModel):
    url: str
    token: str
    room: str
    expires_at: datetime


class MediaProvider(Protocol):
    async def create_room(self, room: str, *, max_participants: int) -> None: ...

    async def issue_token(self, room: str, user_id: UUID, *, ttl_seconds: int) -> MediaToken: ...

    async def remove_participant(self, room: str, user_id: UUID) -> None: ...

    async def mute_participant(self, room: str, user_id: UUID) -> None: ...

    async def set_subscription(
        self, room: str, subscriber: UUID, publisher: UUID, *, subscribed: bool
    ) -> None: ...

    async def end_room(self, room: str) -> None: ...

    async def start_recording(self, room: str, *, object_key: str) -> str: ...

    async def stop_recording(self, egress_id: str) -> None: ...
