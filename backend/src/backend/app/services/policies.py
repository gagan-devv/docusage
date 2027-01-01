import json
from typing import List, Optional, Dict, Any
import psycopg2
from src.backend.app.utils.db import get_db_connection, release_db_connection
from src.backend.app.models.policies import PolicyResponse


class DuplicatePolicyError(Exception):
    """Raised when creating or renaming a policy collides with an existing policy in the org."""

def _row_to_policy(row) -> PolicyResponse:
    rules = row[2] if isinstance(row[2], list) else json.loads(row[2]) if row[2] else []
    org_id = str(row[3]) if len(row) > 3 and row[3] else None
    return PolicyResponse(id=row[0], name=row[1], rules=rules, org_id=org_id)


async def create_policy(
    name: str,
    rules: List[Dict[str, Any]],
    org_id: Optional[str] = None,
) -> PolicyResponse:
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO policies (org_id, name, rules) VALUES (%s, %s, %s) RETURNING id, name, rules, org_id",
            (str(org_id) if org_id else None, name, json.dumps(rules)),
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()
        return _row_to_policy(row)
    except psycopg2.errors.UniqueViolation as exc:
        conn.rollback()
        raise DuplicatePolicyError(
            "A policy with this name already exists in this organization"
        ) from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        release_db_connection(conn)


async def get_policy(policy_id: int, org_id: Optional[str] = None) -> Optional[PolicyResponse]:
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        if org_id:
            cursor.execute(
                "SELECT id, name, rules, org_id FROM policies WHERE id = %s AND org_id = %s",
                (policy_id, str(org_id)),
            )
        else:
            cursor.execute(
                "SELECT id, name, rules, org_id FROM policies WHERE id = %s",
                (policy_id,),
            )
        row = cursor.fetchone()
        cursor.close()
        return _row_to_policy(row) if row else None
    finally:
        release_db_connection(conn)


async def update_policy(
    policy_id: int,
    name: str,
    rules: List[Dict[str, Any]],
    org_id: Optional[str] = None,
) -> Optional[PolicyResponse]:
    if not org_id:
        return None
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE policies SET name = %s, rules = %s WHERE id = %s AND org_id = %s RETURNING id, name, rules, org_id",
            (name, json.dumps(rules), policy_id, str(org_id)),
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()
        return _row_to_policy(row) if row else None
    except psycopg2.errors.UniqueViolation as exc:
        conn.rollback()
        raise DuplicatePolicyError(
            "A policy with this name already exists in this organization"
        ) from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        release_db_connection(conn)

DEFAULT_POLICIES = [
    {
        "name": "Corporate Commercial MSA Policy",
        "rules": [
            {"name": "Limitation of Liability Cap", "query": "limitation of liability cap aggregate liability", "threshold": 0.8},
            {"name": "Governing Law (New York)", "query": "governing law jurisdiction New York", "threshold": 0.85},
            {"name": "Mutual Indemnification", "query": "indemnify hold harmless mutual third party claims", "threshold": 0.75}
        ]
    },
    {
        "name": "Institutional MoU & Event Policy",
        "rules": [
            {"name": "Governing Law (India / Gwalior)", "query": "governing law jurisdiction dispute resolution India Gwalior Madhya Pradesh", "threshold": 0.8},
            {"name": "Force Majeure Rescheduling", "query": "force majeure act of God rescheduling performance advance refund", "threshold": 0.8},
            {"name": "Cancellation & Logistics Reimbursement", "query": "cancellation unspent advances logistics non-recoverable refund", "threshold": 0.75},
            {"name": "Authorized Signatories", "query": "authorized signatory Director President SAC Cultural Associate Dean", "threshold": 0.7}
        ]
    },
    {
        "name": "Budget & Financial Allocation Policy",
        "rules": [
            {"name": "Advance Disbursement Cap (<= 70%)", "query": "advance payment percentage 70% booking confirm arrangements", "threshold": 0.8},
            {"name": "Itemized Expenditure Breakdown", "query": "item description amount budget allocation production banners decor sound", "threshold": 0.8},
            {"name": "Post-Event Documentation & Bills", "query": "expenses documented bills submitted post-event account reconciliation", "threshold": 0.75},
            {"name": "Dean & Faculty Approval", "query": "approval support FiC Dean Student Affairs Associate Dean SAC", "threshold": 0.75}
        ]
    },
    {
        "name": "NDA & Bilateral Confidentiality Policy",
        "rules": [
            {"name": "Definition of Confidential Information", "query": "confidential information trade secrets proprietary technical commercial", "threshold": 0.8},
            {"name": "Non-Disclosure & Standard of Care", "query": "non-disclosure reasonable care protect third party unauthorized access", "threshold": 0.8},
            {"name": "Term & Survival Duration", "query": "term of agreement years survival obligation return destroy materials", "threshold": 0.75}
        ]
    }
]


def ensure_default_policies_seeded(cursor, org_id: Optional[str] = None):
    """Idempotently seed all 4 enterprise policies for an organization."""
    if not org_id:
        return
    for p in DEFAULT_POLICIES:
        cursor.execute(
            "INSERT INTO policies (org_id, name, rules) VALUES (%s, %s, %s) ON CONFLICT (org_id, name) DO NOTHING",
            (str(org_id), p["name"], json.dumps(p["rules"])),
        )


async def list_policies(
    skip: int = 0,
    limit: int = 50,
    org_id: Optional[str] = None,
) -> List[PolicyResponse]:
    if not org_id:
        return []
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name, rules, org_id FROM policies WHERE org_id = %s ORDER BY id LIMIT %s OFFSET %s",
            (str(org_id), limit, skip),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [_row_to_policy(r) for r in rows]
    finally:
        release_db_connection(conn)


async def delete_policy(policy_id: int, org_id: Optional[str] = None) -> bool:
    if not org_id:
        return False
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM policies WHERE id = %s AND org_id = %s",
            (policy_id, str(org_id)),
        )
        deleted = cursor.rowcount > 0
        conn.commit()
        cursor.close()
        return deleted
    finally:
        release_db_connection(conn)
