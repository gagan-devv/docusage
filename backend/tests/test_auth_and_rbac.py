import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from tests.fakes import FakeDBPool, FakePGConnection
from src.backend.app.services.auth import (
    fetch_user_full_profile,
    hash_secret,
    list_user_sessions,
    refresh_user_tokens,
    request_email_otp,
    revoke_single_session,
    revoke_user_sessions,
    save_user_profile,
    verify_email_otp,
    verify_secret,
)
from src.backend.app.utils.jwt import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    REFRESH_TOKEN_EXPIRE_DAYS,
    create_access_token,
    create_refresh_token,
    decode_token,
)


def _patch_fake_db(monkeypatch, conn: FakePGConnection) -> FakeDBPool:
    """Wire FakeDBPool into both auth service and auth routes."""
    pool = FakeDBPool(conn)
    monkeypatch.setattr("src.backend.app.services.auth.get_db_connection", pool.getconn)
    monkeypatch.setattr("src.backend.app.services.auth.release_db_connection", pool.putconn)
    monkeypatch.setattr("src.backend.app.routes.auth.get_db_connection", pool.getconn, raising=False)
    monkeypatch.setattr("src.backend.app.routes.auth.release_db_connection", pool.putconn, raising=False)
    return pool


def test_access_token_ttl_30_minutes():
    user_id = "00000000-0000-0000-0000-000000000001"
    token = create_access_token(
        user_id=user_id,
        email="test@docusage.ai",
        org_id="11111111-1111-1111-1111-111111111111",
        role="Partner",
        priority=90,
        is_admin=True,
    )
    payload = decode_token(token)
    assert payload is not None
    assert payload["sub"] == user_id
    assert payload["role"] == "Partner"
    assert payload["priority"] == 90
    assert payload["is_admin"] is True
    assert payload["type"] == "access"

    ttl = payload["exp"] - payload["iat"]
    assert ttl == ACCESS_TOKEN_EXPIRE_MINUTES * 60


def test_refresh_token_ttl_7_days():
    user_id = "00000000-0000-0000-0000-000000000002"
    res = create_refresh_token(user_id=user_id)
    token = res["token"]
    payload = decode_token(token)
    assert payload is not None
    assert payload["sub"] == user_id
    assert payload["type"] == "refresh"
    assert "family_id" in payload

    ttl = payload["exp"] - payload["iat"]
    assert ttl == REFRESH_TOKEN_EXPIRE_DAYS * 86400


def test_secret_hashing_and_verification():
    secret = "948215"
    hashed = hash_secret(secret)
    assert hashed != secret
    assert verify_secret(secret, hashed) is True
    assert verify_secret("000000", hashed) is False


def test_unauthenticated_rejection_in_get_current_user(monkeypatch):
    from fastapi import HTTPException
    from src.backend.app.routes.auth import get_current_user, require_admin
    from src.backend.app.services.rbac import CurrentUser

    # None or missing header raises 401
    with pytest.raises(HTTPException) as exc1:
        asyncio.run(get_current_user(None))
    assert exc1.value.status_code == 401

    # Invalid token raises 401
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(get_current_user("Bearer invalid.jwt.token"))
    assert exc2.value.status_code == 401

    # Inactive user in DB raises 403
    user_id = "00000000-0000-0000-0000-000000000002"
    token = create_access_token(
        user_id=user_id,
        email="inactive@docusage.ai",
        org_id="11111111-1111-1111-1111-111111111111",
        role="Associate",
        priority=30,
        is_admin=False,
    )
    conn = FakePGConnection()
    conn.add_handler("FROM users WHERE id =", rows=[(False,)])
    _patch_fake_db(monkeypatch, conn)

    with pytest.raises(HTTPException) as exc_inactive:
        asyncio.run(get_current_user(f"Bearer {token}"))
    assert exc_inactive.value.status_code == 403

    # Non-admin user rejected by require_admin
    user = CurrentUser(
        id=user_id,
        email="associate@docusage.ai",
        org_id="11111111-1111-1111-1111-111111111111",
        role="Associate",
        priority=30,
        is_admin=False,
    )
    with pytest.raises(HTTPException) as exc3:
        require_admin(user)
    assert exc3.value.status_code == 403


def test_production_secret_enforcement(monkeypatch):
    import src.backend.app.utils.security as sec_mod
    from src.backend.app.config import settings

    monkeypatch.setattr(settings, "docusage_env", "production")
    monkeypatch.setattr(settings, "secret_key", SecretStr(""))
    monkeypatch.setattr(sec_mod, "_FERNET_INSTANCE", None)

    with pytest.raises(RuntimeError, match="SECRET_KEY environment variable must be set in production mode"):
        sec_mod.get_fernet_cipher()


