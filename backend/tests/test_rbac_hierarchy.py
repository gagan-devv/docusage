import uuid
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient

import src.backend.app.utils.db as db_module
from src.backend.app.main import app
from src.backend.app.services.contracts import save_contract
from src.backend.app.services.rbac import (
    CurrentUser,
    check_contract_access,
    grant_contract_access,
    update_org_role,
)
from tests.clerk_helpers import configure_clerk_jwks_mock, mint_clerk_token
from tests.fakes import FakeDBPool

client = TestClient(app)

ORG_ID = "11111111-1111-1111-1111-111111111111"
OTHER_ORG_ID = "22222222-2222-2222-2222-222222222222"

ADMIN_USER_ID = "00000000-0000-0000-0000-000000000001"
SENIOR_USER_ID = "00000000-0000-0000-0000-000000000002"
JUNIOR_USER_ID = "00000000-0000-0000-0000-000000000004"
OTHER_ORG_USER_ID = "00000000-0000-0000-0000-000000000009"
MISSING_MEMBER_CREATOR_ID = "00000000-0000-0000-0000-000000000099"


def _build_rbac_fake_pool() -> tuple[FakeDBPool, dict]:
    now = datetime.now(timezone.utc)
    state = {
        "contracts": {},
        "grants": {},  # (contract_id, user_id) -> dict
        "roles": {
            1: {"id": 1, "org_id": ORG_ID, "role_name": "Partner", "priority": 90, "description": "Admin", "is_admin": True, "created_at": now},
            2: {"id": 2, "org_id": ORG_ID, "role_name": "Senior Counsel", "priority": 70, "description": "Senior", "is_admin": False, "created_at": now},
            3: {"id": 3, "org_id": ORG_ID, "role_name": "Junior Analyst", "priority": 20, "description": "Junior", "is_admin": False, "created_at": now},
            4: {"id": 4, "org_id": OTHER_ORG_ID, "role_name": "Other Partner", "priority": 95, "description": "Other", "is_admin": True, "created_at": now},
        },
        "members": {
            (ORG_ID, ADMIN_USER_ID): {"id": 1, "org_id": ORG_ID, "user_id": ADMIN_USER_ID, "role_id": 1, "custom_priority_override": None, "joined_at": now},
            (ORG_ID, SENIOR_USER_ID): {"id": 2, "org_id": ORG_ID, "user_id": SENIOR_USER_ID, "role_id": 2, "custom_priority_override": None, "joined_at": now},
            (ORG_ID, JUNIOR_USER_ID): {"id": 3, "org_id": ORG_ID, "user_id": JUNIOR_USER_ID, "role_id": 3, "custom_priority_override": None, "joined_at": now},
            (OTHER_ORG_ID, OTHER_ORG_USER_ID): {"id": 4, "org_id": OTHER_ORG_ID, "user_id": OTHER_ORG_USER_ID, "role_id": 4, "custom_priority_override": None, "joined_at": now},
        },
        "users": {
            ADMIN_USER_ID: {"id": ADMIN_USER_ID, "name": "Admin User", "email": "admin@docusage.ai"},
            SENIOR_USER_ID: {"id": SENIOR_USER_ID, "name": "Senior User", "email": "senior@docusage.ai"},
            JUNIOR_USER_ID: {"id": JUNIOR_USER_ID, "name": "Junior User", "email": "junior@docusage.ai"},
            OTHER_ORG_USER_ID: {"id": OTHER_ORG_USER_ID, "name": "Other User", "email": "other@other.ai"},
        },
        "grant_seq": 1,
    }

    pool = FakeDBPool()

    def _effective_priority(user_id: str, org_id: str | None = None) -> int | None:
        for (m_org, m_uid), m in state["members"].items():
            if m_uid == user_id and (org_id is None or m_org == org_id):
                if m["custom_priority_override"] is not None:
                    return m["custom_priority_override"]
                return state["roles"][m["role_id"]]["priority"]
        return None

    def handle_insert_contract(sql: str, params: tuple):
        if "INSERT INTO contracts" not in sql:
            return None
        if len(params) == 9:
            cid, name, file_path, metadata, org_id, creator_id, access_scope, ing_status, task_id = params
        elif len(params) == 8:
            cid = str(uuid.uuid4())
            name, file_path, metadata, org_id, creator_id, access_scope, ing_status, task_id = params
        elif len(params) == 7:
            cid, name, file_path, metadata, org_id, creator_id, access_scope = params
            ing_status, task_id = "pending", None
        else:
            cid = str(uuid.uuid4())
            name, file_path, metadata, org_id, creator_id, access_scope = params
            ing_status, task_id = "pending", None
        created_at = datetime.now(timezone.utc)
        state["contracts"][str(cid)] = {
            "id": str(cid),
            "name": name,
            "file_path": file_path,
            "metadata": metadata,
            "org_id": org_id,
            "created_by_user_id": creator_id,
            "access_scope": access_scope,
            "created_at": created_at,
            "ingestion_status": ing_status,
            "task_id": task_id,
        }
        return [(str(cid), name, file_path, metadata, created_at, ing_status, task_id)]

    def handle_select_contract(sql: str, params: tuple):
        if "FROM contracts WHERE id = %s" in sql:
            cid = str(params[0])
            c = state["contracts"].get(cid)
            if not c:
                return []
            if "created_by_user_id, access_scope" in sql:
                return [(c["id"], c["org_id"], c["created_by_user_id"], c["access_scope"])]
            if "SELECT org_id FROM contracts" in sql:
                return [(c["org_id"],)]
            return [(c["id"], c["name"], c["file_path"], c["metadata"], c["created_at"], c["ingestion_status"], c["task_id"])]
        if "FROM contracts" in sql and "created_at DESC" in sql:
            # Handle list_contracts
            rows = []
            for c in state["contracts"].values():
                if "c.org_id = %s" in sql:
                    org_id = str(params[0])
                    uid = str(params[1])
                    if c["org_id"] != org_id:
                        continue
                    uid_prio = _effective_priority(uid) or 0
                    creator_prio = _effective_priority(c["created_by_user_id"]) if c["created_by_user_id"] else 0
                    creator_prio = creator_prio or 0
                    grant = state["grants"].get((c["id"], uid))
                    has_grant = grant is not None and (
                        grant["expires_at"] is None
                        or (
                            grant["expires_at"].replace(tzinfo=timezone.utc)
                            if grant["expires_at"].tzinfo is None
                            else grant["expires_at"]
                        )
                        > datetime.now(timezone.utc)
                    )
                    if (
                        c["created_by_user_id"] == uid
                        or c["access_scope"] == "org_wide"
                        or has_grant
                        or uid_prio > creator_prio
                    ):
                        rows.append((c["id"], c["name"], c["file_path"], c["metadata"], c["created_at"], c["ingestion_status"], c["task_id"]))
                elif "WHERE org_id = %s" in sql:
                    if c["org_id"] == str(params[0]):
                        rows.append((c["id"], c["name"], c["file_path"], c["metadata"], c["created_at"], c["ingestion_status"], c["task_id"]))
                else:
                    rows.append((c["id"], c["name"], c["file_path"], c["metadata"], c["created_at"], c["ingestion_status"], c["task_id"]))
            return rows
        return None

    def handle_grants(sql: str, params: tuple):
        if "DELETE FROM contract_access_grants" in sql:
            key = (str(params[0]), str(params[1]))
            if key in state["grants"]:
                del state["grants"][key]
                return {"rows": [], "rowcount": 1}
            return {"rows": [], "rowcount": 0}
        if "FROM contract_access_grants" in sql and "WHERE contract_id = %s AND user_id = %s" in sql:
            g = state["grants"].get((str(params[0]), str(params[1])))
            return [(g["id"], g["permission_level"], g["expires_at"])] if g else []
        if "INSERT INTO contract_access_grants" in sql:
            cid, uid, granted_by_id, perm, expires_at = params
            gid = state["grants"].get((str(cid), str(uid)), {}).get("id")
            if gid is None:
                gid = state["grant_seq"]
                state["grant_seq"] += 1
            granted_at = datetime.now(timezone.utc)
            state["grants"][(str(cid), str(uid))] = {
                "id": gid,
                "contract_id": str(cid),
                "user_id": str(uid),
                "granted_by_user_id": str(granted_by_id),
                "permission_level": perm,
                "expires_at": expires_at,
                "granted_at": granted_at,
            }
            return [(gid, str(cid), str(uid), perm, expires_at, granted_at)]
        if "FROM contract_access_grants g" in sql:
            cid = str(params[0])
            rows = []
            for (g_cid, g_uid), g in state["grants"].items():
                if g_cid == cid:
                    u = state["users"].get(g_uid, {"name": "User", "email": "u@docusage.ai"})
                    rows.append((g["id"], g_cid, g_uid, u["name"], u["email"], g["permission_level"], g["expires_at"], g["granted_at"]))
            return rows
        return None

    def handle_roles_and_members(sql: str, params: tuple):
        if "SELECT COALESCE(m.custom_priority_override, r.priority)" in sql:
            uid = str(params[0]) if "WHERE m.user_id = %s AND m.org_id = %s" in sql else str(params[-1])
            prio = _effective_priority(uid)
            return [(prio,)] if prio is not None else []
        if "SELECT 1 FROM organization_members WHERE org_id = %s AND user_id = %s" in sql:
            org_id, uid = str(params[0]), str(params[1])
            return [(1,)] if (org_id, uid) in state["members"] else []
        if "SELECT id FROM organization_roles WHERE id = %s AND org_id = %s" in sql:
            role_id, org_id = params[0], str(params[1])
            r = state["roles"].get(role_id)
            return [(r["id"],)] if r and r["org_id"] == org_id else []
        if "FROM organization_roles" in sql and "WHERE org_id = %s" in sql:
            org_id = str(params[0])
            roles = [r for r in state["roles"].values() if r["org_id"] == org_id]
            roles.sort(key=lambda r: r["priority"], reverse=True)
            return [(r["id"], r["role_name"], r["priority"], r["description"], r["is_admin"], r["created_at"]) for r in roles]
        if "UPDATE organization_roles" in sql:
            priority, description, role_id = params[0], params[1], params[2]
            org_id = str(params[3]) if len(params) > 3 else None
            r = state["roles"].get(role_id)
            if not r or (org_id is not None and r["org_id"] != org_id):
                return []
            r["priority"] = priority
            if description is not None:
                r["description"] = description
            return [(r["id"], r["org_id"], r["role_name"], r["priority"], r["description"], r["is_admin"])]
        if "FROM organization_members m" in sql and "JOIN users u" in sql:
            org_id = str(params[0])
            rows = []
            for (m_org, m_uid), m in state["members"].items():
                if m_org == org_id:
                    u = state["users"][m_uid]
                    r = state["roles"][m["role_id"]]
                    eff = m["custom_priority_override"] if m["custom_priority_override"] is not None else r["priority"]
                    rows.append((u["id"], u["name"], u["email"], r["id"], r["role_name"], eff, m["custom_priority_override"], r["is_admin"], m["joined_at"]))
            rows.sort(key=lambda row: row[5], reverse=True)
            return rows
        if "UPDATE organization_members" in sql:
            role_id, override, org_id, uid = params
            m = state["members"].get((str(org_id), str(uid)))
            if not m:
                return []
            m["role_id"] = role_id
            m["custom_priority_override"] = override
            return [(m["id"], m["org_id"], m["user_id"], m["role_id"], m["custom_priority_override"])]
        return None

    def handle_users(sql: str, params: tuple):
        if "SELECT is_active FROM users WHERE id = %s" in sql:
            uid = str(params[0])
            u = state["users"].get(uid)
            return [(True,)] if u else []
        return None

    pool.add_handler("INSERT INTO contracts", handler=handle_insert_contract)
    pool.add_handler("contract_access_grants", handler=handle_grants)
    pool.add_handler("organization_", handler=handle_roles_and_members)
    pool.add_handler("FROM contracts", handler=handle_select_contract)
    pool.add_handler("FROM users WHERE id = %s", handler=handle_users)
    return pool, state


