"""Schemas for private post-call feedback (Spec 7.6, SAFE-5)."""

from typing import Literal

from pydantic import BaseModel

FeedbackRating = Literal["up", "down"]


class CallFeedbackRequest(BaseModel):
    rating: FeedbackRating
