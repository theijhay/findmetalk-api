"""Private post-call feedback storage and internal trust scoring (Spec 7.6, SAFE-5)."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import case, extract, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from api.db.database import AsyncSessionLocal
from api.v1.models.calls.call import Call
from api.v1.models.calls.feedback import CallFeedback
from api.v1.schemas.calls.feedback import FeedbackRating
from api.v1.services.safety.reports import count_reports_received, count_reports_received_bulk

SHORT_CALL_THRESHOLD_SECONDS = 30.0
_DOWN_RATING_WEIGHT = 0.45
_SHORT_CALL_WEIGHT = 0.25
_REPORT_RATIO_WEIGHT = 0.50


def compute_trust_score(
    *,
    total_ratings: int,
    down_ratings: int,
    completed_calls: int,
    short_calls: int,
    reports_received: int,
) -> float:
    """Compute a bounded trust score in [0.0, 1.0]. Clean/new users start at 1.0."""
    down_rate = (down_ratings / total_ratings) if total_ratings > 0 else 0.0
    short_call_rate = (short_calls / completed_calls) if completed_calls > 0 else 0.0
    report_ratio = min(1.0, reports_received / max(completed_calls, 1)) if reports_received > 0 else 0.0
    penalty = (
        _DOWN_RATING_WEIGHT * down_rate
        + _SHORT_CALL_WEIGHT * short_call_rate
        + _REPORT_RATIO_WEIGHT * report_ratio
    )
    return max(0.0, min(1.0, round(1.0 - penalty, 4)))


async def submit_call_feedback(call_id: UUID, *, from_user_id: UUID, rating: FeedbackRating) -> None:
    now = datetime.now(UTC)
    async with AsyncSessionLocal.begin() as db:
        call = await db.get(Call, call_id)
        if call is None or from_user_id not in (call.caller_id, call.callee_id):
            raise HTTPException(404, detail="not_found")
        about_user_id = call.callee_id if from_user_id == call.caller_id else call.caller_id
        stmt = (
            pg_insert(CallFeedback)
            .values(
                id=uuid4(),
                call_id=call_id,
                from_user_id=from_user_id,
                about_user_id=about_user_id,
                rating=rating,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_feedback_call_from_user",
                set_={"rating": rating, "updated_at": now},
            )
        )
        await db.execute(stmt)


async def trust_score(user_id: UUID) -> float:
    """Internal trust score in [0.0, 1.0] from down-ratings, short calls (<30s) and report ratio."""
    async with AsyncSessionLocal() as db:
        fb_row = (
            await db.execute(
                select(
                    func.count(CallFeedback.id),
                    func.coalesce(func.sum(case((CallFeedback.rating == "down", 1), else_=0)), 0),
                ).where(CallFeedback.about_user_id == user_id)
            )
        ).one()
        total_ratings = int(fb_row[0] or 0)
        down_ratings = int(fb_row[1] or 0)

        duration_seconds = extract("epoch", Call.ended_at - Call.started_at)
        call_row = (
            await db.execute(
                select(
                    func.count(Call.id),
                    func.coalesce(
                        func.sum(case((duration_seconds < SHORT_CALL_THRESHOLD_SECONDS, 1), else_=0)),
                        0,
                    ),
                ).where(
                    Call.ended_at.is_not(None),
                    or_(Call.caller_id == user_id, Call.callee_id == user_id),
                )
            )
        ).one()
        completed_calls = int(call_row[0] or 0)
        short_calls = int(call_row[1] or 0)

    reports_received = await count_reports_received(user_id)
    return compute_trust_score(
        total_ratings=total_ratings,
        down_ratings=down_ratings,
        completed_calls=completed_calls,
        short_calls=short_calls,
        reports_received=reports_received,
    )


async def trust_scores(user_ids: list[UUID]) -> dict[UUID, float]:
    """Compute internal trust scores for a batch of users (never exposed to users)."""
    if not user_ids:
        return {}
    unique_ids = list(dict.fromkeys(user_ids))
    reports_map = await count_reports_received_bulk(unique_ids)

    fb_totals: dict[UUID, tuple[int, int]] = {uid: (0, 0) for uid in unique_ids}
    call_totals: dict[UUID, list[int]] = {uid: [0, 0] for uid in unique_ids}

    async with AsyncSessionLocal() as db:
        fb_rows = (
            await db.execute(
                select(
                    CallFeedback.about_user_id,
                    func.count(CallFeedback.id),
                    func.coalesce(func.sum(case((CallFeedback.rating == "down", 1), else_=0)), 0),
                )
                .where(CallFeedback.about_user_id.in_(unique_ids))
                .group_by(CallFeedback.about_user_id)
            )
        ).all()
        for about_uid, total_r, down_r in fb_rows:
            fb_totals[about_uid] = (int(total_r or 0), int(down_r or 0))

        duration_seconds = extract("epoch", Call.ended_at - Call.started_at)
        call_rows = (
            await db.execute(
                select(
                    Call.caller_id,
                    Call.callee_id,
                    duration_seconds,
                ).where(
                    Call.ended_at.is_not(None),
                    or_(Call.caller_id.in_(unique_ids), Call.callee_id.in_(unique_ids)),
                )
            )
        ).all()
        for caller_id, callee_id, dur in call_rows:
            is_short = 1 if (dur is not None and float(dur) < SHORT_CALL_THRESHOLD_SECONDS) else 0
            if caller_id in call_totals:
                call_totals[caller_id][0] += 1
                call_totals[caller_id][1] += is_short
            if callee_id in call_totals:
                call_totals[callee_id][0] += 1
                call_totals[callee_id][1] += is_short

    return {
        uid: compute_trust_score(
            total_ratings=fb_totals[uid][0],
            down_ratings=fb_totals[uid][1],
            completed_calls=call_totals[uid][0],
            short_calls=call_totals[uid][1],
            reports_received=reports_map.get(uid, 0),
        )
        for uid in unique_ids
    }