def test_send_otp_email_via_resend_mock(monkeypatch):
    from src.backend.app.services.auth import send_otp_email
    import resend

    monkeypatch.setenv("RESEND_API_KEY", "re_test_key_12345678")
    monkeypatch.setattr("src.backend.app.config.settings.resend_api_key", "re_test_key_12345678")

    sent_calls = []

    def mock_send(params):
        sent_calls.append(params)
        return {"id": "msg_resend_12345"}

    monkeypatch.setattr(resend.Emails, "send", mock_send)

    res = send_otp_email("partner@docusage.ai", "582914")
    assert res["status"] == "delivered"
    assert res["provider"] == "resend"
    assert len(sent_calls) == 1
    assert sent_calls[0]["to"] == ["partner@docusage.ai"]
    assert "582914" in sent_calls[0]["subject"]
    assert "582914" in sent_calls[0]["html"]


def test_send_otp_email_fallback_when_unconfigured(monkeypatch):
    from src.backend.app.services.auth import send_otp_email

    monkeypatch.setenv("RESEND_API_KEY", "")
    monkeypatch.setattr("src.backend.app.config.settings.resend_api_key", "")

    res = send_otp_email("associate@docusage.ai", "123456")
    assert res["status"] == "logged"
    assert res["provider"] == "local"


# ---------------------------------------------------------------------------
# TDD Vertical Slice 1:
# test_otp_request_rejects_invalid_email_fails_closed_on_email_error_and_hides_dev_otp_in_staging
# ---------------------------------------------------------------------------
@pytest.mark.anyio
async def test_otp_request_rejects_invalid_email_fails_closed_on_email_error_and_hides_dev_otp_in_staging(
    monkeypatch,
):
    from fastapi import FastAPI
    from src.backend.app.config import settings
    from src.backend.app.routes.auth import router as auth_router

    app = FastAPI()
    app.include_router(auth_router, prefix="/api/auth")
    client = TestClient(app)

    # 1. Invalid email rejected with 422 by EmailStr
    resp_invalid = client.post("/api/auth/otp/request", json={"email": "not-an-email"})
    assert resp_invalid.status_code == 422

    # 2. In staging, dev_otp MUST be None and email failure MUST fail closed with 503
    conn = FakePGConnection()
    _patch_fake_db(monkeypatch, conn)
    monkeypatch.setattr(settings, "docusage_env", "staging")
    monkeypatch.setattr(settings, "enable_dev_otp", True)

    # Simulate email provider error in staging -> HTTP 503
    monkeypatch.setattr(
        "src.backend.app.services.auth.send_otp_email",
        lambda email, otp, purpose="login": {"status": "error", "provider": "resend", "error": "SMTP down"},
    )
    resp_fail = client.post("/api/auth/otp/request", json={"email": "counsel@docusage.ai"})
    assert resp_fail.status_code == 503

    # Simulate email delivery success in staging -> 200, dev_otp is hidden (None)
    monkeypatch.setattr(
        "src.backend.app.services.auth.send_otp_email",
        lambda email, otp, purpose="login": {"status": "delivered", "provider": "resend", "id": "msg_1"},
    )
    resp_ok = client.post("/api/auth/otp/request", json={"email": "counsel@docusage.ai"})
    assert resp_ok.status_code == 200
    assert resp_ok.json()["dev_otp"] is None


# ---------------------------------------------------------------------------
# TDD Vertical Slice 2:
# test_otp_verify_atomic_lockout_and_rejects_inactive_or_uninvited_users
# ---------------------------------------------------------------------------
@pytest.mark.anyio
async def test_otp_verify_atomic_lockout_and_rejects_inactive_or_uninvited_users(monkeypatch):
    conn = FakePGConnection()
    _patch_fake_db(monkeypatch, conn)

    otp_code = "654321"
    otp_hash = hash_secret(otp_code)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)

    # Case A: attempts >= 5 -> locked out, and FOR UPDATE was used
    conn.add_handler(
        "FROM auth_otp_codes",
        rows=[(1, otp_hash, future, 5)],
    )
    with pytest.raises(ValueError, match="Maximum verification attempts exceeded"):
        await verify_email_otp("user@docusage.ai", otp_code)
    assert any("FOR UPDATE" in q.upper() for q in conn.for_update_queries)

    # Case B: Valid OTP, but user does NOT exist in users table -> rejected (no auto-enroll!)
    conn2 = FakePGConnection()
    _patch_fake_db(monkeypatch, conn2)
    conn2.add_handler("FROM auth_otp_codes", rows=[(2, otp_hash, future, 0)])
    conn2.add_handler("FROM users WHERE email =", rows=[])

    with pytest.raises(PermissionError):
        await verify_email_otp("stranger@evil.com", otp_code)
    # Ensure no INSERT INTO users or SELECT id FROM organizations LIMIT 1 happened
    assert not any("insert into users" in sql.lower() for sql, _ in conn2.executed_queries)
    assert not any("select id from organizations limit 1" in sql.lower() for sql, _ in conn2.executed_queries)

    # Case C: Valid OTP, user exists but is_active = False -> rejected
    conn3 = FakePGConnection()
    _patch_fake_db(monkeypatch, conn3)
    user_id = str(uuid.uuid4())
    conn3.add_handler("FROM auth_otp_codes", rows=[(3, otp_hash, future, 0)])
    conn3.add_handler("FROM users WHERE email =", rows=[(user_id, "inactive@docusage.ai", "Inactive", False)])

    with pytest.raises(PermissionError, match="inactive"):
        await verify_email_otp("inactive@docusage.ai", otp_code)

    # Case D: Valid OTP, active user, but NO organization_members row -> rejected (no auto-enroll!)
    conn4 = FakePGConnection()
    _patch_fake_db(monkeypatch, conn4)
    conn4.add_handler("FROM auth_otp_codes", rows=[(4, otp_hash, future, 0)])
    conn4.add_handler("FROM users WHERE email =", rows=[(user_id, "orphan@docusage.ai", "Orphan", True)])
    conn4.add_handler("FROM organization_members", rows=[])

    with pytest.raises(PermissionError, match="organization"):
        await verify_email_otp("orphan@docusage.ai", otp_code)


