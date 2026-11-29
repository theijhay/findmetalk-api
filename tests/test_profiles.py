"""Unit tests for curated profile options (FR-PROF-2, FR-PROF-3, FR-PROF-4)."""

from api.v1.services.profiles.options import ISO_COUNTRY_CODES, get_profile_options


def test_profile_options_contain_expected_curated_sets() -> None:
    """FR-PROF-2, FR-PROF-3: profile options expose curated avatars, interests, languages and intents."""
    options = get_profile_options()
    assert len(options.avatars) == 8
    assert all(a.url == f"/static/avatars/{a.id}.svg" for a in options.avatars)
    assert "music" in {i.id for i in options.interests}
    assert "football" in {i.id for i in options.interests}
    assert options.ui_languages == ["en", "pcm", "yo", "ha", "ig", "fr"]
    assert [lang.code for lang in options.languages] == ["en", "pcm", "yo", "ha", "ig", "fr"]
    assert options.intents == ["want_to_talk", "happy_to_listen"]
    assert "NG" in ISO_COUNTRY_CODES and "US" in ISO_COUNTRY_CODES and "XX" not in ISO_COUNTRY_CODES
