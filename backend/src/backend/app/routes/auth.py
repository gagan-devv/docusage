import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from src.backend.app.config import settings

from src.backend.app.services.auth import (
    fetch_user_full_profile,
    handle_clerk_webhook,
    resolve_or_provision_clerk_user,
    save_user_profile,
)
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.rbac import CurrentUser, check_contract_access
from src.backend.app.utils.jwt import ClerkTokenError, verify_clerk_token
from src.backend.app.utils.logging import logger

router = APIRouter()

QA_BYPASS_TOKEN = "qa-bypass-token"
QA_BYPASS_CLERK_ID = "qa-bypass-admin"
QA_BYPASS_EMAIL = "qa-admin@docusage.local"
QA_BYPASS_NAME = "QA Admin"


def _is_qa_auth_bypass_enabled() -> bool:
    """Return True only when QA_AUTH_BYPASS is explicitly enabled outside production."""
    env = (os.getenv("ENVIRONMENT") or settings.environment or "").strip().lower()
    docusage_env = (os.getenv("DOCUSAGE_ENV") or settings.docusage_env or "").strip().lower()
    if env == "production" or docusage_env == "production":
        return False

    env_flag = os.getenv("QA_AUTH_BYPASS")
    if env_flag is not None:
        return env_flag.strip().lower() in ("1", "true", "yes")
    return bool(settings.qa_auth_bypass)


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    title: Optional[str] = None
    department: Optional[str] = None
    phone: Optional[str] = None
    bio: Optional[str] = None
    jurisdictions: Optional[List[str]] = None
    timezone: Optional[str] = None
    preferences: Optional[Dict[str, Any]] = None
    avatar_url: Optional[str] = None


async def get_current_user(
    authorization: Optional[str] = Header(None),
    x_org_id: Optional[str] = Header(None, alias="X-Org-Id"),
) -> CurrentUser:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required")

    token = authorization.split("Bearer ", 1)[1].strip()
    if token == QA_BYPASS_TOKEN:
        if not _is_qa_auth_bypass_enabled():
            raise HTTPException(status_code=401, detail="Invalid authentication token")
        try:
            return await resolve_or_provision_clerk_user(
                clerk_id=QA_BYPASS_CLERK_ID,
                email=QA_BYPASS_EMAIL,
                name=QA_BYPASS_NAME,
                active_org_id=x_org_id,
            )
        except PermissionError as pe:
            raise HTTPException(status_code=403, detail=str(pe))
        except (CircuitOpenError, HTTPException):
            raise
        except Exception:
            logger.exception("Unhandled error resolving QA bypass user")
            raise HTTPException(status_code=500, detail="Internal server error")

    try:
        payload = verify_clerk_token(token)
    except ClerkTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc))

    clerk_id = str(payload.get("sub") or "").strip()
    if not clerk_id:
        raise HTTPException(status_code=401, detail="Invalid authentication token")

    email = payload.get("email")
    name = payload.get("name")
    try:
        return await resolve_or_provision_clerk_user(
            clerk_id=clerk_id,
            email=email,
            name=name,
            active_org_id=x_org_id,
        )
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Unhandled error resolving Clerk user")
        raise HTTPException(status_code=500, detail="Internal server error")


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Administrator or Owner access required")
    return user


async def get_accessible_contract_id(contract_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    if not await check_contract_access(user, contract_id, required_level="view"):
        raise HTTPException(status_code=403, detail="Forbidden: Insufficient seniority priority or access permissions")
    return contract_id


async def get_editable_contract_id(contract_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    if not await check_contract_access(user, contract_id, required_level="edit"):
        raise HTTPException(status_code=403, detail="Forbidden: Insufficient seniority priority or edit permissions")
    return contract_id


async def get_admin_contract_id(contract_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    if not await check_contract_access(user, contract_id, required_level="admin"):
        raise HTTPException(status_code=403, detail="Forbidden: Administrator or Owner access required for this contract")
    return contract_id


@router.get("/me")
async def get_me(user: CurrentUser = Depends(get_current_user)):
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "name": user.name or (user.email.split("@")[0].replace(".", " ").title() if user.email else "User"),
            "org_id": user.org_id,
            "role": user.role,
            "priority": user.priority,
            "is_admin": user.is_admin,
            "is_personal_workspace": user.is_personal_workspace,
        }
    }


@router.get("/profile")
async def get_profile(user: CurrentUser = Depends(get_current_user)):
    try:
        profile = await fetch_user_full_profile(user.id, org_id=user.org_id)
        return {"profile": profile}
    except (LookupError, ValueError) as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Unhandled error in /profile GET")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.put("/profile")
async def update_profile(payload: ProfileUpdateRequest, user: CurrentUser = Depends(get_current_user)):
    try:
        data = payload.model_dump(exclude_unset=True) if hasattr(payload, "model_dump") else payload.dict(exclude_unset=True)
        updated = await save_user_profile(user.id, data, org_id=user.org_id)
        return {"profile": updated}
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Unhandled error in /profile PUT")
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/webhooks/clerk")
async def clerk_webhook(request: Request):
    try:
        payload_bytes = await request.body()
        return await handle_clerk_webhook(payload_bytes, dict(request.headers))
    except PermissionError as pe:
        raise HTTPException(status_code=401, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Unhandled error in /auth/webhooks/clerk")
        raise HTTPException(status_code=500, detail="Internal server error")