# ---------------------------------------------------------------------------
# TDD Vertical Slice 3:
# test_refresh_rotation_replay_revokes_family_and_logout_checks_user_ownership
# ---------------------------------------------------------------------------
@pytest.mark.anyio
async def test_refresh_rotation_replay_revokes_family_and_logout_checks_user_ownership(monkeypatch):
    user_id = str(uuid.uuid4())
    org_id = str(uuid.uuid4())
    rt_info = create_refresh_token(user_id=user_id)
    raw_refresh = rt_info["token"]
    family_id = rt_info["family_id"]
    token_hash = hashlib.sha256(raw_refresh.encode("utf-8")).hexdigest()
    future = datetime.now(timezone.utc) + timedelta(days=7)

    # 1. Refresh rotation uses FOR UPDATE & atomic UPDATE ... WHERE is_revoked = FALSE RETURNING
    conn = FakePGConnection()
    _patch_fake_db(monkeypatch, conn)

    tokens_state = {
        token_hash: {"id": 10, "is_revoked": False, "expires_at": future, "family_id": family_id, "user_id": user_id}
    }

    def select_rt(sql, params):
        th = params[0]
        rec = tokens_state.get(th)
        if not rec:
            return []
        return [(rec["id"], rec["is_revoked"], rec["expires_at"])]

    def update_rt_atomic(sql, params):
        if "WHERE id = %s AND is_revoked = FALSE" in sql:
            rid = params[0]
            for rec in tokens_state.values():
                if rec["id"] == rid and not rec["is_revoked"]:
                    rec["is_revoked"] = True
                    return [(rid,)]
            return []
        if "WHERE family_id = %s" in sql:
            fid = params[0]
            for rec in tokens_state.values():
                if rec["family_id"] == fid:
                    rec["is_revoked"] = True
            return []
        return []

    def insert_rt(sql, params):
        uid, th, fid, exp = params
        tokens_state[th] = {"id": 11, "is_revoked": False, "expires_at": exp, "family_id": fid, "user_id": uid}
        return []

    conn.add_handler("FROM refresh_tokens WHERE token_hash =", handler=select_rt)
    conn.add_handler("UPDATE refresh_tokens SET is_revoked = TRUE", handler=update_rt_atomic)
    conn.add_handler("INSERT INTO refresh_tokens", handler=insert_rt)
    conn.add_handler(
        "FROM users u",
        rows=[("counsel@docusage.ai", "Counsel", org_id, "Associate", 40, False, True)],
    )

    refreshed = await refresh_user_tokens(raw_refresh)
    assert refreshed["refresh_token"] != raw_refresh
    assert any("FOR UPDATE" in q.upper() for q in conn.for_update_queries)

    # Replay of old refresh token revokes the entire family (including the newly issued one)
    with pytest.raises(ValueError, match="expired or compromised"):
        await refresh_user_tokens(raw_refresh)
    assert all(rec["is_revoked"] for rec in tokens_state.values())

    # 2. Logout with a foreign refresh token must NOT revoke all caller sessions
    conn_logout = FakePGConnection()
    _patch_fake_db(monkeypatch, conn_logout)
    foreign_token = create_refresh_token(user_id=str(uuid.uuid4()))["token"]
    conn_logout.add_handler("SELECT family_id FROM refresh_tokens WHERE token_hash = %s AND user_id = %s", rows=[])

    await revoke_user_sessions(user_id, foreign_token)
    # Verify no broad "UPDATE refresh_tokens SET is_revoked = TRUE WHERE user_id = %s" ran
    assert not any(
        "update refresh_tokens set is_revoked = true where user_id" in sql.lower()
        for sql, _ in conn_logout.executed_queries
    )

    # Logout with caller's own refresh token scopes family revocation with AND user_id = %s
    conn_logout2 = FakePGConnection()
    _patch_fake_db(monkeypatch, conn_logout2)
    conn_logout2.add_handler(
        "SELECT family_id FROM refresh_tokens WHERE token_hash = %s AND user_id = %s",
        rows=[(family_id,)],
    )
    await revoke_user_sessions(user_id, raw_refresh)
    assert any(
        "where family_id = %s and user_id = %s" in sql.lower()
        for sql, _ in conn_logout2.executed_queries
    )


