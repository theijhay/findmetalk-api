"""Quick-match candidate ranking and call request dispatch (Spec 7.3)."""

from collections.abc import Iterable
from uuid import UUID

from fastapi import HTTPException

from api.core.errors import raise_validation_error
from api.core.redis_client import redis_client
from api.v1.schemas.calls.requests import CallRequestResponse, QuickMatchFilters
from api.v1.schemas.profiles.profile import ProfileCard, ProfileMe
from api.v1.services.calls.feedback import trust_scores as fetch_trust_scores
from api.v1.services.calls.guardrails import has_pair_cooldown, is_burst_exceeded
from api.v1.services.calls.requests import callee_lock_key, caller_lock_key, create_call_request
from api.v1.services.presence.store import list_live_open_user_ids, read_presence_record
from api.v1.services.profiles.options import ISO_COUNTRY_CODES, LANGUAGE_CODE_SET
from api.v1.services.profiles.profile import get_profile_cards_by_ids, get_profile_me
from api.v1.services.safety.blocks import get_blocked_user_ids


async def get_trust_scores(user_ids: list[UUID]) -> dict[UUID, float]:
    """Read internal trust signals (SAFE-5) for quick-match ranking."""
    return await fetch_trust_scores(user_ids)


def rank_quick_match_candidates(
    caller: ProfileMe,
    candidates: Iterable[ProfileCard],
    *,
    filters: QuickMatchFilters,
    trust_scores: dict[UUID, float] | None = None,
) -> list[ProfileCard]:
    """Rank eligible open candidates: shared language, shared interests, country filter, trust signal."""
    caller_languages = set(caller.languages)
    caller_interests = set(caller.interests)
    scores = trust_scores or {}

    eligible: list[ProfileCard] = []
    for card in candidates:
        if card.user_id == caller.user_id:
            continue
        if filters.language is not None and filters.language not in card.languages:
            continue
        if filters.country is not None and card.country != filters.country:
            continue
        eligible.append(card)

    def sort_key(card: ProfileCard) -> tuple[int, int, int, float, str]:
        shared_languages = len(caller_languages.intersection(card.languages))
        shared_interests = len(caller_interests.intersection(card.interests))
        country_match = 1 if (filters.country is not None and card.country == filters.country) else 0
        trust = scores.get(card.user_id, 0.0)
        return (shared_languages, shared_interests, country_match, trust, str(card.user_id))

    return sorted(eligible, key=sort_key, reverse=True)


async def quick_match_call_request(caller_id: UUID, filters: QuickMatchFilters) -> CallRequestResponse:
    errors: list[tuple[str, str]] = []
    if filters.language is not None and filters.language not in LANGUAGE_CODE_SET:
        errors.append(("filters.language", "profile.unknown_language"))
    normalized_country: str | None = None
    if filters.country is not None:
        normalized_country = filters.country.strip().upper()
        if normalized_country not in ISO_COUNTRY_CODES:
            errors.append(("filters.country", "profile.unknown_country"))
    if errors:
        raise_validation_error(errors)
    clean_filters = QuickMatchFilters(language=filters.language, country=normalized_country)

    caller_presence = await read_presence_record(caller_id)
    if caller_presence is None or caller_presence.state == "closed":
        raise HTTPException(403, detail="call.caller_not_open")
    if caller_presence.state != "open" or await redis_client.exists(caller_lock_key(caller_id)):
        raise HTTPException(409, detail="call.already_active")
    if await is_burst_exceeded(caller_id):
        raise HTTPException(409, detail="call.no_one_available")

    caller_profile = await get_profile_me(caller_id)
    open_ids = await list_live_open_user_ids(language=clean_filters.language)
    blocked_ids = await get_blocked_user_ids(caller_id)

    candidate_ids: list[UUID] = []
    for uid in open_ids:
        if uid == caller_id or uid in blocked_ids:
            continue
        if await redis_client.exists(callee_lock_key(uid)):
            continue
        if await has_pair_cooldown(caller_id, uid):
            continue
        candidate_ids.append(uid)

    cards = await get_profile_cards_by_ids(candidate_ids)
    trust_scores = await get_trust_scores(list(cards))
    ranked = rank_quick_match_candidates(
        caller_profile,
        cards.values(),
        filters=clean_filters,
        trust_scores=trust_scores,
    )

    for candidate in ranked:
        try:
            return await create_call_request(caller_id, candidate.user_id, source="quick_match")
        except HTTPException as exc:
            if exc.status_code == 409 and exc.detail == "call.unavailable":
                continue
            raise

    raise HTTPException(409, detail="call.no_one_available")
