from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr

from src.backend.app.routes.auth import get_current_user, require_admin
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.orgs import (
    accept_invitation_by_id,
    accept_invitation_by_token,
    create_org_invitation,
    create_organization,
    list_org_invitations,
    list_pending_invitations_for_email,
    list_user_workspaces,
    preview_invitation_by_token,
    revoke_org_invitation,
)
from src.backend.app.services.rbac import CurrentUser

router = APIRouter()


class CreateOrgRequest(BaseModel):
    name: str
    slug: Optional[str] = None


class CreateInvitationRequest(BaseModel):
    email: EmailStr
    role_id: int
    custom_priority_override: Optional[int] = None


@router.get("/orgs")
async def get_my_workspaces(user: CurrentUser = Depends(get_current_user)):
    workspaces = await list_user_workspaces(user.id)
    return {"workspaces": workspaces}


@router.post("/orgs")
async def create_new_organization(
    payload: CreateOrgRequest,
    user: CurrentUser = Depends(get_current_user),
):
    try:
        org = await create_organization(user.id, name=payload.name, slug=payload.slug)
        return {"organization": org}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except (CircuitOpenError, HTTPException):
        raise
    except Exception as exc:
        if "unique" in str(exc).lower():
            raise HTTPException(status_code=409, detail="An organization with that slug already exists.")
        raise HTTPException(status_code=500, detail="Failed to create organization.")


@router.get("/admin/org/invitations")
async def get_org_invitations(admin: CurrentUser = Depends(require_admin)):
    invitations = await list_org_invitations(admin.org_id)
    return {"invitations": invitations}


@router.post("/admin/org/invitations")
async def invite_member(
    payload: CreateInvitationRequest,
    admin: CurrentUser = Depends(require_admin),
):
    try:
        inv = await create_org_invitation(
            org_id=admin.org_id,
            invited_by_user_id=admin.id,
            email=str(payload.email),
            role_id=payload.role_id,
            custom_priority_override=payload.custom_priority_override,
        )
        return {"invitation": inv}
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.delete("/admin/org/invitations/{invite_id}")
async def cancel_org_invitation(
    invite_id: str,
    admin: CurrentUser = Depends(require_admin),
):
    try:
        revoked = await revoke_org_invitation(admin.org_id, invite_id)
        if not revoked:
            raise HTTPException(status_code=404, detail="Pending invitation not found.")
        return {"message": "Invitation revoked."}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.get("/invitations/pending")
async def get_pending_invitations(user: CurrentUser = Depends(get_current_user)):
    invitations = await list_pending_invitations_for_email(user.email)
    return {"invitations": invitations}


@router.get("/invitations/{token}")
async def get_invitation_preview(token: str):
    try:
        invitation = await preview_invitation_by_token(token)
        return {"invitation": invitation}
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))


@router.post("/invitations/id/{invite_id}/accept")
async def accept_invitation_id(
    invite_id: str,
    user: CurrentUser = Depends(get_current_user),
):
    try:
        result = await accept_invitation_by_id(invite_id, user)
        return result
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.post("/invitations/{token}/accept")
async def accept_invitation_token(
    token: str,
    user: CurrentUser = Depends(get_current_user),
):
    try:
        result = await accept_invitation_by_token(token, user)
        return result
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
