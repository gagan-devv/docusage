from fastapi import APIRouter, Depends, Response
from prometheus_client import CONTENT_TYPE_LATEST
from src.backend.app.routes.auth import require_admin
from src.backend.app.services.rbac import CurrentUser
from src.backend.app.utils.metrics import get_metrics_content

router = APIRouter()


@router.get("/metrics", tags=["observability"])
async def get_metrics(admin: CurrentUser = Depends(require_admin)):
    """Endpoint exposing Prometheus metrics in text exposition format (admin-only)."""
    return Response(content=get_metrics_content(), media_type=CONTENT_TYPE_LATEST)
