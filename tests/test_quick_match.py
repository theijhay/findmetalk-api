"""Unit tests for Quick Match ranking order (Spec 7.3)."""

from datetime import UTC, datetime
from uuid import uuid4

from api.v1.schemas.calls.requests import QuickMatchFilters
from api.v1.schemas.profiles.profile import ProfileCard, ProfileMe
from api.v1.services.calls.quick_match import rank_quick_match_candidates


def _caller() -> ProfileMe:
    return ProfileMe(
        user_id=uuid4(),
        display_name="Ada",
        avatar_id="avatar_02",
        languages=["en", "yo"],
        interests=["music", "books", "study"],
        intent="want_to_talk",
        country="NG",
        ui_language="en",
        updated_at=datetime.now(UTC),
    )


def _card(
    name: str,
    *,
    languages: list[str],
    interests: list[str],
    country: str | None = None,
) -> ProfileCard:
    return ProfileCard(
        user_id=uuid4(),
        display_name=name,
        avatar_id="avatar_01",
        languages=languages,
        interests=interests,
        country=country,
    )


def test_quick_match_ranks_shared_language_then_interests_then_trust() -> None:
    """Spec 7.3: candidates are ordered by shared language, shared interests, then trust signal."""
    caller = _caller()
    best = _card("Best", languages=["en", "yo"], interests=["music", "books"])
    same_lang_fewer_int = _card("LangTwoIntOne", languages=["en", "yo"], interests=["music"])
    one_lang_many_int = _card("LangOneIntThree", languages=["en"], interests=["music", "books", "study"])
    low_trust = _card("LowTrust", languages=["en"], interests=["music"])
    high_trust = _card("HighTrust", languages=["en"], interests=["music"])

    ranked = rank_quick_match_candidates(
        caller,
        [low_trust, one_lang_many_int, same_lang_fewer_int, high_trust, best],
        filters=QuickMatchFilters(),
        trust_scores={low_trust.user_id: -1.0, high_trust.user_id: 2.0},
    )
    assert [c.display_name for c in ranked] == [
        "Best",
        "LangTwoIntOne",
        "LangOneIntThree",
        "HighTrust",
        "LowTrust",
    ]


def test_quick_match_country_filter_excludes_hidden_or_non_matching_countries() -> None:
    """Spec 7.3: country filter matches only users who opted into showing that country."""
    caller = _caller()
    ng_visible = _card("VisibleNG", languages=["en"], interests=["music"], country="NG")
    ng_hidden = _card("HiddenCountry", languages=["en"], interests=["music"], country=None)
    gb_visible = _card("VisibleGB", languages=["en"], interests=["music"], country="GB")

    ranked = rank_quick_match_candidates(
        caller,
        [ng_hidden, gb_visible, ng_visible],
        filters=QuickMatchFilters(country="NG"),
    )
    assert [c.display_name for c in ranked] == ["VisibleNG"]