@pytest.fixture
def rbac_db(monkeypatch):
    configure_clerk_jwks_mock(monkeypatch)
    pool, state = _build_rbac_fake_pool()
    monkeypatch.setattr(db_module, "connection_pool", pool)
    monkeypatch.setattr(db_module, "register_vector", lambda _conn: None)

    async def _fake_resolve(clerk_id: str, email=None, name=None, active_org_id=None):
        mapping = {
            "clerk_admin": CurrentUser(id=ADMIN_USER_ID, email="admin@example.com", name="Admin", org_id=ORG_ID, role="Partner", priority=90, is_admin=True),
            "clerk_senior": CurrentUser(id=SENIOR_USER_ID, email="senior@example.com", name="Senior", org_id=ORG_ID, role="Senior Counsel", priority=70, is_admin=False),
            "clerk_junior": CurrentUser(id=JUNIOR_USER_ID, email="junior@example.com", name="Junior", org_id=ORG_ID, role="Junior Analyst", priority=20, is_admin=False),
        }
        return mapping[clerk_id]

    monkeypatch.setattr("src.backend.app.routes.auth.resolve_or_provision_clerk_user", _fake_resolve)
    return pool, state


@pytest.fixture
def senior_token():
    return mint_clerk_token(sub="clerk_senior", email="senior@example.com")


