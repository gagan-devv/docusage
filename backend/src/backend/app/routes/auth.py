from fastapi import APIRouter, HTTPException, Depends, Header
from pydantic import BaseModel, EmailStr
from typing import Optional, Dict, Any, List
from src.backend.app.services.auth import (
    EmailDeliveryError,
    RateLimitError,
    request_email_otp,
    verify_email_otp,
    refresh_user_tokens,
    fetch_user_full_profile,
    save_user_profile,
    revoke_user_sessions,
    list_user_sessions,
    revoke_single_session,
)
from src.backend.app.services.rbac import CurrentUser, check_contract_access
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.utils.jwt import decode_token
from src.backend.app.utils.logging import logger

router = APIRouter()

class OTPRequest(BaseModel):
    email: EmailStr
    purpose: Optional[str] = "login"

class OTPVerify(BaseModel):
    email: EmailStr
    code: str
    name: Optional[str] = None
    title: Optional[str] = None
    department: Optional[str] = None

class RefreshRequest(BaseModel):
    refresh_token: str

class LogoutRequest(BaseModel):
    refresh_token: Optional[str] = None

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

class RevokeSessionRequest(BaseModel):
    session_id: str

async def get_current_user(authorization: Optional[str] = Header(None)) -> CurrentUser:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required")

    token = authorization.split("Bearer ", 1)[1].strip()
    payload = decode_token(token)
    if not payload or payload.get("type") != "access" or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="Invalid or expired access token")

    user_id = str(payload.get("sub"))
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT is_active FROM users WHERE id = %s", (user_id,))
        row = cursor.fetchone()
        cursor.close()
    finally:
        release_db_connection(conn)

    if not row:
        raise HTTPException(status_code=401, detail="User not found")
    if not row[0]:
        raise HTTPException(status_code=403, detail="User account is inactive")

    email = payload.get("email", "")
    default_name = email.split("@")[0].replace(".", " ").title() if email else "User"

    return CurrentUser(
        id=user_id,
        email=email,
        name=payload.get("name", default_name),
        org_id=payload.get("org_id", ""),
        role=payload.get("role", "Associate"),
        priority=payload.get("priority", 40),
        is_admin=bool(payload.get("is_admin", False)),
    )

def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Administrator or Owner access required")
    return user

async def get_accessible_contract_id(contract_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    if not await check_contract_access(user, contract_id, required_level="view"):
        raise HTTPException(status_code=403, detail="Forbidden: Insufficient seniority priority or access permissions")
    return contract_id

async def get_admin_contract_id(contract_id: str, user: CurrentUser = Depends(get_current_user)) -> str:
    if not await check_contract_access(user, contract_id, required_level="admin"):
        raise HTTPException(status_code=403, detail="Forbidden: Administrator or Owner access required for this contract")
    return contract_id

@router.post("/otp/request")
async def send_otp(payload: OTPRequest):
    try:
        res = await request_email_otp(email=str(payload.email), purpose=payload.purpose)
        return res
    except RateLimitError as rle:
        raise HTTPException(status_code=429, detail=str(rle))
    except EmailDeliveryError:
        raise HTTPException(status_code=503, detail="Verification email service unavailable")
    except Exception:
        logger.exception("Unhandled error in /otp/request")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.post("/otp/verify")
async def verify_otp(payload: OTPVerify):
    try:
        res = await verify_email_otp(
            email=str(payload.email),
            otp_code=payload.code,
            name=payload.name,
            title=payload.title,
            department=payload.department,
        )
        return res
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception:
        logger.exception("Unhandled error in /otp/verify")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.post("/refresh")
async def refresh_tokens(payload: RefreshRequest):
    try:
        res = await refresh_user_tokens(payload.refresh_token)
        return res
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=401, detail=str(ve))
    except Exception:
        logger.exception("Unhandled error in /refresh")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.post("/logout")
async def logout(payload: Optional[LogoutRequest] = None, user: CurrentUser = Depends(get_current_user)):
    try:
        token = payload.refresh_token if payload else None
        await revoke_user_sessions(user.id, token)
        return {"message": "Session terminated and refresh tokens revoked."}
    except Exception:
        logger.exception("Unhandled error in /logout")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.get("/me")
async def get_me(user: CurrentUser = Depends(get_current_user)):
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "name": user.name or (user.email.split("@")[0].replace(".", " ").title() if user.email else "Counsel"),
            "org_id": user.org_id,
            "role": user.role,
            "priority": user.priority,
            "is_admin": user.is_admin,
        }
    }

@router.get("/profile")
async def get_profile(user: CurrentUser = Depends(get_current_user)):
    try:
        profile = await fetch_user_full_profile(user.id)
        return {"profile": profile}
    except (LookupError, ValueError) as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception:
        logger.exception("Unhandled error in /profile GET")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.put("/profile")
async def update_profile(payload: ProfileUpdateRequest, user: CurrentUser = Depends(get_current_user)):
    try:
        data = payload.model_dump(exclude_unset=True) if hasattr(payload, "model_dump") else payload.dict(exclude_unset=True)
        updated = await save_user_profile(user.id, data)
        return {"profile": updated}
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception:
        logger.exception("Unhandled error in /profile PUT")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.get("/sessions")
async def get_sessions(user: CurrentUser = Depends(get_current_user)):
    try:
        sessions = await list_user_sessions(user.id)
        return {"sessions": sessions}
    except Exception:
        logger.exception("Unhandled error in /sessions GET")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.post("/sessions/revoke")
async def revoke_session(payload: RevokeSessionRequest, user: CurrentUser = Depends(get_current_user)):
    try:
        await revoke_single_session(user.id, payload.session_id)
        return {"message": "Session revoked."}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except Exception:
        logger.exception("Unhandled error in /sessions/revoke")
        raise HTTPException(status_code=500, detail="Internal server error")

@router.post("/sessions/revoke-all")
async def revoke_all_sessions(user: CurrentUser = Depends(get_current_user)):
    try:
        await revoke_user_sessions(user.id)
        return {"message": "All sessions revoked."}
    except Exception:
        logger.exception("Unhandled error in /sessions/revoke-all")
        raise HTTPException(status_code=500, detail="Internal server error")
