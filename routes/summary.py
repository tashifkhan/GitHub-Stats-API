from fastapi import APIRouter, Depends, Path

from models.canonical import make_envelope
from routes.dependencies import get_analytics_service
from services import canonical_mapper
from services.analytics_service import AnalyticsService


router = APIRouter(tags=["Canonical"])


@router.get("/{username}", summary="Canonical summary")
async def get_summary(
    username: str = Path(..., description="GitHub username"),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
):
    # Only commits and active days are shown, so skip the other card sections.
    contrib = await analytics_service.get_user_contributions(username, None)
    return make_envelope(username, canonical_mapper.summary_from_contributions(contrib))
