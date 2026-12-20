import asyncio
import base64
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from jwt import PyJWKClientError
from pydantic import SecretStr

import src.backend.app.config as config_mod
import src.backend.app.utils.jwt as jwt_mod
from src.backend.app.main import app
from src.backend.app.routes.auth import get_current_user, require_admin
from src.backend.app.services.auth import (
    fetch_user_full_profile,
    handle_clerk_webhook,
    resolve_or_provision_clerk_user,
    save_user_profile,
)
from src.backend.app.services.orgs import (
    accept_invitation_by_token,
    create_org_invitation,
    create_organization,
    list_user_workspaces,
)
from src.backend.app.services.rbac import CurrentUser, check_contract_access
from src.backend.app.utils.jwt import ClerkTokenError, verify_clerk_token
from tests.clerk_helpers import TEST_CLERK_AZP, TEST_CLERK_ISSUER, configure_clerk_jwks_mock, mint_clerk_token
from tests.fakes import FakeDBPool, FakePGConnection


def _patch_fake_db(monkeypatch, conn: FakePGConnection) -> FakeDBPool:
    pool = FakeDBPool(conn)
    monkeypatch.setattr("src.backend.app.services.auth.get_db_connection", pool.getconn)
    monkeypatch.setattr("src.backend.app.services.auth.release_db_connection", pool.putconn)
    monkeypatch.setattr("src.backend.app.services.orgs.get_db_connection", pool.getconn)
    monkeypatch.setattr("src.backend.app.services.orgs.release_db_connection", pool.putconn)
    monkeypatch.setattr("src.backend.app.routes.auth.get_db_connection", pool.getconn, raising=False)
    monkeypatch.setattr("src.backend.app.routes.auth.release_db_connection", pool.putconn, raising=False)
    return pool


# ----------------------------------------------------------------------
# 1. Fail-Closed Clerk RS256 JWKS Token Verification
# ----------------------------------------------------------------------

