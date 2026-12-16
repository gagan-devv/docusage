import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.backend.app.services.policies import ensure_default_policies_seeded
from src.backend.app.services.rbac import CurrentUser
from src.backend.app.utils.db import get_db_connection, release_db_connection

INVITE_TTL_DAYS = 7


def _hash_invite_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:48]
    if not base:
        base = "org"
    suffix = uuid.uuid4().hex[:8]
    return f"{base}-{suffix}"


async def list_user_workspaces(user_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT o.id, o.name, o.slug, COALESCE(o.is_personal, FALSE) AS is_personal,
                   r.role_name, COALESCE(m.custom_priority_override, r.priority) AS priority,
                   r.is_admin, m.joined_at
            FROM organization_members m
            JOIN organizations o ON m.org_id = o.id
            JOIN organization_roles r ON m.role_id = r.id
            WHERE m.user_id = %s
            ORDER BY COALESCE(o.is_personal, FALSE) DESC, m.joined_at ASC
            """,
            (user_id,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [
            {
                "org_id": str(row[0]),
                "name": row[1],
                "slug": row[2],
                "is_personal": bool(row[3]),
                "role_name": row[4],
                "priority": int(row[5]),
                "is_admin": bool(row[6]),
                "joined_at": row[7].isoformat() if row[7] else None,
            }
            for row in rows
        ]
    finally:
        release_db_connection(conn)


async def create_organization(user_id: str, name: str, slug: Optional[str] = None) -> Dict[str, Any]:
    cleaned_name = (name or "").strip()
    if len(cleaned_name) < 2:
        raise ValueError("Organization name must be at least 2 characters.")

    cleaned_slug = re.sub(r"[^a-z0-9-]+", "-", (slug or "").strip().lower()).strip("-")[:80]
    if not cleaned_slug:
        cleaned_slug = _slugify(cleaned_name)

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        org_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO organizations (id, name, slug, owner_id, is_personal)
            VALUES (%s, %s, %s, %s, FALSE)
            RETURNING id, name, slug, is_personal
            """,
            (org_id, cleaned_name, cleaned_slug, user_id),
        )
        org_row = cursor.fetchone()

        default_roles = [
            ("Partner", 90, "Executive Partner with full organizational and document authority", True),
            ("Senior Counsel", 70, "Senior Counsel supervising agreements and department audits", False),
            ("Associate", 40, "Associate attorney handling bilateral review and negotiations", False),
            ("Junior Analyst", 20, "Junior legal analyst assisting on clause indexing and extraction", False),
        ]
        partner_role_id = None
        for role_name, priority, desc, is_admin in default_roles:
            cursor.execute(
                """
                INSERT INTO organization_roles (org_id, role_name, priority, description, is_admin)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (org_id, role_name, priority, desc, is_admin),
            )
            r_id = cursor.fetchone()[0]
            if role_name == "Partner":
                partner_role_id = r_id

        cursor.execute(
            """
            INSERT INTO organization_members (org_id, user_id, role_id)
            VALUES (%s, %s, %s)
            """,
            (org_id, user_id, partner_role_id),
        )
        ensure_default_policies_seeded(cursor, org_id=org_id)
        conn.commit()
        cursor.close()
        return {
            "org_id": str(org_row[0]),
            "name": org_row[1],
            "slug": org_row[2],
            "is_personal": bool(org_row[3]),
            "role_name": "Partner",
            "priority": 90,
            "is_admin": True,
        }
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db_connection(conn)


async def create_org_invitation(
    org_id: str,
    invited_by_user_id: str,
    email: str,
    role_id: int,
    custom_priority_override: Optional[int] = None,
) -> Dict[str, Any]:
    target_email = (email or "").strip().lower()
    if not target_email or "@" not in target_email:
        raise ValueError("A valid email address is required.")

    if custom_priority_override is not None and not (1 <= custom_priority_override <= 100):
        raise ValueError("custom_priority_override must be between 1 and 100.")

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT name, COALESCE(is_personal, FALSE) FROM organizations WHERE id = %s", (org_id,))
        org_row = cursor.fetchone()
        if not org_row:
            raise LookupError("Organization not found.")
        if org_row[1]:
            raise ValueError("Personal workspaces cannot invite members. Create an organization first.")

        cursor.execute(
            "SELECT id, role_name FROM organization_roles WHERE id = %s AND org_id = %s",
            (role_id, org_id),
        )
        role_row = cursor.fetchone()
        if not role_row:
            raise ValueError("Role does not belong to this organization.")

        # Revoke prior pending invitations for the same email in this org
        cursor.execute(
            """
            UPDATE organization_invitations
            SET status = 'revoked'
            WHERE org_id = %s AND LOWER(email) = %s AND status = 'pending'
            """,
            (org_id, target_email),
        )

        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_invite_token(raw_token)
        expires_at = datetime.now(timezone.utc) + timedelta(days=INVITE_TTL_DAYS)
        invite_id = str(uuid.uuid4())

        cursor.execute(
            """
            INSERT INTO organization_invitations (
                id, org_id, email, role_id, custom_priority_override,
                token_hash, invited_by_user_id, status, expires_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s)
            RETURNING id, created_at
            """,
            (
                invite_id,
                org_id,
                target_email,
                role_id,
                custom_priority_override,
                token_hash,
                invited_by_user_id,
                expires_at,
            ),
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()
        return {
            "id": str(row[0]),
            "org_id": org_id,
            "org_name": org_row[0],
            "email": target_email,
            "role_id": role_id,
            "role_name": role_row[1],
            "status": "pending",
            "expires_at": expires_at.isoformat(),
            "created_at": row[1].isoformat() if row[1] else None,
            "invite_path": f"/invite/{raw_token}",
        }
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db_connection(conn)


async def list_org_invitations(org_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.id, i.email, i.role_id, r.role_name, i.status, i.expires_at, i.created_at
            FROM organization_invitations i
            JOIN organization_roles r ON i.role_id = r.id
            WHERE i.org_id = %s
            ORDER BY i.created_at DESC
            """,
            (org_id,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [
            {
                "id": str(row[0]),
                "email": row[1],
                "role_id": row[2],
                "role_name": row[3],
                "status": row[4],
                "expires_at": row[5].isoformat() if row[5] else None,
                "created_at": row[6].isoformat() if row[6] else None,
            }
            for row in rows
        ]
    finally:
        release_db_connection(conn)


async def revoke_org_invitation(org_id: str, invite_id: str) -> bool:
    try:
        valid_id = str(uuid.UUID(invite_id))
    except (ValueError, AttributeError):
        raise ValueError("Invalid invitation ID.")

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE organization_invitations
            SET status = 'revoked'
            WHERE id = %s AND org_id = %s AND status = 'pending'
            """,
            (valid_id, org_id),
        )
        updated = cursor.rowcount > 0
        conn.commit()
        cursor.close()
        return updated
    finally:
        release_db_connection(conn)


async def list_pending_invitations_for_email(email: str) -> List[Dict[str, Any]]:
    cleaned_email = (email or "").strip().lower()
    if not cleaned_email:
        return []
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.id, i.org_id, o.name, r.role_name, i.expires_at, i.created_at
            FROM organization_invitations i
            JOIN organizations o ON i.org_id = o.id
            JOIN organization_roles r ON i.role_id = r.id
            WHERE LOWER(i.email) = %s AND i.status = 'pending' AND i.expires_at > NOW()
            ORDER BY i.created_at DESC
            """,
            (cleaned_email,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [
            {
                "id": str(row[0]),
                "org_id": str(row[1]),
                "org_name": row[2],
                "role_name": row[3],
                "expires_at": row[4].isoformat() if row[4] else None,
                "created_at": row[5].isoformat() if row[5] else None,
            }
            for row in rows
        ]
    finally:
        release_db_connection(conn)


async def preview_invitation_by_token(raw_token: str) -> Dict[str, Any]:
    token_hash = _hash_invite_token(raw_token.strip())
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.id, i.org_id, o.name, i.email, r.role_name, i.status, i.expires_at
            FROM organization_invitations i
            JOIN organizations o ON i.org_id = o.id
            JOIN organization_roles r ON i.role_id = r.id
            WHERE i.token_hash = %s
            """,
            (token_hash,),
        )
        row = cursor.fetchone()
        cursor.close()
        if not row:
            raise LookupError("Invitation not found.")
        return {
            "id": str(row[0]),
            "org_id": str(row[1]),
            "org_name": row[2],
            "email": row[3],
            "role_name": row[4],
            "status": row[5],
            "expires_at": row[6].isoformat() if row[6] else None,
        }
    finally:
        release_db_connection(conn)


def _accept_invitation_row(cursor, row, user: CurrentUser) -> Dict[str, Any]:
    invite_id, org_id, invite_email, role_id, override, status, expires_at, org_name, role_name = row
    if status != "pending":
        raise ValueError(f"Invitation is already {status}.")
    if expires_at is not None:
        exp = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        if exp <= datetime.now(timezone.utc):
            raise ValueError("Invitation has expired.")
    if invite_email.strip().lower() != user.email.strip().lower():
        raise PermissionError("This invitation was issued for a different email address.")

    cursor.execute(
        """
        INSERT INTO organization_members (org_id, user_id, role_id, custom_priority_override)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (org_id, user_id) DO NOTHING
        """,
        (org_id, user.id, role_id, override),
    )
    cursor.execute(
        "UPDATE organization_invitations SET status = 'accepted' WHERE id = %s",
        (invite_id,),
    )
    return {
        "org_id": str(org_id),
        "org_name": org_name,
        "role_name": role_name,
        "status": "accepted",
    }


async def accept_invitation_by_token(raw_token: str, user: CurrentUser) -> Dict[str, Any]:
    token_hash = _hash_invite_token(raw_token.strip())
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.id, i.org_id, i.email, i.role_id, i.custom_priority_override,
                   i.status, i.expires_at, o.name, r.role_name
            FROM organization_invitations i
            JOIN organizations o ON i.org_id = o.id
            JOIN organization_roles r ON i.role_id = r.id
            WHERE i.token_hash = %s
            FOR UPDATE OF i
            """,
            (token_hash,),
        )
        row = cursor.fetchone()
        if not row:
            cursor.close()
            raise LookupError("Invitation not found.")
        res = _accept_invitation_row(cursor, row, user)
        conn.commit()
        cursor.close()
        return res
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db_connection(conn)


async def accept_invitation_by_id(invite_id: str, user: CurrentUser) -> Dict[str, Any]:
    try:
        valid_id = str(uuid.UUID(invite_id))
    except (ValueError, AttributeError):
        raise ValueError("Invalid invitation ID.")

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT i.id, i.org_id, i.email, i.role_id, i.custom_priority_override,
                   i.status, i.expires_at, o.name, r.role_name
            FROM organization_invitations i
            JOIN organizations o ON i.org_id = o.id
            JOIN organization_roles r ON i.role_id = r.id
            WHERE i.id = %s
            FOR UPDATE OF i
            """,
            (valid_id,),
        )
        row = cursor.fetchone()
        if not row:
            cursor.close()
            raise LookupError("Invitation not found.")
        res = _accept_invitation_row(cursor, row, user)
        conn.commit()
        cursor.close()
        return res
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db_connection(conn)
