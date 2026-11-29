from fastapi import APIRouter

from api.v1.routes.auth.auth import account, auth
from api.v1.routes.calls.recents import recents
from api.v1.routes.calls.requests import calls
from api.v1.routes.circles.circles import circles
from api.v1.routes.circles.invites import circle_invites
from api.v1.routes.media_tokens.media import media
from api.v1.routes.presence.ws import presence
from api.v1.routes.profiles.profile import profiles
from api.v1.routes.safety.blocks import safety
from api.v1.routes.safety.reports import reports

api_version_one = APIRouter(prefix="/api/v1")
api_version_one.include_router(auth)
api_version_one.include_router(account)
api_version_one.include_router(profiles)
api_version_one.include_router(presence)
api_version_one.include_router(calls)
api_version_one.include_router(recents)
api_version_one.include_router(circles)
api_version_one.include_router(circle_invites)
api_version_one.include_router(media)
api_version_one.include_router(safety)
api_version_one.include_router(reports)