# ---------------------------------------------------------------------------
# TDD Vertical Slice 4:
# test_require_admin_checks_is_admin_flag_not_role_string
# ---------------------------------------------------------------------------
def test_require_admin_checks_is_admin_flag_not_role_string():
    from fastapi import HTTPException
    from src.backend.app.routes.auth import require_admin
    from src.backend.app.services.rbac import CurrentUser

    for role_name in ("Partner", "Admin", "Owner", "partner", "owner"):
        non_admin = CurrentUser(
            id="00000000-0000-0000-0000-000000000099",
            email="partner_no_flag@docusage.ai",
            org_id="11111111-1111-1111-1111-111111111111",
            role=role_name,
            priority=90,
            is_admin=False,
        )
        with pytest.raises(HTTPException) as exc:
            require_admin(non_admin)
        assert exc.value.status_code == 403

    real_admin = CurrentUser(
        id="00000000-0000-0000-0000-000000000001",
        email="admin@docusage.ai",
        org_id="11111111-1111-1111-1111-111111111111",
        role="Associate",
        priority=40,
        is_admin=True,
    )
    assert require_admin(real_admin) is real_admin


# ---------------------------------------------------------------------------
# Profile, Sessions & Route Error-Hygiene Tests (Offline)
# ---------------------------------------------------------------------------
@pytest.mark.anyio
async def test_user_profile_and_session_management_offline(monkeypatch):
    conn = FakePGConnection()
    _patch_fake_db(monkeypatch, conn)

    user_id = str(uuid.uuid4())
    org_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    # Profile with NULL optional fields must NOT fabricate bar numbers or fake telemetry
    conn.add_handler(
        "FROM users u",
        rows=[(
            user_id,
            "counsel@docusage.ai",
            "Eleanor Vance",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            now,
            org_id,
            "Vance LLP",
            "Partner",
            90,
            True,
        )],
    )
    conn.add_handler("SELECT COUNT(*)", rows=[(0,)])

    profile = await fetch_user_full_profile(user_id)
    assert profile["jurisdictions"] == []
    assert profile["phone"] == ""
    assert profile["title"] == ""
    assert profile["active_sessions_count"] == 0
    assert not any("alter table" in sql.lower() for sql, _ in conn.executed_queries)

    # Unsafe avatar_url rejected
    with pytest.raises(ValueError, match="avatar_url"):
        await save_user_profile(user_id, {"avatar_url": "javascript:alert(1)"})
    with pytest.raises(ValueError, match="avatar_url"):
        await save_user_profile(user_id, {"avatar_url": "data:text/html,<script>alert(1)</script>"})

    # Safe avatar_url accepted
    await save_user_profile(user_id, {"avatar_url": "https://cdn.docusage.ai/avatar.png"})

    # list_user_sessions returns [] when no rows (no fabricated "current-session-0")
    conn.add_handler("FROM refresh_tokens", rows=[])
    assert await list_user_sessions(user_id) == []

    # revoke_single_session rejects non-UUID session_id with ValueError
    with pytest.raises(ValueError, match="session_id"):
        await revoke_single_session(user_id, "current-session-0")


def test_routes_do_not_leak_raw_exception_details_on_500(monkeypatch):
    from fastapi import FastAPI
    from src.backend.app.routes.auth import get_current_user, router as auth_router
    from src.backend.app.services.rbac import CurrentUser

    app = FastAPI()
    app.include_router(auth_router, prefix="/api/auth")
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        id=str(uuid.uuid4()),
        email="user@docusage.ai",
        org_id=str(uuid.uuid4()),
        role="Associate",
        priority=40,
        is_admin=False,
    )
    client = TestClient(app)

    async def boom(*args, **kwargs):
        raise RuntimeError("psycopg2 internal secret dsn=postgres://admin:pw@db")

    monkeypatch.setattr("src.backend.app.routes.auth.list_user_sessions", boom)
    resp = client.get("/api/auth/sessions")
    assert resp.status_code == 500
    assert "psycopg2" not in resp.text
    assert "postgres://" not in resp.text
