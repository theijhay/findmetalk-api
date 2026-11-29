"""Every model is imported here so Alembic sees it on ``Base.metadata``.

A new model file is added to this list in the same change that creates it.
"""

from api.v1.models.admin.audit import AuditLog
from api.v1.models.admin.config import ConfigEntry
from api.v1.models.auth.auth import AuthSession, EmailCode, SignupInvite, SpentRefreshToken, User
from api.v1.models.base_model import BaseTableModel
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.calls.feedback import CallFeedback
from api.v1.models.calls.recent import Recent
from api.v1.models.circles.circle import Circle, CircleMember
from api.v1.models.circles.invite import CircleInvite
from api.v1.models.profiles.profile import Profile
from api.v1.models.profiles.settings import UserPrivacySettings
from api.v1.models.safety.block import Block
from api.v1.models.safety.moderation_action import ModerationAction
from api.v1.models.safety.report import Report

__all__ = [
    "AuditLog",
    "AuthSession",
    "BaseTableModel",
    "Block",
    "Call",
    "CallFeedback",
    "CallRequest",
    "Circle",
    "CircleInvite",
    "CircleMember",
    "ConfigEntry",
    "EmailCode",
    "ModerationAction",
    "Profile",
    "Recent",
    "Report",
    "SignupInvite",
    "SpentRefreshToken",
    "User",
    "UserPrivacySettings",
]
