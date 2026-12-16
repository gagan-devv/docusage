import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx

from src.backend.app.config import settings
from src.backend.app.services.policies import ensure_default_policies_seeded
from src.backend.app.services.rbac import CurrentUser
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.utils.logging import logger


def _validate_avatar_url(avatar_url: Optional[str]) -> Optional[str]:
    if avatar_url is None:
        return None
    cleaned = avatar_url.strip()
    if not cleaned:
        return ""
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("Invalid avatar_url: control characters are not allowed.")
    parsed = urlparse(cleaned)
    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ValueError("Invalid avatar_url: only http(s) URLs or safe relative paths are allowed.")
        return cleaned
    if cleaned.startswith("/") and not cleaned.startswith("//") and "\\" not in cleaned and ":" not in cleaned:
        return cleaned
    raise ValueError("Invalid avatar_url: only http(s) URLs or safe relative paths are allowed.")


def _fetch_clerk_user_info(clerk_id: str) -> Tuple[Optional[str], Optional[str]]:
    """Best-effort lookup of primary email and display name from Clerk Backend API."""
    secret_key = os.getenv("CLERK_SECRET_KEY", "").strip()
    if not secret_key:
        return None, None
    try:
        resp = httpx.get(
            f"https://api.clerk.com/v1/users/{clerk_id}",
            headers={"Authorization": f"Bearer {secret_key}"},
            timeout=3.0,
        )
        if resp.status_code != 200:
            return None, None
        data = resp.json()
        primary_id = data.get("primary_email_address_id")
        email = None
        for entry in data.get("email_addresses") or []:
            if entry.get("id") == primary_id and entry.get("email_address"):
                email = entry["email_address"].strip().lower()
                break
        if not email and (data.get("email_addresses") or []):
            first_addr = data["email_addresses"][0].get("email_address")
            if first_addr:
                email = first_addr.strip().lower()
        first = (data.get("first_name") or "").strip()
        last = (data.get("last_name") or "").strip()
        full_name = " ".join(part for part in (first, last) if part).strip() or (data.get("username") or "").strip() or None
        return email, full_name
    except Exception:
        logger.debug("Clerk user info lookup failed for %s", clerk_id)
        return None, None


def _provision_personal_workspace(cursor, user_id: str, display_name: str) -> str:
    """Idempotently create a personal workspace, Owner role, membership, and default policies."""
    workspace_name = f"{display_name}'s Workspace" if display_name else "Personal Workspace"
    slug = f"personal-{user_id}"

    cursor.execute(
        """
        INSERT INTO organizations (name, slug, owner_id, is_personal)
        VALUES (%s, %s, %s, TRUE)
        ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name
        RETURNING id
        """,
        (workspace_name, slug, user_id),
    )
    org_id = str(cursor.fetchone()[0])

    cursor.execute(
        """
        INSERT INTO organization_roles (org_id, role_name, priority, description, is_admin)
        VALUES (%s, 'Owner', 100, 'Personal workspace owner with full authority', TRUE)
        ON CONFLICT (org_id, role_name) DO UPDATE SET priority = EXCLUDED.priority
        RETURNING id
        """,
        (org_id,),
    )
    role_id = cursor.fetchone()[0]

    cursor.execute(
        """
        INSERT INTO organization_members (org_id, user_id, role_id)
        VALUES (%s, %s, %s)
        ON CONFLICT (org_id, user_id) DO NOTHING
        """,
        (org_id, user_id, role_id),
    )

    ensure_default_policies_seeded(cursor, org_id=org_id)
    return org_id


