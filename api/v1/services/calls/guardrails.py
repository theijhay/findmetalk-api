"""Invisible anti-abuse call request guardrails (FR-CALL-5, SAFE-6)."""

import time
from uuid import UUID, uuid4

from api.core.redis_client import redis_client
from api.v1.schemas.admin.config import ConfigKey
from api.v1.services.admin.config import get_config
from api.v1.services.calls.feedback import trust_score

_WINDOW_MS = 3600 * 1000
_LOW_TRUST_THRESHOLD = 0.5

_BURST_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('zremrangebyscore', key, '-inf', now_ms - window_ms)
local count = redis.call('zcard', key)
if count >= limit then
    return 0
end
redis.call('zadd', key, now_ms, member)
redis.call('pexpire', key, window_ms)
return 1
"""


def cooldown_key(caller_id: UUID, callee_id: UUID) -> str:
    return f"cooldown:{caller_id}:{callee_id}"


def burst_key(caller_id: UUID) -> str:
    return f"ratelimit:call_requests:{caller_id}"


async def recall_cooldown_seconds() -> int:
    value = await get_config(ConfigKey.RECALL_COOLDOWN_SECONDS)
    return int(value) if isinstance(value, int) else 3600


async def request_burst_per_hour() -> int:
    value = await get_config(ConfigKey.REQUEST_BURST_PER_HOUR)
    return int(value) if isinstance(value, int) else 30


async def record_skip_cooldown(caller_id: UUID, callee_id: UUID) -> None:
    ttl = await recall_cooldown_seconds()
    if ttl > 0:
        await redis_client.set(cooldown_key(caller_id, callee_id), "1", ex=ttl)


async def has_pair_cooldown(caller_id: UUID, callee_id: UUID) -> bool:
    return bool(await redis_client.exists(cooldown_key(caller_id, callee_id)))


async def effective_burst_limit(caller_id: UUID) -> int:
    """Invisibly tighten hourly call-request burst limit for low-trust callers (SAFE-5, SAFE-6)."""
    base_limit = await request_burst_per_hour()
    score = await trust_score(caller_id)
    if score >= _LOW_TRUST_THRESHOLD:
        return base_limit
    factor = max(0.25, score)
    return max(1, int(base_limit * factor))


async def is_burst_exceeded(caller_id: UUID) -> bool:
    limit = await effective_burst_limit(caller_id)
    now_ms = int(time.time() * 1000)
    key = burst_key(caller_id)
    pipe = redis_client.pipeline()
    pipe.zremrangebyscore(key, "-inf", now_ms - _WINDOW_MS)
    pipe.zcard(key)
    _, count = await pipe.execute()
    return int(count) >= limit


async def check_and_record_call_request_guardrails(caller_id: UUID, callee_id: UUID) -> bool:
    """Return True if request is permitted by both cooldown and hourly burst guardrails."""
    if await has_pair_cooldown(caller_id, callee_id):
        return False
    limit = await effective_burst_limit(caller_id)
    now_ms = int(time.time() * 1000)
    allowed = await redis_client.eval(
        _BURST_LUA,
        1,
        burst_key(caller_id),
        str(now_ms),
        str(_WINDOW_MS),
        str(limit),
        uuid4().hex,
    )
    return bool(int(allowed))