@pytest.fixture
def junior_token():
    return mint_clerk_token(sub="clerk_junior", email="junior@example.com")


@pytest.fixture
def admin_token():
    return mint_clerk_token(sub="clerk_admin", email="admin@example.com")


@pytest.mark.anyio
async def test_hierarchical_seniority_and_grant_override_lifecycle(rbac_db, senior_token, junior_token, admin_token):
    # 1. Senior creates a confidential contract
    senior_contract = await save_contract(
        name="Senior_Exclusive_Deal.pdf",
        file_path="data/contracts/senior_deal.pdf",
        metadata={"category": "M&A"},
        org_id=ORG_ID,
        created_by_user_id=SENIOR_USER_ID,
        access_scope="seniority",
    )
    contract_id = senior_contract.id

    # 2. Junior creates a junior contract
    junior_contract = await save_contract(
        name="Junior_Research_Agreement.pdf",
        file_path="data/contracts/junior_research.pdf",
        metadata={"category": "Research"},
        org_id=ORG_ID,
        created_by_user_id=JUNIOR_USER_ID,
        access_scope="seniority",
    )

    # 3. Top-Down Visibility: Senior can view Junior's contract
    resp_senior_sees_junior = client.get(
        f"/contracts/{junior_contract.id}",
        headers={"Authorization": f"Bearer {senior_token}"},
    )
    assert resp_senior_sees_junior.status_code == 200

    # 4. Bottom-Up Restriction: Junior CANNOT view Senior's contract (403 Forbidden)
    resp_junior_forbidden = client.get(
        f"/contracts/{contract_id}",
        headers={"Authorization": f"Bearer {junior_token}"},
    )
    assert resp_junior_forbidden.status_code == 403
    assert "Insufficient seniority priority" in resp_junior_forbidden.json()["detail"]

    # 5. Bottom-Up Filtering: Senior contract is omitted from Junior's list
    resp_junior_list = client.get(
        "/contracts/",
        headers={"Authorization": f"Bearer {junior_token}"},
    )
    assert resp_junior_list.status_code == 200
    junior_visible_ids = [c["id"] for c in resp_junior_list.json()]
    assert junior_contract.id in junior_visible_ids
    assert contract_id not in junior_visible_ids

    # 6. Specific Delegation: Senior grants explicit access to Junior
    grant_resp = client.post(
        f"/admin/contracts/{contract_id}/grants",
        headers={"Authorization": f"Bearer {senior_token}"},
        json={"target_user_id": JUNIOR_USER_ID, "permission_level": "view"},
    )
    assert grant_resp.status_code == 200

    # 7. Junior can now view Senior's contract through the explicit grant!
    resp_junior_now_allowed = client.get(
        f"/contracts/{contract_id}",
        headers={"Authorization": f"Bearer {junior_token}"},
    )
    assert resp_junior_now_allowed.status_code == 200
    assert resp_junior_now_allowed.json()["id"] == contract_id

    # 8. Revocation: Senior revokes grant
    revoke_resp = client.delete(
        f"/admin/contracts/{contract_id}/grants/{JUNIOR_USER_ID}",
        headers={"Authorization": f"Bearer {senior_token}"},
    )
    assert revoke_resp.status_code == 200

    # 9. Junior is immediately blocked again (403 Forbidden)
    resp_junior_blocked_again = client.get(
        f"/contracts/{contract_id}",
        headers={"Authorization": f"Bearer {junior_token}"},
    )
    assert resp_junior_blocked_again.status_code == 403

    # 10. Admin Universal Access: Admin can always view regardless of seniority
    resp_admin = client.get(
        f"/contracts/{contract_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp_admin.status_code == 200


@pytest.mark.anyio
async def test_rbac_fails_closed_on_null_org_null_creator_missing_creator_and_expired_grants(rbac_db):
    _, state = rbac_db
    admin_user = CurrentUser(
        id=ADMIN_USER_ID, email="admin@docusage.ai", org_id=ORG_ID, role="Partner", priority=90, is_admin=True
    )
    senior_user = CurrentUser(
        id=SENIOR_USER_ID, email="senior@docusage.ai", org_id=ORG_ID, role="Senior Counsel", priority=70, is_admin=False
    )
    junior_user = CurrentUser(
        id=JUNIOR_USER_ID, email="junior@docusage.ai", org_id=ORG_ID, role="Junior Analyst", priority=20, is_admin=False
    )

    # 1. Null contract org_id must fail closed even for admin
    null_org_cid = str(uuid.uuid4())
    state["contracts"][null_org_cid] = {
        "id": null_org_cid,
        "name": "Orphan.pdf",
        "file_path": "p",
        "metadata": {},
        "org_id": None,
        "created_by_user_id": SENIOR_USER_ID,
        "access_scope": "seniority",
        "created_at": datetime.now(timezone.utc),
    }
    assert await check_contract_access(admin_user, null_org_cid) is False
    assert await check_contract_access(senior_user, null_org_cid) is False

    # 2. Empty user.org_id must fail closed even for admin
    empty_org_admin = CurrentUser(
        id=ADMIN_USER_ID, email="admin@docusage.ai", org_id="", role="Partner", priority=90, is_admin=True
    )
    valid_cid = str(uuid.uuid4())
    state["contracts"][valid_cid] = {
        "id": valid_cid,
        "name": "Senior.pdf",
        "file_path": "p",
        "metadata": {},
        "org_id": ORG_ID,
        "created_by_user_id": SENIOR_USER_ID,
        "access_scope": "seniority",
        "created_at": datetime.now(timezone.utc),
    }
    assert await check_contract_access(empty_org_admin, valid_cid) is False

    # 3. Role-string ("partner"/"admin"/"owner") with is_admin=False must NOT bypass seniority
    spoofed_partner = CurrentUser(
        id=JUNIOR_USER_ID, email="junior@docusage.ai", org_id=ORG_ID, role="partner", priority=20, is_admin=False
    )
    assert await check_contract_access(spoofed_partner, valid_cid) is False

    # 4. Null created_by_user_id must fail closed for non-admin, non-grantee
    null_creator_cid = str(uuid.uuid4())
    state["contracts"][null_creator_cid] = {
        "id": null_creator_cid,
        "name": "NoCreator.pdf",
        "file_path": "p",
        "metadata": {},
        "org_id": ORG_ID,
        "created_by_user_id": None,
        "access_scope": "seniority",
        "created_at": datetime.now(timezone.utc),
    }
    assert await check_contract_access(senior_user, null_creator_cid) is False
    assert await check_contract_access(admin_user, null_creator_cid) is True

    # 5. Missing creator row in organization_members defaults creator priority to 100 (fail closed)
    missing_creator_cid = str(uuid.uuid4())
    state["contracts"][missing_creator_cid] = {
        "id": missing_creator_cid,
        "name": "MissingCreator.pdf",
        "file_path": "p",
        "metadata": {},
        "org_id": ORG_ID,
        "created_by_user_id": MISSING_MEMBER_CREATOR_ID,
        "access_scope": "seniority",
        "created_at": datetime.now(timezone.utc),
    }
    assert await check_contract_access(senior_user, missing_creator_cid) is False

    # 6. Naive datetime expires_at must not raise TypeError and must enforce expiry accurately
    naive_past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    state["grants"][(valid_cid, JUNIOR_USER_ID)] = {
        "id": 99,
        "contract_id": valid_cid,
        "user_id": JUNIOR_USER_ID,
        "granted_by_user_id": SENIOR_USER_ID,
        "permission_level": "view",
        "expires_at": naive_past,
        "granted_at": datetime.now(timezone.utc),
    }
    assert await check_contract_access(junior_user, valid_cid) is False

    naive_future = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)
    state["grants"][(valid_cid, JUNIOR_USER_ID)]["expires_at"] = naive_future
    assert await check_contract_access(junior_user, valid_cid) is True