def _upsert_clerk_user_and_workspace(
    cursor,
    clerk_id: str,
    email: Optional[str],
    name: Optional[str],
) -> Tuple[str, str, str, bool]:
    """Ensure a DB user row and at least one workspace membership exist for clerk_id."""
    cursor.execute(
        "SELECT id, email, name, is_active FROM users WHERE clerk_id = %s FOR UPDATE",
        (clerk_id,),
    )
    user_row = cursor.fetchone()

    resolved_email = email.strip().lower() if email and email.strip() else None
    resolved_name = name.strip() if name and name.strip() else None

    if not user_row and not resolved_email:
        fetched_email, fetched_name = _fetch_clerk_user_info(clerk_id)
        resolved_email = resolved_email or fetched_email
        resolved_name = resolved_name or fetched_name

    if not user_row and resolved_email:
        cursor.execute(
            "SELECT id, email, name, is_active FROM users WHERE LOWER(email) = %s AND clerk_id IS NULL FOR UPDATE",
            (resolved_email,),
        )
        user_row = cursor.fetchone()
        if user_row:
            cursor.execute("UPDATE users SET clerk_id = %s WHERE id = %s", (clerk_id, user_row[0]))

    if not user_row:
        fallback_email = resolved_email or f"{clerk_id}@clerk.local"
        default_name = resolved_name or (
            fallback_email.split("@")[0].replace(".", " ").title()
            if "@" in fallback_email and not fallback_email.endswith("@clerk.local")
            else "Workspace User"
        )
        new_id = str(uuid.uuid4())
        cursor.execute(
            """
            INSERT INTO users (id, clerk_id, email, name, is_active)
            VALUES (%s, %s, %s, %s, TRUE)
            ON CONFLICT (clerk_id) DO NOTHING
            """,
            (new_id, clerk_id, fallback_email, default_name),
        )
        cursor.execute(
            "SELECT id, email, name, is_active FROM users WHERE clerk_id = %s FOR UPDATE",
            (clerk_id,),
        )
        user_row = cursor.fetchone()

    user_id = str(user_row[0])
    user_email = str(user_row[1])
    user_name = str(user_row[2] or "Workspace User")
    is_active = bool(user_row[3])

    if is_active:
        cursor.execute(
            "SELECT 1 FROM organization_members WHERE user_id = %s LIMIT 1",
            (user_id,),
        )
        if not cursor.fetchone():
            _provision_personal_workspace(cursor, user_id, user_name)

    return user_id, user_email, user_name, is_active


async def resolve_or_provision_clerk_user(
    clerk_id: str,
    email: Optional[str] = None,
    name: Optional[str] = None,
    active_org_id: Optional[str] = None,
) -> CurrentUser:
    """Resolve a verified Clerk subject into an active CurrentUser + validated workspace."""
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        user_id, user_email, user_name, is_active = _upsert_clerk_user_and_workspace(
            cursor, clerk_id=clerk_id, email=email, name=name
        )
        if not is_active:
            conn.commit()
            cursor.close()
            raise PermissionError("User account is inactive")

        if active_org_id and active_org_id.strip():
            try:
                valid_org_id = str(uuid.UUID(active_org_id.strip()))
            except (ValueError, AttributeError):
                conn.commit()
                cursor.close()
                raise PermissionError("Invalid workspace ID")

            cursor.execute(
                """
                SELECT m.org_id, r.role_name,
                       COALESCE(m.custom_priority_override, r.priority) AS priority,
                       r.is_admin,
                       COALESCE(o.is_personal, FALSE) AS is_personal
                FROM organization_members m
                JOIN organizations o ON m.org_id = o.id
                JOIN organization_roles r ON m.role_id = r.id
                WHERE m.user_id = %s AND m.org_id = %s
                """,
                (user_id, valid_org_id),
            )
            membership = cursor.fetchone()
            if not membership:
                conn.commit()
                cursor.close()
                raise PermissionError("User is not a member of the requested workspace")
        else:
            cursor.execute(
                """
                SELECT m.org_id, r.role_name,
                       COALESCE(m.custom_priority_override, r.priority) AS priority,
                       r.is_admin,
                       COALESCE(o.is_personal, FALSE) AS is_personal
                FROM organization_members m
                JOIN organizations o ON m.org_id = o.id
                JOIN organization_roles r ON m.role_id = r.id
                WHERE m.user_id = %s
                ORDER BY COALESCE(o.is_personal, FALSE) DESC, m.joined_at ASC
                LIMIT 1
                """,
                (user_id,),
            )
            membership = cursor.fetchone()

        conn.commit()
        cursor.close()

        if not membership:
            raise PermissionError("User has no active workspace membership")

        return CurrentUser(
            id=user_id,
            email=user_email,
            name=user_name,
            org_id=str(membership[0]),
            role=str(membership[1]),
            priority=int(membership[2]),
            is_admin=bool(membership[3]),
            is_personal_workspace=bool(membership[4]),
        )
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        release_db_connection(conn)


