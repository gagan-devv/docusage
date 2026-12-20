import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.backend.app.routes.auth import get_accessible_contract_id, get_current_user, require_admin
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.rbac import (
    CurrentUser,
    grant_contract_access,
    list_contract_grants,
    list_org_members,
    list_org_roles,
    revoke_contract_access,
    update_member_role,
    update_org_role,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _http_exception_for_value_error(ve: ValueError) -> HTTPException:
    msg = str(ve)
    status = 404 if "not found" in msg.lower() else 400
    return HTTPException(status_code=status, detail=msg)


class RoleUpdateRequest(BaseModel):
    priority: int = Field(ge=1, le=100)
    description: Optional[str] = None


class MemberUpdateRequest(BaseModel):
    role_id: int
    custom_priority_override: Optional[int] = Field(default=None, ge=1, le=100)


class GrantAccessRequest(BaseModel):
    target_user_id: str
    permission_level: Optional[str] = "view"
    expires_at: Optional[datetime] = None


@router.get("/org/roles")
async def get_roles(admin: CurrentUser = Depends(require_admin)):
    roles = await list_org_roles(admin.org_id)
    return {"roles": roles}


@router.put("/org/roles/{role_id}")
async def edit_role_priority(role_id: int, payload: RoleUpdateRequest, admin: CurrentUser = Depends(require_admin)):
    try:
        updated = await update_org_role(
            role_id,
            priority=payload.priority,
            description=payload.description,
            org_id=admin.org_id,
        )
        return updated
    except ValueError as ve:
        raise _http_exception_for_value_error(ve)
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Failed to update organization role %s", role_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/org/members")
async def get_members(admin: CurrentUser = Depends(require_admin)):
    members = await list_org_members(admin.org_id)
    return {"members": members}


@router.put("/org/members/{user_id}")
async def edit_member(user_id: str, payload: MemberUpdateRequest, admin: CurrentUser = Depends(require_admin)):
    try:
        updated = await update_member_role(
            org_id=admin.org_id,
            user_id=user_id,
            role_id=payload.role_id,
            custom_priority_override=payload.custom_priority_override,
        )
        return updated
    except ValueError as ve:
        raise _http_exception_for_value_error(ve)
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Failed to update member %s", user_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/contracts/{contract_id}/grants")
async def get_contract_grants(contract_id: str = Depends(get_accessible_contract_id)):
    grants = await list_contract_grants(contract_id)
    return {"grants": grants}


@router.post("/contracts/{contract_id}/grants")
async def create_contract_grant(
    contract_id: str,
    payload: GrantAccessRequest,
    user: CurrentUser = Depends(get_current_user),
):
    try:
        grant = await grant_contract_access(
            contract_id=contract_id,
            target_user_id=payload.target_user_id,
            granted_by=user,
            permission_level=payload.permission_level or "view",
            expires_at=payload.expires_at,
        )
        return grant
    except ValueError as ve:
        raise _http_exception_for_value_error(ve)
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception:
        logger.exception("Failed to create contract grant for contract %s", contract_id)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.delete("/contracts/{contract_id}/grants/{target_user_id}")
async def delete_contract_grant(
    contract_id: str,
    target_user_id: str,
    user: CurrentUser = Depends(get_current_user),
):
    try:
        deleted = await revoke_contract_access(
            contract_id=contract_id, target_user_id=target_user_id, revoked_by=user
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Access grant not found")
        return {"message": "Access grant revoked successfully"}
    except (CircuitOpenError, HTTPException):
        raise
    except ValueError as ve:
        raise _http_exception_for_value_error(ve)
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except Exception:
        logger.exception("Failed to revoke contract grant for contract %s", contract_id)
        raise HTTPException(status_code=500, detail="Internal server error")