@pytest.mark.anyio
async def test_admin_endpoints_require_admin_and_enforce_org_boundaries(rbac_db, senior_token, admin_token):
    _, state = rbac_db
    contract_id = str(uuid.uuid4())
    state["contracts"][contract_id] = {
        "id": contract_id,
        "name": "AdminTest.pdf",
        "file_path": "p",
        "metadata": {},
        "org_id": ORG_ID,
        "created_by_user_id": SENIOR_USER_ID,
        "access_scope": "seniority",
        "created_at": datetime.now(timezone.utc),
    }

    # 1. GET /admin/org/roles and /admin/org/members require admin
    assert client.get("/admin/org/roles", headers={"Authorization": f"Bearer {senior_token}"}).status_code == 403
    assert client.get("/admin/org/members", headers={"Authorization": f"Bearer {senior_token}"}).status_code == 403
    assert client.get("/admin/org/roles", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200
    assert client.get("/admin/org/members", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200

    # 2. grant_contract_access validation & cross-tenant rejection
    bad_cid_resp = client.post(
        "/admin/contracts/not-a-uuid/grants",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"target_user_id": JUNIOR_USER_ID, "permission_level": "view"},
    )
    assert bad_cid_resp.status_code == 400

    bad_uid_resp = client.post(
        f"/admin/contracts/{contract_id}/grants",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"target_user_id": "not-a-uuid", "permission_level": "view"},
    )
    assert bad_uid_resp.status_code == 400

    bad_perm_resp = client.post(
        f"/admin/contracts/{contract_id}/grants",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"target_user_id": JUNIOR_USER_ID, "permission_level": "superadmin"},
    )
    assert bad_perm_resp.status_code == 400

    cross_tenant_resp = client.post(
        f"/admin/contracts/{contract_id}/grants",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"target_user_id": OTHER_ORG_USER_ID, "permission_level": "view"},
    )
    assert cross_tenant_resp.status_code == 403

    # 3. update_member_role rejects role_id from another org
    cross_role_resp = client.put(
        f"/admin/org/members/{JUNIOR_USER_ID}",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"role_id": 4},
    )
    assert cross_role_resp.status_code == 404

    # 4. update_org_role requires non-empty org_id and enforces org boundary
    with pytest.raises(ValueError):
        await update_org_role(role_id=1, priority=80, org_id="")

    cross_org_role_edit = client.put(
        "/admin/org/roles/4",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"priority": 80},
    )
    assert cross_org_role_edit.status_code == 404

    # 5. Internal errors never leak raw exception text on 500
    pool, _ = rbac_db
    pool.add_handler("UPDATE organization_roles", error=RuntimeError("pg_password=supersecret"))
    err_resp = client.put(
        "/admin/org/roles/2",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"priority": 80},
    )
    assert err_resp.status_code == 500
    assert "supersecret" not in err_resp.text
