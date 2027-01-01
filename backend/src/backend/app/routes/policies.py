from fastapi import APIRouter, HTTPException, Query, Depends
from typing import List
from src.backend.app.models.policies import PolicyCreate, PolicyResponse
from src.backend.app.services.policies import (
    DuplicatePolicyError,
    create_policy,
    get_policy,
    update_policy,
    list_policies,
    delete_policy
)
from src.backend.app.routes.auth import get_current_user, require_admin
from src.backend.app.services.rbac import CurrentUser

router = APIRouter()

@router.post("/", response_model=PolicyResponse, status_code=201)
async def create_new_policy(policy: PolicyCreate, admin: CurrentUser = Depends(require_admin)):
    try:
        return await create_policy(
            name=policy.name,
            rules=[r.model_dump() for r in policy.rules],
            org_id=admin.org_id,
        )
    except DuplicatePolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

@router.get("/", response_model=List[PolicyResponse])
async def get_all_policies(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    user: CurrentUser = Depends(get_current_user)
):
    return await list_policies(skip=skip, limit=limit, org_id=user.org_id)

@router.get("/{policy_id}", response_model=PolicyResponse)
async def get_policy_by_id(policy_id: int, user: CurrentUser = Depends(get_current_user)):
    policy = await get_policy(policy_id, org_id=user.org_id)
    if not policy:
        raise HTTPException(status_code=404, detail="Policy not found")
    return policy

@router.put("/{policy_id}", response_model=PolicyResponse)
async def update_existing_policy(
    policy_id: int,
    policy: PolicyCreate,
    admin: CurrentUser = Depends(require_admin),
):
    try:
        updated = await update_policy(
            policy_id,
            name=policy.name,
            rules=[r.model_dump() for r in policy.rules],
            org_id=admin.org_id,
        )
    except DuplicatePolicyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Policy not found")
    return updated

@router.delete("/{policy_id}", status_code=204)
async def remove_policy(policy_id: int, admin: CurrentUser = Depends(require_admin)):
    success = await delete_policy(policy_id, org_id=admin.org_id)
    if not success:
        raise HTTPException(status_code=404, detail="Policy not found")
    return None
