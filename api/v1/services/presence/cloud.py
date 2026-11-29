"""Cloud feed listing, filtering, pagination and realtime subscriptions (FR-CLOUD-3 to FR-CLOUD-7)."""

import base64
import binascii
import json
import time
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError

from api.core.errors import raise_validation_error
from api.v1.schemas.presence.cloud import (
    CloudCountEventData,
    CloudEntry,
    CloudEntryEventData,
    CloudEntryRemovedData,
    CloudFeedResponse,
    CloudFilters,
    CloudSubscribeData,
)
from api.v1.schemas.profiles.profile import IntentValue, ProfileCard
from api.v1.schemas.safety.blocks import BlockSource
from api.v1.services.presence.presence import register_presence_listener
from api.v1.services.presence.realtime import publish_cloud_event, publish_user_event
from api.v1.services.presence.store import (
    count_live_open_users,
    get_live_statuses,
    list_live_open_user_ids,
)
from api.v1.services.presence.ws import (
    WsConnection,
    register_client_handler,
    register_cloud_message_filter,
)
from api.v1.services.profiles.options import (
    INTENT_SET,
    INTEREST_ID_SET,
    ISO_COUNTRY_CODES,
    LANGUAGE_CODE_SET,
)
from api.v1.services.profiles.profile import get_profile_cards_by_ids
from api.v1.services.safety.blocks import (
    get_blocked_user_ids,
    is_blocked_either_way,
    register_block_created_listener,
)

CLOUD_COUNT_THROTTLE_SECONDS = 5.0