def verify_svix_webhook(payload_bytes: bytes, headers: Dict[str, str]) -> Dict[str, Any]:
    """Verify Clerk/Svix webhook signature using CLERK_WEBHOOK_SECRET, failing closed."""
    secret = settings.clerk_webhook_secret.get_secret_value().strip()
    if not secret:
        raise PermissionError("Webhook secret is not configured.")

    norm_headers = {k.lower(): v for k, v in headers.items()}
    svix_id = norm_headers.get("svix-id", "").strip()
    svix_ts = norm_headers.get("svix-timestamp", "").strip()
    svix_sig = norm_headers.get("svix-signature", "").strip()
    if not svix_id or not svix_ts or not svix_sig:
        raise PermissionError("Missing Svix signature headers.")

    try:
        ts_int = int(svix_ts)
    except ValueError as exc:
        raise PermissionError("Invalid Svix timestamp.") from exc
    if abs(time.time() - ts_int) > 300:
        raise PermissionError("Webhook timestamp is outside tolerance window.")

    key_part = secret[len("whsec_"):] if secret.startswith("whsec_") else secret
    try:
        key_bytes = base64.b64decode(key_part)
    except Exception as exc:
        raise PermissionError("Malformed webhook secret.") from exc

    signed_content = f"{svix_id}.{svix_ts}.{payload_bytes.decode('utf-8')}".encode("utf-8")
    expected_sig = base64.b64encode(hmac.new(key_bytes, signed_content, hashlib.sha256).digest()).decode("utf-8")

    matched = False
    for part in svix_sig.split():
        if "," not in part:
            continue
        version, sig_val = part.split(",", 1)
        if version == "v1" and hmac.compare_digest(expected_sig, sig_val.strip()):
            matched = True
            break

    if not matched:
        raise PermissionError("Invalid webhook signature.")

    return json.loads(payload_bytes.decode("utf-8"))


async def handle_clerk_webhook(payload_bytes: bytes, headers: Dict[str, str]) -> Dict[str, Any]:
    """Process Clerk user lifecycle webhooks (user.created, user.updated, user.deleted)."""
    event = verify_svix_webhook(payload_bytes, headers)
    event_type = event.get("type", "")
    data = event.get("data") or {}
    clerk_id = str(data.get("id") or "").strip()
    if not clerk_id:
        raise ValueError("Webhook payload missing user id.")

    if event_type in ("user.created", "user.updated"):
        primary_id = data.get("primary_email_address_id")
        email = None
        for entry in data.get("email_addresses") or []:
            if entry.get("id") == primary_id and entry.get("email_address"):
                email = entry["email_address"].strip().lower()
                break
        if not email and (data.get("email_addresses") or []):
            first_addr = data["email_addresses"][0].get("email_address")
            if first_addr:
                email = first_addr.strip().lower()
        first = (data.get("first_name") or "").strip()
        last = (data.get("last_name") or "").strip()
        name = " ".join(part for part in (first, last) if part).strip() or (data.get("username") or "").strip() or None

        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            user_id, _, _, _ = _upsert_clerk_user_and_workspace(
                cursor, clerk_id=clerk_id, email=email, name=name
            )
            if event_type == "user.updated":
                updates = []
                params = []
                if email:
                    updates.append("email = %s")
                    params.append(email)
                if name:
                    updates.append("name = %s")
                    params.append(name)
                if updates:
                    params.append(user_id)
                    cursor.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = %s", tuple(params))
            conn.commit()
            cursor.close()
        finally:
            release_db_connection(conn)
        return {"status": "ok", "event": event_type}

    if event_type == "user.deleted":
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET is_active = FALSE WHERE clerk_id = %s", (clerk_id,))
            conn.commit()
            cursor.close()
        finally:
            release_db_connection(conn)
        return {"status": "ok", "event": event_type}

    return {"status": "ignored", "event": event_type}