def test_clerk_token_verification_valid_and_fail_closed(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)
    token = mint_clerk_token(sub="user_2abc", email="alice@example.com")
    payload = verify_clerk_token(token)
    assert payload["sub"] == "user_2abc"
    assert payload["iss"] == TEST_CLERK_ISSUER
    assert payload["azp"] == TEST_CLERK_AZP

    # Expired token -> fail closed
    expired = mint_clerk_token(sub="user_2abc", expires_delta=timedelta(minutes=-5))
    with pytest.raises(ClerkTokenError):
        verify_clerk_token(expired)

    # Wrong issuer -> fail closed
    wrong_iss = mint_clerk_token(sub="user_2abc", issuer="https://evil.clerk.dev")
    with pytest.raises(ClerkTokenError):
        verify_clerk_token(wrong_iss)

    # Wrong azp -> fail closed
    wrong_azp = mint_clerk_token(sub="user_2abc", azp="https://evil-app.com")
    with pytest.raises(ClerkTokenError):
        verify_clerk_token(wrong_azp)

    # Wrong signature key -> fail closed
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    bad_sig = mint_clerk_token(sub="user_2abc", private_key=other_key)
    with pytest.raises(ClerkTokenError):
        verify_clerk_token(bad_sig)

    # HS256 algorithm confusion -> fail closed
    hs_token = pyjwt.encode(
        {
            "sub": "user_2abc",
            "iss": TEST_CLERK_ISSUER,
            "azp": TEST_CLERK_AZP,
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        "shared-secret",
        algorithm="HS256",
    )
    with pytest.raises(ClerkTokenError):
        verify_clerk_token(hs_token)


def test_clerk_token_fails_closed_when_jwks_unreachable_or_unconfigured(monkeypatch):
    # Unconfigured issuer -> fail closed
    monkeypatch.setattr(config_mod.settings, "clerk_issuer", "")
    monkeypatch.setattr(config_mod.settings, "clerk_jwks_url", "")
    jwt_mod.reset_jwks_client_cache()
    with pytest.raises(ClerkTokenError):
        verify_clerk_token("any.token.here")

    # Unreachable JWKS -> fail closed
    monkeypatch.setattr(config_mod.settings, "clerk_issuer", TEST_CLERK_ISSUER)
    monkeypatch.setattr(config_mod.settings, "clerk_jwks_url", f"{TEST_CLERK_ISSUER}/.well-known/jwks.json")

    class _BrokenJWKClient:
        def __init__(self, *args, **kwargs):
            pass

        def get_signing_key_from_jwt(self, token: str):
            raise PyJWKClientError("Connection refused")

    monkeypatch.setattr(jwt_mod, "PyJWKClient", _BrokenJWKClient)
    token = mint_clerk_token(sub="user_2abc")
    with pytest.raises(ClerkTokenError):
        verify_clerk_token(token)


def test_unauthenticated_and_non_admin_rejection_in_auth_seam(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_current_user(authorization=None, x_org_id=None))
    assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as exc2:
        asyncio.run(get_current_user(authorization="Bearer invalid.jwt.token", x_org_id=None))
    assert exc2.value.status_code == 401

    non_admin = CurrentUser(
        id=str(uuid.uuid4()),
        email="solo@example.com",
        name="Solo",
        org_id=str(uuid.uuid4()),
        role="Associate",
        priority=40,
        is_admin=False,
    )
    with pytest.raises(HTTPException) as exc3:
        require_admin(non_admin)
    assert exc3.value.status_code == 403


# ----------------------------------------------------------------------
# 2. Idempotent JIT Provisioning & Personal Workspace
# ----------------------------------------------------------------------

def test_jit_provisioning_creates_personal_workspace_and_is_idempotent(monkeypatch):
    state = {"users": {}, "orgs": {}, "roles": {}, "members": []}
    conn = FakePGConnection()

    def _select_user_by_clerk(_sql, params):
        clerk_id = params[0]
        for u in state["users"].values():
            if u["clerk_id"] == clerk_id:
                return [(u["id"], u["email"], u["name"], u["is_active"])]
        return []

    def _select_user_by_email(_sql, params):
        email = params[0]
        for u in state["users"].values():
            if u["email"].lower() == email and u["clerk_id"] is None:
                return [(u["id"], u["email"], u["name"], u["is_active"])]
        return []

    def _insert_user(_sql, params):
        uid, clerk_id, email, name = params
        if clerk_id not in [u["clerk_id"] for u in state["users"].values()]:
            state["users"][uid] = {"id": uid, "clerk_id": clerk_id, "email": email, "name": name, "is_active": True}
        return []

    def _check_membership(_sql, params):
        uid = params[0]
        return [(1,)] if any(m["user_id"] == uid for m in state["members"]) else []

    def _insert_org(_sql, params):
        name, slug, owner_id = params
        for oid, o in state["orgs"].items():
            if o["slug"] == slug:
                o["name"] = name
                return [(oid,)]
        oid = str(uuid.uuid4())
        state["orgs"][oid] = {"id": oid, "name": name, "slug": slug, "owner_id": owner_id, "is_personal": True}
        return [(oid,)]

    def _insert_role(_sql, params):
        org_id = params[0]
        key = (org_id, "Owner")
        if key not in state["roles"]:
            state["roles"][key] = {"id": len(state["roles"]) + 1, "org_id": org_id, "role_name": "Owner", "priority": 100, "is_admin": True}
        return [(state["roles"][key]["id"],)]

    def _insert_member(_sql, params):
        org_id, uid, role_id = params
        if not any(m["org_id"] == org_id and m["user_id"] == uid for m in state["members"]):
            state["members"].append({"org_id": org_id, "user_id": uid, "role_id": role_id})
        return []

    def _resolve_membership(_sql, params):
        uid = params[0]
        for m in state["members"]:
            if m["user_id"] == uid:
                o = state["orgs"][m["org_id"]]
                r = next(rv for rv in state["roles"].values() if rv["id"] == m["role_id"])
                return [(o["id"], r["role_name"], r["priority"], r["is_admin"], o["is_personal"])]
        return []

    conn.add_handler("FROM users WHERE clerk_id = %s", handler=_select_user_by_clerk)
    conn.add_handler("FROM users WHERE LOWER(email) = %s", handler=_select_user_by_email)
    conn.add_handler("INSERT INTO users", handler=_insert_user)
    conn.add_handler("SELECT 1 FROM organization_members", handler=_check_membership)
    conn.add_handler("INSERT INTO organizations", handler=_insert_org)
    conn.add_handler("INSERT INTO organization_roles", handler=_insert_role)
    conn.add_handler("INSERT INTO organization_members", handler=_insert_member)
    conn.add_handler("INSERT INTO policies", rows=[])
    conn.add_handler("FROM organization_members m", handler=_resolve_membership)
    _patch_fake_db(monkeypatch, conn)

    # First sign-in creates user only, with no seeded organization or policies
    u1 = asyncio.run(resolve_or_provision_clerk_user("user_new_1", email="fresh@example.com", name="Fresh User"))
    assert u1.email == "fresh@example.com"
    assert u1.org_id == ""
    assert u1.role == ""
    assert u1.is_personal_workspace is False
    assert u1.is_admin is False
    assert u1.priority == 0
    assert len(state["orgs"]) == 0
    assert len(state["members"]) == 0

    # Second sign-in reuses the exact same user (idempotent)
    u2 = asyncio.run(resolve_or_provision_clerk_user("user_new_1", email="fresh@example.com", name="Fresh User"))
    assert u2.id == u1.id
    assert u2.org_id == ""
    assert len(state["orgs"]) == 0
    assert len(state["members"]) == 0


def test_forged_or_foreign_x_org_id_fails_closed(monkeypatch):
    uid = str(uuid.uuid4())
    personal_org = str(uuid.uuid4())
    foreign_org = str(uuid.uuid4())

    conn = FakePGConnection()
    conn.add_handler("FROM users WHERE clerk_id = %s", rows=[(uid, "alice@example.com", "Alice", True)])
    conn.add_handler("SELECT 1 FROM organization_members", rows=[(1,)])
    conn.add_handler("AND m.org_id = %s", rows=[])
    _patch_fake_db(monkeypatch, conn)

    with pytest.raises(PermissionError, match="not a member"):
        asyncio.run(
            resolve_or_provision_clerk_user(
                "user_alice",
                email="alice@example.com",
                active_org_id=foreign_org,
            )
        )


def test_clerk_webhook_user_deleted_soft_deactivates(monkeypatch):
    secret_raw = base64.b64encode(b"test-webhook-secret-key-bytes-12").decode("utf-8")
    monkeypatch.setattr(config_mod.settings, "clerk_webhook_secret", SecretStr(f"whsec_{secret_raw}"))

    conn = FakePGConnection()
    _patch_fake_db(monkeypatch, conn)

    payload = json.dumps({"type": "user.deleted", "data": {"id": "user_del_1"}}).encode("utf-8")
    ts = str(int(time.time()))
    svix_id = "msg_123"
    signed = f"{svix_id}.{ts}.{payload.decode('utf-8')}".encode("utf-8")
    sig = base64.b64encode(hmac.new(base64.b64decode(secret_raw), signed, hashlib.sha256).digest()).decode("utf-8")

    res = asyncio.run(
        handle_clerk_webhook(
            payload,
            {"svix-id": svix_id, "svix-timestamp": ts, "svix-signature": f"v1,{sig}"},
        )
    )
    assert res["status"] == "ok"
    assert any("UPDATE users SET is_active = FALSE" in q[0] for q in conn.executed_queries)

    # Invalid signature fails closed
    with pytest.raises(PermissionError):
        asyncio.run(
            handle_clerk_webhook(
                payload,
                {"svix-id": svix_id, "svix-timestamp": ts, "svix-signature": "v1,bad"},
            )
        )


# ----------------------------------------------------------------------
# 3. Cross-Workspace Isolation (Stranger Cannot Reach Another Workspace's Contract)
# ----------------------------------------------------------------------

def test_stranger_cannot_access_contract_in_another_workspace(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)
    workspace_a = str(uuid.uuid4())
    workspace_b = str(uuid.uuid4())
    contract_in_b = str(uuid.uuid4())
    stranger_id = str(uuid.uuid4())

    async def _resolve_stranger(clerk_id: str, email=None, name=None, active_org_id=None):
        return CurrentUser(
            id=stranger_id,
            email="stranger@example.com",
            name="Stranger",
            org_id=workspace_a,
            role="Owner",
            priority=100,
            is_admin=True,
            is_personal_workspace=True,
        )

    monkeypatch.setattr("src.backend.app.routes.auth.resolve_or_provision_clerk_user", _resolve_stranger)

    conn = FakePGConnection()
    conn.add_handler(
        "SELECT id, org_id, created_by_user_id, access_scope FROM contracts WHERE id = %s",
        rows=[(contract_in_b, workspace_b, str(uuid.uuid4()), "seniority")],
    )
    monkeypatch.setattr("src.backend.app.services.rbac.get_db_connection", lambda: conn)
    monkeypatch.setattr("src.backend.app.services.rbac.release_db_connection", lambda c: None)

    client = TestClient(app)
    token = mint_clerk_token(sub="clerk_stranger", email="stranger@example.com")
    resp = client.get(
        f"/contracts/{contract_in_b}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


# ----------------------------------------------------------------------
# 4. Profile & Legacy Endpoint Removal
# ----------------------------------------------------------------------

def test_legacy_otp_and_refresh_endpoints_are_removed(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)
    client = TestClient(app)
    assert client.post("/auth/otp/request", json={"email": "a@b.com"}).status_code == 404
    assert client.post("/auth/otp/verify", json={"email": "a@b.com", "code": "123456"}).status_code == 404
    assert client.post("/auth/refresh", json={"refresh_token": "x"}).status_code == 404
    assert client.get("/auth/sessions").status_code == 404


def test_user_profile_fetch_and_update_offline(monkeypatch):
    user_id = str(uuid.uuid4())
    org_id = str(uuid.uuid4())
    conn = FakePGConnection()
    conn.add_handler(
        "FROM users u",
        rows=[
            (
                user_id,
                "owner@example.com",
                "Owner Name",
                "Counsel",
                "Legal",
                "",
                "",
                ["US-NY"],
                "UTC",
                {"risk_tolerance": "strict"},
                None,
                datetime.now(timezone.utc),
                org_id,
                "Owner's Workspace",
                "Owner",
                100,
                True,
                True,
            )
        ],
    )
    _patch_fake_db(monkeypatch, conn)

    profile = asyncio.run(fetch_user_full_profile(user_id, org_id=org_id))
    assert profile["email"] == "owner@example.com"
    assert profile["is_personal_workspace"] is True

    updated = asyncio.run(save_user_profile(user_id, {"title": "General Counsel"}, org_id=org_id))
    assert updated["id"] == user_id
    assert any("UPDATE users SET title = %s WHERE id = %s" in q[0] for q in conn.executed_queries)


def test_qa_auth_bypass_rejected_by_default_and_in_production(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)
    client = TestClient(app)

    # 1. Unset (default) -> 401
    monkeypatch.delenv("QA_AUTH_BYPASS", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setattr(config_mod.settings, "qa_auth_bypass", False)
    monkeypatch.setattr(config_mod.settings, "environment", "development")

    resp = client.get("/auth/me", headers={"Authorization": "Bearer qa-bypass-token"})
    assert resp.status_code == 401

    # 2. Explicitly 0 -> 401
    monkeypatch.setenv("QA_AUTH_BYPASS", "0")
    resp = client.get("/auth/me", headers={"Authorization": "Bearer qa-bypass-token"})
    assert resp.status_code == 401

    # 3. QA_AUTH_BYPASS=1 but ENVIRONMENT=production -> 401 (must never bypass in production)
    monkeypatch.setenv("QA_AUTH_BYPASS", "1")
    monkeypatch.setenv("ENVIRONMENT", "production")
    resp = client.get("/auth/me", headers={"Authorization": "Bearer qa-bypass-token"})
    assert resp.status_code == 401

    # 4. QA_AUTH_BYPASS=1 and ENVIRONMENT=development -> resolves empty QA user (no seeded org/policies)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DOCUSAGE_ENV", "test")
    qa_user = CurrentUser(
        id=str(uuid.uuid4()),
        email="qa-admin@docusage.local",
        name="QA Admin",
        org_id="",
        role="",
        priority=0,
        is_admin=False,
        is_personal_workspace=False,
    )
    called_with = {}

    async def _fake_resolve(**kwargs):
        called_with.update(kwargs)
        return qa_user

    monkeypatch.setattr("src.backend.app.routes.auth.resolve_or_provision_clerk_user", _fake_resolve)
    resp = client.get("/auth/me", headers={"Authorization": "Bearer qa-bypass-token"})
    assert resp.status_code == 200
    body = resp.json()["user"]
    assert body["email"] == "qa-admin@docusage.local"
    assert body["org_id"] == ""
    assert body["is_admin"] is False
    assert body["role"] == ""
    assert called_with["clerk_id"] == "qa-bypass-admin"


def test_create_organization_does_not_seed_policies(monkeypatch):
    uid = str(uuid.uuid4())
    conn = FakePGConnection()
    conn.add_handler(
        "INSERT INTO organizations",
        handler=lambda _sql, params: [(params[0], params[1], params[2], False)],
    )
    conn.add_handler("INSERT INTO organization_roles", rows=[(1,)])
    conn.add_handler("INSERT INTO organization_members", rows=[])
    _patch_fake_db(monkeypatch, conn)

    org = asyncio.run(create_organization(uid, name="Acme Legal"))
    assert org["name"] == "Acme Legal"
    assert not any("INSERT INTO policies" in q[0] for q in conn.executed_queries)
