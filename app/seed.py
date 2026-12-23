"""Idempotent startup seeding for the ScopeLock demo account."""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DEMO_EMAIL, DEMO_PASSWORD
from app.models import ActivityLog, ChangeRequest, Invoice, Scope, User, utcnow
from app.security import generate_token, hash_password


def seed_demo_data(db: Session) -> User:
    existing = db.scalar(select(User).where(User.email == DEMO_EMAIL))
    if existing:
        return existing

    now = utcnow()
    demo_user = User(
        email=DEMO_EMAIL,
        password_hash=hash_password(DEMO_PASSWORD),
        name="Aarav Mehta",
        business_name="Mehta Digital Studio",
        upi_id="aarav.mehta@okaxis",
        mcp_token=generate_token(24),
    )
    db.add(demo_user)
    db.flush()

    # 1. Draft scope
    draft_scope = Scope(
        user_id=demo_user.id,
        client_name="Riya Kapoor",
        client_email="riya@brewcraft.in",
        title="BrewCraft Landing Page Redesign",
        summary=(
            "Modernize the BrewCraft direct-to-consumer homepage to highlight subscription boxes, "
            "improve mobile checkout clicks, and refresh typography and product sections."
        ),
        deliverables=[
            "Responsive landing page design (desktop + mobile) in Figma",
            "Production HTML/CSS implementation with optimized images",
            "Subscription pricing comparison section and FAQ accordion",
            "Basic on-page SEO meta tags and Open Graph preview",
        ],
        exclusions=[
            "Product photography or custom illustrations",
            "E-commerce backend or payment gateway integration",
            "Blog migration or ongoing monthly maintenance",
        ],
        price=45000,
        currency="INR",
        payment_terms="50% advance to start, 50% on final handoff.",
        timeline="2 weeks from kick-off and receipt of brand assets",
        revision_rounds=2,
        status="draft",
        public_token=generate_token(24),
        created_at=now - timedelta(days=2),
    )
    db.add(draft_scope)
    db.flush()
    db.add(
        ActivityLog(
            scope_id=draft_scope.id,
            event="Scope created (draft)",
            created_at=now - timedelta(days=2),
        )
    )

    # 2. Sent scope (waiting for client approval)
    sent_scope = Scope(
        user_id=demo_user.id,
        client_name="Vikram Nair",
        client_email="vikram@finpulse.co",
        title="FinPulse Seed Pitch Deck & One-Pager",
        summary=(
            "Design a crisp 14-slide investor pitch deck and a matching 1-page PDF executive summary "
            "based on FinPulse's draft copy and financial metrics."
        ),
        deliverables=[
            "14-slide editable investor pitch deck (Google Slides + PDF)",
            "Custom visual charts for MRR growth and unit economics",
            "Matching 1-page downloadable executive summary PDF",
        ],
        exclusions=[
            "Financial modeling or copywriting from scratch",
            "Print production or physical collateral",
            "Additional slide versions for separate audiences",
        ],
        price=28000,
        currency="INR",
        payment_terms="50% upfront upon approval, 50% before final unlocked files.",
        timeline="10 business days",
        revision_rounds=2,
        status="sent",
        public_token=generate_token(24),
        created_at=now - timedelta(days=5),
        sent_at=now - timedelta(days=4),
    )
    db.add(sent_scope)
    db.flush()
    db.add_all(
        [
            ActivityLog(
                scope_id=sent_scope.id,
                event="Scope created (draft)",
                created_at=now - timedelta(days=5),
            ),
            ActivityLog(
                scope_id=sent_scope.id,
                event="Sent to client for approval",
                created_at=now - timedelta(days=4),
            ),
        ]
    )

    # 3. Approved scope with an approved change request and generated invoices
    approved_scope = Scope(
        user_id=demo_user.id,
        client_name="Ananya Sharma",
        client_email="ananya@karmayoga.in",
        title="Karma Yoga Booking Web App",
        summary=(
            "Build a lightweight web app allowing students to browse weekly yoga classes, "
            "reserve a mat, and manage their class pack schedule."
        ),
        deliverables=[
            "Public class timetable with filter by instructor and level",
            "Student booking flow with seat capacity tracking",
            "Admin view to add/cancel classes and export attendee CSV",
            "Mobile-first responsive design and deployment guide",
        ],
        exclusions=[
            "Native iOS or Android mobile apps",
            "Automated SMS/WhatsApp reminders (available as a change request)",
            "Live video streaming integration",
        ],
        price=120000,
        currency="INR",
        payment_terms="50% advance on scope approval, 50% on final delivery.",
        timeline="5 weeks from kick-off",
        revision_rounds=3,
        status="approved",
        public_token=generate_token(24),
        created_at=now - timedelta(days=20),
        sent_at=now - timedelta(days=19),
        approved_at=now - timedelta(days=18),
        approved_by_name="Ananya Sharma",
        approved_ip="203.0.113.42",
    )
    db.add(approved_scope)
    db.flush()

    approved_cr = ChangeRequest(
        scope_id=approved_scope.id,
        description="Add WhatsApp class reminder integration (24h and 2h before class start) with opt-in toggle.",
        price=18000,
        extra_days=4,
        status="approved",
        public_token=generate_token(24),
        created_at=now - timedelta(days=10),
        approved_at=now - timedelta(days=9),
        approved_by_name="Ananya Sharma",
        approved_ip="203.0.113.42",
    )
    db.add(approved_cr)
    db.flush()

    year = now.year
    inv_advance = Invoice(
        scope_id=approved_scope.id,
        user_id=demo_user.id,
        change_request_id=None,
        number=f"SL-{year}-0001",
        label="Advance",
        amount=60000,
        status="paid",
        due_date=date.today() - timedelta(days=11),
        public_token=generate_token(24),
        paid_at=now - timedelta(days=12),
        created_at=now - timedelta(days=17),
    )
    inv_final = Invoice(
        scope_id=approved_scope.id,
        user_id=demo_user.id,
        change_request_id=None,
        number=f"SL-{year}-0002",
        label="Final",
        amount=60000,
        status="unpaid",
        due_date=date.today() + timedelta(days=12),
        public_token=generate_token(24),
        created_at=now - timedelta(days=17),
    )
    inv_extra = Invoice(
        scope_id=approved_scope.id,
        user_id=demo_user.id,
        change_request_id=approved_cr.id,
        number=f"SL-{year}-0003",
        label="Extra",
        amount=18000,
        status="unpaid",
        due_date=date.today() + timedelta(days=7),
        public_token=generate_token(24),
        created_at=now - timedelta(days=8),
    )
    db.add_all([inv_advance, inv_final, inv_extra])
    db.flush()

    db.add_all(
        [
            ActivityLog(
                scope_id=approved_scope.id,
                event="Scope created (draft)",
                created_at=now - timedelta(days=20),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event="Sent to client for approval",
                created_at=now - timedelta(days=19),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event="Scope approved and locked by Ananya Sharma (IP: 203.0.113.42)",
                created_at=now - timedelta(days=18),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event=f"Invoice created: {inv_advance.number} (Advance — ₹60,000)",
                created_at=now - timedelta(days=17),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event=f"Invoice created: {inv_final.number} (Final — ₹60,000)",
                created_at=now - timedelta(days=17),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event=f"Invoice {inv_advance.number} (Advance) marked as paid (₹60,000)",
                created_at=now - timedelta(days=12),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event=f"Change request #{approved_cr.id} requested: Add WhatsApp class reminder integration (₹18,000, +4 days)",
                created_at=now - timedelta(days=10),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event=f"Change request #{approved_cr.id} approved by Ananya Sharma (IP: 203.0.113.42)",
                created_at=now - timedelta(days=9),
            ),
            ActivityLog(
                scope_id=approved_scope.id,
                event=f"Invoice created: {inv_extra.number} (Extra for CR #{approved_cr.id} — ₹18,000)",
                created_at=now - timedelta(days=8),
            ),
        ]
    )

    db.commit()
    db.refresh(demo_user)
    return demo_user