async def fetch_user_full_profile(user_id: str, org_id: Optional[str] = None) -> Dict[str, Any]:
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        if org_id:
            cursor.execute(
                """
                SELECT u.id, u.email, u.name, u.title, u.department, u.phone, u.bio,
                       u.jurisdictions, u.timezone, u.preferences, u.avatar_url, u.created_at,
                       m.org_id, o.name AS org_name, r.role_name,
                       COALESCE(m.custom_priority_override, r.priority) AS priority,
                       r.is_admin, COALESCE(o.is_personal, FALSE) AS is_personal
                FROM users u
                LEFT JOIN organization_members m ON u.id = m.user_id AND m.org_id = %s
                LEFT JOIN organizations o ON m.org_id = o.id
                LEFT JOIN organization_roles r ON m.role_id = r.id
                WHERE u.id = %s
                LIMIT 1
                """,
                (org_id, user_id),
            )
        else:
            cursor.execute(
                """
                SELECT u.id, u.email, u.name, u.title, u.department, u.phone, u.bio,
                       u.jurisdictions, u.timezone, u.preferences, u.avatar_url, u.created_at,
                       m.org_id, o.name AS org_name, r.role_name,
                       COALESCE(m.custom_priority_override, r.priority) AS priority,
                       r.is_admin, COALESCE(o.is_personal, FALSE) AS is_personal
                FROM users u
                LEFT JOIN organization_members m ON u.id = m.user_id
                LEFT JOIN organizations o ON m.org_id = o.id
                LEFT JOIN organization_roles r ON m.role_id = r.id
                WHERE u.id = %s
                ORDER BY COALESCE(o.is_personal, FALSE) DESC, m.joined_at ASC
                LIMIT 1
                """,
                (user_id,),
            )
        row = cursor.fetchone()
        cursor.close()
        if not row:
            raise LookupError("User not found.")

        jurisdictions = row[7]
        if isinstance(jurisdictions, str):
            try:
                jurisdictions = json.loads(jurisdictions)
            except Exception:
                jurisdictions = [jurisdictions]
        elif jurisdictions is None:
            jurisdictions = []

        prefs = row[9]
        if isinstance(prefs, str):
            try:
                prefs = json.loads(prefs)
            except Exception:
                prefs = {}
        elif prefs is None:
            prefs = {}

        return {
            "id": str(row[0]),
            "email": row[1],
            "name": row[2] or (row[1].split("@")[0].replace(".", " ").title() if row[1] else ""),
            "title": row[3] or "",
            "department": row[4] or "",
            "phone": row[5] or "",
            "bio": row[6] or "",
            "jurisdictions": jurisdictions,
            "timezone": row[8] or "UTC",
            "preferences": prefs,
            "avatar_url": row[10],
            "created_at": row[11].isoformat() if row[11] else None,
            "org_id": str(row[12]) if row[12] else "",
            "org_name": row[13] or "",
            "role_name": row[14] or "Owner",
            "priority": row[15] if row[15] is not None else 100,
            "is_admin": bool(row[16]),
            "is_personal_workspace": bool(row[17]),
        }
    finally:
        release_db_connection(conn)


async def save_user_profile(user_id: str, updates: Dict[str, Any], org_id: Optional[str] = None) -> Dict[str, Any]:
    allowed_fields = {"name", "title", "department", "phone", "bio", "jurisdictions", "timezone", "preferences", "avatar_url"}
    fields_to_update = {}
    for k, v in updates.items():
        if k in allowed_fields:
            if k == "avatar_url":
                fields_to_update[k] = _validate_avatar_url(v)
            elif k in ("jurisdictions", "preferences") and not isinstance(v, str):
                fields_to_update[k] = json.dumps(v)
            else:
                fields_to_update[k] = v

    if fields_to_update:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            set_clauses = [f"{k} = %s" for k in fields_to_update.keys()]
            values = list(fields_to_update.values())
            values.append(user_id)

            sql = f"UPDATE users SET {', '.join(set_clauses)} WHERE id = %s"
            cursor.execute(sql, tuple(values))
            conn.commit()
            cursor.close()
        finally:
            release_db_connection(conn)

    return await fetch_user_full_profile(user_id, org_id=org_id)
