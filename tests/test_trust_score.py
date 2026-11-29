"""Unit tests for internal trust score computation (Spec 7.6, SAFE-5)."""

from api.v1.services.calls.feedback import compute_trust_score


def test_clean_user_starts_at_full_trust() -> None:
    assert (
        compute_trust_score(
            total_ratings=0,
            down_ratings=0,
            completed_calls=0,
            short_calls=0,
            reports_received=0,
        )
        == 1.0
    )


def test_down_ratings_short_calls_and_reports_reduce_trust_within_bounds() -> None:
    healthy = compute_trust_score(
        total_ratings=5, down_ratings=0, completed_calls=5, short_calls=0, reports_received=0
    )
    down_rated = compute_trust_score(
        total_ratings=5, down_ratings=4, completed_calls=5, short_calls=0, reports_received=0
    )
    short_calls = compute_trust_score(
        total_ratings=5, down_ratings=4, completed_calls=5, short_calls=5, reports_received=0
    )
    reported = compute_trust_score(
        total_ratings=5, down_ratings=4, completed_calls=5, short_calls=5, reports_received=5
    )

    assert healthy == 1.0
    assert 0.0 <= reported < short_calls < down_rated < healthy <= 1.0
    assert reported == 0.0
