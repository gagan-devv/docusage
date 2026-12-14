import asyncio
import uuid
from datetime import datetime, timezone

from hypothesis import given, settings as hyp_settings, strategies as st

import src.backend.app.utils.db as db_module
from src.backend.app.services.rbac import CurrentUser, check_contract_access
from tests.fakes import FakeDBPool

ORG_A = "11111111-1111-1111-1111-111111111111"
ORG_B = "22222222-2222-2222-2222-222222222222"


def _run_check_with_fake_db(
    *,
    user: CurrentUser,
    contract_org_id: str | None,
    creator_id: str | None,
    creator_priority: int,
    has_explicit_grant: bool,
    access_scope: str = "seniority",
) -> bool:
    contract_id = str(uuid.uuid4())
    pool = FakeDBPool()
    pool.add_handler(
        "FROM contracts WHERE id = %s",
        rows=[(contract_id, contract_org_id, creator_id, access_scope)],
    )
    if has_explicit_grant:
        pool.add_handler(
            "FROM contract_access_grants",
            rows=[(1, "view", None)],
        )
    else:
        pool.add_handler("FROM contract_access_grants", rows=[])

    if creator_id:
        pool.add_handler(
            "FROM organization_members m",
            rows=[(creator_priority,)],
        )
    else:
        pool.add_handler("FROM organization_members m", rows=[])

    orig_pool = db_module.connection_pool
    orig_reg = db_module.register_vector
    db_module.connection_pool = pool
    db_module.register_vector = lambda _conn: None
    try:
        return asyncio.run(check_contract_access(user, contract_id, required_level="view"))
    finally:
        db_module.connection_pool = orig_pool
        db_module.register_vector = orig_reg


@hyp_settings(max_examples=50, deadline=None)
@given(
    user_priority=st.integers(min_value=1, max_value=49),
    creator_priority=st.integers(min_value=50, max_value=100),
    has_explicit_grant=st.booleans(),
)
def test_junior_barrier_invariant(user_priority, creator_priority, has_explicit_grant):
    """
    Property: A junior (priority < creator) can NEVER access a senior's contract
    unless an explicit grant has been provided.
    """
    user = CurrentUser(
        id="00000000-0000-0000-0000-000000000010",
        email="junior@docusage.ai",
        org_id=ORG_A,
        role="Junior",
        priority=user_priority,
        is_admin=False,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=ORG_A,
        creator_id="00000000-0000-0000-0000-000000000020",
        creator_priority=creator_priority,
        has_explicit_grant=has_explicit_grant,
    )
    assert can_access is has_explicit_grant


@hyp_settings(max_examples=50, deadline=None)
@given(
    user_priority=st.integers(min_value=51, max_value=100),
    creator_priority=st.integers(min_value=1, max_value=50),
    has_explicit_grant=st.booleans(),
)
def test_senior_dominance_invariant(user_priority, creator_priority, has_explicit_grant):
    """
    Property: A superior (priority > creator) in the same org ALWAYS has access to subordinate contracts.
    """
    user = CurrentUser(
        id="00000000-0000-0000-0000-000000000010",
        email="senior@docusage.ai",
        org_id=ORG_A,
        role="Senior",
        priority=user_priority,
        is_admin=False,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=ORG_A,
        creator_id="00000000-0000-0000-0000-000000000020",
        creator_priority=creator_priority,
        has_explicit_grant=has_explicit_grant,
    )
    assert can_access is True


@hyp_settings(max_examples=50, deadline=None)
@given(priority=st.integers(min_value=1, max_value=100))
def test_peer_isolation_invariant(priority):
    """
    Property: A peer with priority EQUAL to creator (and different user ID) CANNOT access the contract without explicit grant.
    """
    user = CurrentUser(
        id="00000000-0000-0000-0000-000000000011",
        email="peer1@docusage.ai",
        org_id=ORG_A,
        role="Associate",
        priority=priority,
        is_admin=False,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=ORG_A,
        creator_id="00000000-0000-0000-0000-000000000012",
        creator_priority=priority,
        has_explicit_grant=False,
    )
    assert can_access is False


@hyp_settings(max_examples=50, deadline=None)
@given(
    user_priority=st.integers(min_value=1, max_value=100),
    creator_priority=st.integers(min_value=1, max_value=100),
    has_explicit_grant=st.booleans(),
)
def test_admin_universal_access_invariant(user_priority, creator_priority, has_explicit_grant):
    """
    Property: An admin in the same org ALWAYS has access to every contract regardless of priorities.
    """
    user = CurrentUser(
        id="00000000-0000-0000-0000-000000000001",
        email="admin@docusage.ai",
        org_id=ORG_A,
        role="Partner",
        priority=user_priority,
        is_admin=True,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=ORG_A,
        creator_id="00000000-0000-0000-0000-000000000020",
        creator_priority=creator_priority,
        has_explicit_grant=has_explicit_grant,
    )
    assert can_access is True


@hyp_settings(max_examples=50, deadline=None)
@given(priority=st.integers(min_value=1, max_value=100))
def test_creator_reflexivity_invariant(priority):
    """
    Property: Any creator in the same org ALWAYS has access to their own contract.
    """
    uid = "00000000-0000-0000-0000-000000000033"
    user = CurrentUser(
        id=uid,
        email="creator@docusage.ai",
        org_id=ORG_A,
        role="Associate",
        priority=priority,
        is_admin=False,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=ORG_A,
        creator_id=uid,
        creator_priority=priority,
        has_explicit_grant=False,
    )
    assert can_access is True


@hyp_settings(max_examples=50, deadline=None)
@given(
    is_admin=st.booleans(),
    same_creator=st.booleans(),
    user_priority=st.integers(min_value=1, max_value=100),
    contract_org=st.sampled_from([ORG_B, None, ""]),
)
def test_cross_tenant_and_null_org_isolation_invariant(is_admin, same_creator, user_priority, contract_org):
    """
    Property: Cross-tenant or null-org contracts are ALWAYS denied, even for admins or creators.
    """
    uid = "00000000-0000-0000-0000-000000000044"
    user = CurrentUser(
        id=uid,
        email="user@docusage.ai",
        org_id=ORG_A,
        role="Partner" if is_admin else "Associate",
        priority=user_priority,
        is_admin=is_admin,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=contract_org,
        creator_id=uid if same_creator else "00000000-0000-0000-0000-000000000055",
        creator_priority=1,
        has_explicit_grant=True,
    )
    assert can_access is False


@hyp_settings(max_examples=50, deadline=None)
@given(
    role=st.sampled_from(["partner", "admin", "owner", "Partner", "ADMIN", "Owner"]),
    user_priority=st.integers(min_value=1, max_value=49),
    creator_priority=st.integers(min_value=50, max_value=100),
)
def test_role_string_no_admin_bypass_invariant(role, user_priority, creator_priority):
    """
    Property: Role string alone with is_admin=False NEVER grants admin bypass.
    """
    user = CurrentUser(
        id="00000000-0000-0000-0000-000000000066",
        email="spoof@docusage.ai",
        org_id=ORG_A,
        role=role,
        priority=user_priority,
        is_admin=False,
    )
    can_access = _run_check_with_fake_db(
        user=user,
        contract_org_id=ORG_A,
        creator_id="00000000-0000-0000-0000-000000000077",
        creator_priority=creator_priority,
        has_explicit_grant=False,
    )
    assert can_access is False
