import logging
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from src.backend.app.services.provider_manager import (
    SUPPORTED_PROVIDERS,
    delete_provider_settings,
    fetch_ollama_tags,
    save_provider_setting,
    get_active_setting,
    get_ollama_base_url,
    is_safe_ollama_url,
)
from src.backend.app.routes.auth import get_current_user, require_admin
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.rbac import CurrentUser

router = APIRouter()
logger = logging.getLogger(__name__)

class ProviderSettingRequest(BaseModel):
    provider: str
    selected_llm: str
    selected_embedding: str
    api_key: Optional[str] = None
    ollama_base_url: Optional[str] = None

@router.get("/providers")
async def get_providers(user: CurrentUser = Depends(get_current_user)):
    return {"providers": SUPPORTED_PROVIDERS}

@router.get("/ollama/models")
async def get_ollama_models(url: Optional[str] = None, admin: CurrentUser = Depends(require_admin)):
    if url is not None and not is_safe_ollama_url(url):
        raise HTTPException(status_code=400, detail="Disallowed Ollama base URL host or scheme")
    tags = await fetch_ollama_tags(url)
    return {
        "base_url": url or get_ollama_base_url(),
        "connected": len(tags) > 0 or bool(tags),
        "models": tags,
    }

@router.get("/")
async def read_active_settings(user: CurrentUser = Depends(get_current_user)):
    return await get_active_setting(org_id=user.org_id)

@router.post("/")
async def update_settings(payload: ProviderSettingRequest, admin: CurrentUser = Depends(require_admin)):
    if payload.ollama_base_url is not None and not is_safe_ollama_url(payload.ollama_base_url):
        raise HTTPException(status_code=400, detail="Disallowed Ollama base URL host or scheme")
    try:
        updated = await save_provider_setting(
            provider=payload.provider,
            selected_llm=payload.selected_llm,
            selected_embedding=payload.selected_embedding,
            api_key=payload.api_key,
            ollama_base_url=payload.ollama_base_url,
            org_id=admin.org_id,
        )
        return updated
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Failed to save provider settings")
        raise HTTPException(status_code=500, detail="Failed to save provider settings")


@router.delete("/", status_code=204)
async def delete_settings(admin: CurrentUser = Depends(require_admin)):
    try:
        await delete_provider_settings(org_id=admin.org_id)
        return None
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Failed to delete provider settings")
        raise HTTPException(status_code=500, detail="Failed to delete provider settings")
