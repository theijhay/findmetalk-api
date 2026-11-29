"""WebSocket ticket and core gateway event schemas (Spec 10.1, TR-4, TR-8)."""

from uuid import UUID

from pydantic import BaseModel, StrictStr


class WsTicketResponse(BaseModel):
    ticket: str
    expires_in_seconds: int


class WsAuthData(BaseModel):
    ticket: StrictStr


class WsSessionReadyData(BaseModel):
    user_id: UUID
    heartbeat_interval_seconds: int


class WsErrorData(BaseModel):
    code: str
    ref: str | None = None