def encode_offset_cursor(offset: int) -> str:
    payload = json.dumps({"o": offset}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_offset_cursor(cursor: str) -> int:
    padding = "=" * (-len(cursor) % 4)
    try:
        parsed = json.loads(base64.urlsafe_b64decode(cursor + padding).decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError
        offset = parsed.get("o")
        if type(offset) is not int or offset < 0:
            raise ValueError
        return offset
    except (ValueError, binascii.Error, UnicodeDecodeError, TypeError):
        raise_validation_error([("cursor", "pagination.cursor_invalid")])


def validate_cloud_filters(
    *,
    language: str | None = None,
    country: str | None = None,
    interests: list[str] | None = None,
    intent: str | None = None,
) -> CloudFilters:
    errors: list[tuple[str, str]] = []
    if language is not None and language not in LANGUAGE_CODE_SET:
        errors.append(("language", "profile.unknown_language"))
    normalized_country: str | None = None
    if country is not None:
        normalized_country = country.strip().upper()
        if normalized_country not in ISO_COUNTRY_CODES:
            errors.append(("country", "profile.unknown_country"))
    clean_interests = [item.strip() for item in (interests or []) if item.strip()]
    if any(item not in INTEREST_ID_SET for item in clean_interests):
        errors.append(("interests", "profile.unknown_interest"))
    if intent is not None and intent not in INTENT_SET:
        errors.append(("intent", "profile.unknown_intent"))
    if errors:
        raise_validation_error(errors)
    return CloudFilters(
        language=language,
        country=normalized_country,
        interests=clean_interests,
        intent=cast(IntentValue | None, intent),
    )


def card_to_cloud_entry(card: ProfileCard) -> CloudEntry:
    return CloudEntry(
        user_id=card.user_id,
        display_name=card.display_name,
        avatar_id=card.avatar_id,
        languages=list(card.languages),
        interests=list(card.interests),
        intent=card.intent,
        country=card.country,
        status=card.status,
    )


def entry_matches_filters(entry: CloudEntry, filters: CloudFilters) -> bool:
    if filters.language is not None and filters.language not in entry.languages:
        return False
    if filters.country is not None and entry.country != filters.country:
        return False
    if filters.intent is not None and entry.intent != filters.intent:
        return False
    if filters.interests and not set(entry.interests).intersection(filters.interests):
        return False
    return True


async def list_cloud_entries(
    viewer_id: UUID,
    *,
    language: str | None = None,
    country: str | None = None,
    interests_csv: str | None = None,
    intent: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> CloudFeedResponse:
    raw_interests = interests_csv.split(",") if interests_csv else []
    filters = validate_cloud_filters(
        language=language, country=country, interests=raw_interests, intent=intent
    )
    offset = decode_offset_cursor(cursor) if cursor is not None else 0

    open_ids = await list_live_open_user_ids(language=filters.language)
    open_count = await count_live_open_users()
    blocked_ids = await get_blocked_user_ids(viewer_id)
    candidate_ids = [uid for uid in open_ids if uid != viewer_id and uid not in blocked_ids]

    statuses = await get_live_statuses(candidate_ids)
    cards = await get_profile_cards_by_ids(candidate_ids, statuses=statuses)

    matched: list[CloudEntry] = []
    for uid in candidate_ids:
        card = cards.get(uid)
        if card is None:
            continue
        entry = card_to_cloud_entry(card)
        if entry_matches_filters(entry, filters):
            matched.append(entry)

    page = matched[offset : offset + limit]
    next_cursor = encode_offset_cursor(offset + limit) if offset + limit < len(matched) else None
    return CloudFeedResponse(items=page, next_cursor=next_cursor, open_count=open_count)


async def _on_presence_event(event_name: str, user_id: UUID, payload: dict[str, Any]) -> None:
    languages = [str(lang) for lang in payload.get("languages", []) if isinstance(lang, str)]
    shards = ["all", *sorted(set(languages))]

    if event_name == "presence.closed":
        removed = CloudEntryRemovedData(user_id=user_id)
        count_data = CloudCountEventData(open_count=await count_live_open_users())
        for shard in shards:
            await publish_cloud_event(shard, "cloud.entry_removed", removed)
            await publish_cloud_event(shard, "cloud.count", count_data)
        return

    statuses = await get_live_statuses([user_id])
    cards = await get_profile_cards_by_ids([user_id], statuses=statuses)
    card = cards.get(user_id)
    if card is None:
        return
    entry_data = CloudEntryEventData(entry=card_to_cloud_entry(card))
    wire_event = "cloud.entry_added" if event_name == "presence.opened" else "cloud.entry_updated"
    count_data = CloudCountEventData(open_count=await count_live_open_users())
    for shard in shards:
        await publish_cloud_event(shard, wire_event, entry_data)
        if event_name == "presence.opened":
            await publish_cloud_event(shard, "cloud.count", count_data)


async def _handle_cloud_subscribe(conn: WsConnection, data: dict[str, Any], ref: str | None) -> None:
    try:
        parsed = CloudSubscribeData.model_validate(data)
        filters = validate_cloud_filters(
            language=parsed.filters.language,
            country=parsed.filters.country,
            interests=parsed.filters.interests,
            intent=parsed.filters.intent,
        )
    except Exception:
        await conn.send_error("validation_failed", ref=ref)
        return
    conn.cloud_state["filters"] = filters
    shard = filters.language if filters.language is not None else "all"
    await conn.set_cloud_shards({shard})


async def _handle_cloud_unsubscribe(conn: WsConnection, _data: dict[str, Any], _ref: str | None) -> None:
    conn.cloud_state.pop("filters", None)
    await conn.set_cloud_shards(set())


async def _filter_cloud_message(conn: WsConnection, _channel: str, parsed: dict[str, Any]) -> bool:
    event = parsed.get("event")
    data = parsed.get("data")
    if not isinstance(event, str) or not isinstance(data, dict):
        return False

    if event == "cloud.count":
        now = time.monotonic()
        last_sent = conn.cloud_state.get("last_count_sent_at")
        if isinstance(last_sent, float) and now - last_sent < CLOUD_COUNT_THROTTLE_SECONDS:
            return False
        conn.cloud_state["last_count_sent_at"] = now
        return True

    if event == "cloud.entry_removed":
        raw_uid = data.get("user_id")
        if not isinstance(raw_uid, str):
            return False
        try:
            target_id = UUID(raw_uid)
        except ValueError:
            return False
        return target_id != conn.user_id

    if event in ("cloud.entry_added", "cloud.entry_updated"):
        raw_entry = data.get("entry")
        if not isinstance(raw_entry, dict):
            return False
        try:
            entry = CloudEntry.model_validate(raw_entry)
        except ValidationError:
            return False
        if entry.user_id == conn.user_id:
            return False
        if await is_blocked_either_way(conn.user_id, entry.user_id):
            return False
        filters = conn.cloud_state.get("filters")
        if isinstance(filters, CloudFilters) and not entry_matches_filters(entry, filters):
            return False
        return True

    return True


async def _on_block_created(blocker_id: UUID, blocked_id: UUID, _source: BlockSource) -> None:
    await publish_user_event(blocker_id, "cloud.entry_removed", CloudEntryRemovedData(user_id=blocked_id))
    await publish_user_event(blocked_id, "cloud.entry_removed", CloudEntryRemovedData(user_id=blocker_id))


register_presence_listener(_on_presence_event)
register_client_handler("cloud.subscribe", _handle_cloud_subscribe)
register_client_handler("cloud.unsubscribe", _handle_cloud_unsubscribe)
register_cloud_message_filter(_filter_cloud_message)
register_block_created_listener(_on_block_created)
