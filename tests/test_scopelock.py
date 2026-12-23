"""Pytest suite covering ScopeLock MCP tools, locking rules, change requests, and invoice idempotency."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app import mcp_server, services
from app.security import public_rate_limiter


@pytest.fixture()
def test_env(tmp_path):
    db_file = tmp_path / "test_scopelock.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    db = TestingSession()
    user_a = services.create_user(
        db,
        email="alice@studio.test",
        password="Password@123",
        name="Alice",
        business_name="Alice Studio",
        upi_id="alice@okaxis",
    )
    user_b = services.create_user(
        db,
        email="bob@studio.test",
        password="Password@123",
        name="Bob",
        business_name="Bob Works",
        upi_id="bob@okaxis",
    )
    user_a_id = user_a.id
    user_b_id = user_b.id
    db.close()

    tokens = mcp_server.set_mcp_context(
        user_id=user_a_id,
        base_url="https://scopelock.test",
        session_factory=TestingSession,
    )
    yield {"session_factory": TestingSession, "user_a_id": user_a_id, "user_b_id": user_b_id}
    mcp_server.reset_mcp_context(tokens)
    engine.dispose()


def test_mcp_create_update_revert_lock_flow(test_env):
    # 1. Create draft via MCP tool function
    created = mcp_server.create_scope(
        client_name="Priya Verma",
        client_email="priya@acme.in",
        title="Acme Brand Website",
        summary="Build a 5-page marketing website.",
        deliverables=["Home page", "Pricing page", "Contact form"],
        exclusions=["Copywriting", "Custom photography"],
        price=100000,
        currency="INR",
        payment_terms="50% advance, 50% final.",
        timeline="3 weeks",
        revision_rounds=2,
    )
    assert created["ok"] is True
    assert created["status"] == "draft"
    scope_id = created["scope_id"]
    assert f"/scopes/{scope_id}" in created["edit_url"]

    # 2. Send scope to client
    sent = mcp_server.send_scope_to_client(scope_id)
    assert sent["ok"] is True
    assert sent["status"] == "sent"
    old_token = sent["approval_url"].rsplit("/", 1)[-1]

    # 3. Editing a sent scope reverts it to draft and invalidates old token
    reverted = mcp_server.update_scope(scope_id, {"price": 110000})
    assert reverted["ok"] is True
    assert reverted["status"] == "draft"
    assert reverted["reverted_to_draft"] is True

    db = test_env["session_factory"]()
    with pytest.raises(services.NotFoundError):
        services.approve_scope_by_token(db, old_token, "Priya Verma", "198.51.100.10")
    db.close()

    # 4. Re-send and approve as client
    resent = mcp_server.send_scope_to_client(scope_id)
    new_token = resent["approval_url"].rsplit("/", 1)[-1]
    assert new_token != old_token

    db = test_env["session_factory"]()
    approved_scope, newly = services.approve_scope_by_token(
        db, new_token, "Priya Verma", "198.51.100.25"
    )
    assert newly is True
    assert approved_scope.status == "approved"
    assert approved_scope.approved_by_name == "Priya Verma"
    assert approved_scope.approved_ip == "198.51.100.25"
    assert approved_scope.approved_at is not None
    db.close()

    # 5. Locked scope rejects edits via MCP AND via service
    blocked = mcp_server.update_scope(scope_id, {"price": 999999})
    assert blocked["ok"] is False
    assert "add_change_request" in blocked["error"]

    db = test_env["session_factory"]()
    with pytest.raises(services.ScopeLockedError):
        services.update_scope(db, test_env["user_a_id"], scope_id, {"title": "Tampered"})
    db.close()


def test_change_request_and_invoice_idempotency(test_env):
    # Create, send, and approve scope
    res = mcp_server.create_scope(
        client_name="Karan Gill",
        client_email="karan@kshop.in",
        title="KShop Storefront",
        summary="Launch a clean storefront.",
        deliverables=["Product listing", "Cart UI"],
        exclusions=["ERP sync"],
        price=80000,
    )
    scope_id = res["scope_id"]

    # Cannot add CR or generate invoices before approval
    early_cr = mcp_server.add_change_request(scope_id, "Extra page", 10000, 2)
    assert early_cr["ok"] is False
    early_inv = mcp_server.create_invoices_from_scope(scope_id, advance_percent=50)
    assert early_inv["ok"] is False

    # Send & approve
    sent = mcp_server.send_scope_to_client(scope_id)
    scope_token = sent["approval_url"].rsplit("/", 1)[-1]
    db = test_env["session_factory"]()
    services.approve_scope_by_token(db, scope_token, "Karan Gill", "203.0.113.5")
    db.close()

    # Add two change requests: approve one, reject one
    cr1 = mcp_server.add_change_request(scope_id, "Add coupon codes", 15000, 3)
    cr2 = mcp_server.add_change_request(scope_id, "Add loyalty points", 25000, 5)
    assert cr1["ok"] is True
    assert cr2["ok"] is True

    cr1_token = cr1["approval_url"].rsplit("/", 1)[-1]
    cr2_token = cr2["approval_url"].rsplit("/", 1)[-1]

    db = test_env["session_factory"]()
    c1, changed1 = services.decide_change_request_by_token(
        db, cr1_token, "approve", "Karan Gill", "203.0.113.5"
    )
    c2, changed2 = services.decide_change_request_by_token(
        db, cr2_token, "decline", "Karan Gill", "203.0.113.5"
    )
    assert changed1 is True and c1.status == "approved"
    assert changed2 is True and c2.status == "rejected"
    db.close()

    # Generate invoices first time -> Advance (40k), Final (40k), Extra for approved CR1 (15k) only
    inv_run1 = mcp_server.create_invoices_from_scope(scope_id, advance_percent=50)
    assert inv_run1["ok"] is True
    assert inv_run1["created_count"] == 3
    labels_amounts = {(i["label"], i["amount"]) for i in inv_run1["invoices"]}
    assert labels_amounts == {("Advance", 40000), ("Final", 40000), ("Extra", 15000)}

    # Generate invoices second time -> 0 new invoices created, no duplicates!
    inv_run2 = mcp_server.create_invoices_from_scope(scope_id, advance_percent=30)
    assert inv_run2["ok"] is True
    assert inv_run2["created_count"] == 0
    assert len(inv_run2["invoices"]) == 3

    # Check list_invoices and get_scope include them
    listed = mcp_server.list_invoices(status="unpaid")
    assert listed["ok"] is True
    assert listed["count"] == 3

    details = mcp_server.get_scope(scope_id)
    assert details["ok"] is True
    assert len(details["change_requests"]) == 2
    assert len(details["invoices"]) == 3


def test_user_data_isolation_and_upi_qr(test_env):
    created = mcp_server.create_scope(
        client_name="Secret Client",
        client_email="secret@example.com",
        title="Alice Private Scope",
        summary="Private work",
        deliverables=["Item A"],
        exclusions=[],
        price=50000,
    )
    scope_id = created["scope_id"]

    # Switch MCP context to user_b -> cannot read or modify user_a's scope
    bob_tokens = mcp_server.set_mcp_context(
        user_id=test_env["user_b_id"],
        base_url="https://scopelock.test",
        session_factory=test_env["session_factory"],
    )
    try:
        assert mcp_server.list_scopes()["count"] == 0
        assert mcp_server.get_scope(scope_id)["ok"] is False
        assert mcp_server.update_scope(scope_id, {"price": 1})["ok"] is False
    finally:
        mcp_server.reset_mcp_context(bob_tokens)

    # UPI link & QR code generation
    upi_url = services.build_upi_link("alice@okaxis", 25000, "INR", "Alice Studio", "SL-2026-0001")
    assert upi_url.startswith("upi://pay?")
    assert "pa=alice%40okaxis" in upi_url
    assert "am=25000" in upi_url
    assert "cu=INR" in upi_url
    qr = services.generate_qr_data_uri(upi_url)
    assert qr.startswith("data:image/png;base64,")


def test_rate_limiter_allows_normal_and_blocks_burst():
    key = "test-burst-key"
    results = [public_rate_limiter.allow(key) for _ in range(public_rate_limiter.max_requests + 2)]
    assert all(results[: public_rate_limiter.max_requests])
    assert results[-1] is False
