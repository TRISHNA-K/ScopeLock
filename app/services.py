"""Core business logic shared by both FastAPI web routes and MCP tools."""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
from io import BytesIO
import re
from typing import Any
from urllib.parse import urlencode

import qrcode
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import ActivityLog, ChangeRequest, Invoice, Scope, User, utcnow
from app.security import generate_token, hash_password


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ALLOWED_SCOPE_STATUSES = {"draft", "sent", "approved"}
ALLOWED_INVOICE_STATUSES = {"unpaid", "paid"}
ALLOWED_UPDATE_FIELDS = {
    "client_name",
    "client_email",
    "title",
    "summary",
    "deliverables",
    "exclusions",
    "price",
    "currency",
    "payment_terms",
    "timeline",
    "revision_rounds",
}


class DomainError(Exception):
    """Base error for user-facing validation and rule failures."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class NotFoundError(DomainError):
    def __init__(self, message: str = "Not found."):
        super().__init__(message, status_code=404)


class ScopeLockedError(DomainError):
    def __init__(
        self,
        message: str = (
            "This scope is approved and locked. Core fields cannot be edited — "
            "use add_change_request to propose extra work."
        ),
    ):
        super().__init__(message, status_code=409)


def _clean_str_list(items: Any, field_name: str) -> list[str]:
    if items is None:
        return []
    if not isinstance(items, list):
        raise DomainError(f"{field_name} must be a list of strings.")
    cleaned: list[str] = []
    for item in items:
        text = str(item).strip()
        if text:
            if len(text) > 500:
                raise DomainError(f"Each item in {field_name} must be 500 characters or fewer.")
            cleaned.append(text)
    if len(cleaned) > 100:
        raise DomainError(f"{field_name} cannot have more than 100 items.")
    return cleaned


def _clean_email(email: str) -> str:
    value = (email or "").strip().lower()
    if value and not EMAIL_RE.match(value):
        raise DomainError("Please enter a valid email address.")
    if len(value) > 255:
        raise DomainError("Email address is too long.")
    return value


def _clean_int(value: Any, field_name: str, minimum: int = 0, maximum: int = 100_000_000) -> int:
    try:
        if isinstance(value, bool):
            raise ValueError("bool not allowed")
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise DomainError(f"{field_name} must be a whole number.") from exc
    if parsed < minimum or parsed > maximum:
        raise DomainError(f"{field_name} must be between {minimum} and {maximum:,}.")
    return parsed


def format_money(amount: int, currency: str = "INR") -> str:
    """Format integer currency amount nicely (Indian grouping for INR)."""
    cur = (currency or "INR").upper()
    sign = "-" if amount < 0 else ""
    num = abs(int(amount))
    if cur == "INR":
        s = str(num)
        if len(s) > 3:
            last3 = s[-3:]
            rest = s[:-3]
            groups: list[str] = []
            while len(rest) > 2:
                groups.append(rest[-2:])
                rest = rest[:-2]
            if rest:
                groups.append(rest)
            groups.reverse()
            s = ",".join(groups) + "," + last3
        return f"{sign}₹{s}"
    symbols = {"USD": "$", "EUR": "€", "GBP": "£"}
    sym = symbols.get(cur, f"{cur} ")
    return f"{sign}{sym}{num:,}"


def format_dt(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.strftime("%d %b %Y, %H:%M UTC")


def log_activity(db: Session, scope_id: int, event: str) -> ActivityLog:
    entry = ActivityLog(scope_id=scope_id, event=event[:500], created_at=utcnow())
    db.add(entry)
    return entry


def create_user(
    db: Session,
    email: str,
    password: str,
    name: str,
    business_name: str = "",
    upi_id: str = "",
) -> User:
    clean_email = _clean_email(email)
    if not clean_email:
        raise DomainError("Email is required.")
    if len(password or "") < 8:
        raise DomainError("Password must be at least 8 characters long.")
    clean_name = (name or "").strip()
    if not clean_name:
        raise DomainError("Name is required.")
    if len(clean_name) > 120:
        raise DomainError("Name must be 120 characters or fewer.")

    existing = db.scalar(select(User).where(User.email == clean_email))
    if existing:
        raise DomainError("An account with this email already exists.", status_code=409)

    user = User(
        email=clean_email,
        password_hash=hash_password(password),
        name=clean_name,
        business_name=(business_name or "").strip()[:160],
        upi_id=(upi_id or "").strip()[:120],
        mcp_token=generate_token(24),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def update_user_profile(
    db: Session, user: User, name: str, business_name: str, upi_id: str
) -> User:
    clean_name = (name or "").strip()
    if not clean_name:
        raise DomainError("Display name is required.")
    clean_biz = (business_name or "").strip()
    clean_upi = (upi_id or "").strip()
    if clean_upi and ("@" not in clean_upi or " " in clean_upi):
        raise DomainError("UPI ID should look like yourname@bank.")
    user.name = clean_name[:120]
    user.business_name = clean_biz[:160]
    user.upi_id = clean_upi[:120]
    db.commit()
    db.refresh(user)
    return user


def get_user_scope(db: Session, user_id: int, scope_id: int) -> Scope:
    stmt = (
        select(Scope)
        .where(Scope.id == scope_id, Scope.user_id == user_id)
        .options(
            selectinload(Scope.change_requests),
            selectinload(Scope.invoices),
            selectinload(Scope.activities),
        )
    )
    scope = db.scalar(stmt)
    if not scope:
        raise NotFoundError(f"Scope #{scope_id} not found.")
    return scope


def create_scope(
    db: Session,
    user_id: int,
    *,
    client_name: str,
    client_email: str = "",
    title: str,
    summary: str = "",
    deliverables: list[str] | None = None,
    exclusions: list[str] | None = None,
    price: int = 0,
    currency: str = "INR",
    payment_terms: str = "",
    timeline: str = "",
    revision_rounds: int = 2,
) -> Scope:
    c_name = (client_name or "").strip()
    if not c_name:
        raise DomainError("Client name is required.")
    s_title = (title or "").strip()
    if not s_title:
        raise DomainError("Scope title is required.")
    c_email = _clean_email(client_email)
    s_currency = (currency or "INR").strip().upper()[:10] or "INR"
    s_price = _clean_int(price, "Price", minimum=0)
    s_revisions = _clean_int(revision_rounds, "Revision rounds", minimum=0, maximum=100)
    clean_deliverables = _clean_str_list(deliverables or [], "Deliverables")
    clean_exclusions = _clean_str_list(exclusions or [], "Exclusions")

    scope = Scope(
        user_id=user_id,
        client_name=c_name[:160],
        client_email=c_email,
        title=s_title[:220],
        summary=(summary or "").strip()[:5000],
        deliverables=clean_deliverables,
        exclusions=clean_exclusions,
        price=s_price,
        currency=s_currency,
        payment_terms=(payment_terms or "").strip()[:2000],
        timeline=(timeline or "").strip()[:200],
        revision_rounds=s_revisions,
        status="draft",
        public_token=generate_token(24),
        created_at=utcnow(),
    )
    db.add(scope)
    db.flush()
    log_activity(db, scope.id, "Scope created (draft)")
    db.commit()
    db.refresh(scope)
    return scope


def update_scope(
    db: Session,
    user_id: int,
    scope_id: int,
    fields: dict[str, Any],
) -> tuple[Scope, bool]:
    """Update allowed fields on a non-approved scope.

    Returns (scope, reverted_from_sent).
    """
    scope = get_user_scope(db, user_id, scope_id)
    if scope.status == "approved":
        raise ScopeLockedError()
    if not isinstance(fields, dict) or not fields:
        raise DomainError("No fields provided to update.")

    unknown = sorted(set(fields.keys()) - ALLOWED_UPDATE_FIELDS)
    if unknown:
        raise DomainError(
            f"Unsupported field(s): {', '.join(unknown)}. "
            f"Allowed fields: {', '.join(sorted(ALLOWED_UPDATE_FIELDS))}."
        )

    changed_fields: list[str] = []

    if "client_name" in fields:
        val = str(fields["client_name"] or "").strip()
        if not val:
            raise DomainError("Client name cannot be empty.")
        if val[:160] != scope.client_name:
            scope.client_name = val[:160]
            changed_fields.append("client_name")

    if "client_email" in fields:
        val = _clean_email(str(fields["client_email"] or ""))
        if val != scope.client_email:
            scope.client_email = val
            changed_fields.append("client_email")

    if "title" in fields:
        val = str(fields["title"] or "").strip()
        if not val:
            raise DomainError("Title cannot be empty.")
        if val[:220] != scope.title:
            scope.title = val[:220]
            changed_fields.append("title")

    if "summary" in fields:
        val = str(fields["summary"] or "").strip()[:5000]
        if val != scope.summary:
            scope.summary = val
            changed_fields.append("summary")

    if "deliverables" in fields:
        val = _clean_str_list(fields["deliverables"], "Deliverables")
        if val != list(scope.deliverables or []):
            scope.deliverables = val
            changed_fields.append("deliverables")

    if "exclusions" in fields:
        val = _clean_str_list(fields["exclusions"], "Exclusions")
        if val != list(scope.exclusions or []):
            scope.exclusions = val
            changed_fields.append("exclusions")

    if "price" in fields:
        val = _clean_int(fields["price"], "Price", minimum=0)
        if val != scope.price:
            scope.price = val
            changed_fields.append("price")

    if "currency" in fields:
        val = str(fields["currency"] or "INR").strip().upper()[:10] or "INR"
        if val != scope.currency:
            scope.currency = val
            changed_fields.append("currency")

    if "payment_terms" in fields:
        val = str(fields["payment_terms"] or "").strip()[:2000]
        if val != scope.payment_terms:
            scope.payment_terms = val
            changed_fields.append("payment_terms")

    if "timeline" in fields:
        val = str(fields["timeline"] or "").strip()[:200]
        if val != scope.timeline:
            scope.timeline = val
            changed_fields.append("timeline")

    if "revision_rounds" in fields:
        val = _clean_int(fields["revision_rounds"], "Revision rounds", minimum=0, maximum=100)
        if val != scope.revision_rounds:
            scope.revision_rounds = val
            changed_fields.append("revision_rounds")

    reverted_from_sent = False
    if changed_fields:
        if scope.status == "sent":
            scope.status = "draft"
            scope.sent_at = None
            scope.public_token = generate_token(24)
            reverted_from_sent = True
            log_activity(
                db,
                scope.id,
                f"Scope edited ({', '.join(changed_fields)}) while sent — reverted to draft and prior approval link invalidated",
            )
        else:
            log_activity(db, scope.id, f"Scope edited ({', '.join(changed_fields)})")
        db.commit()
        db.refresh(scope)

    return scope, reverted_from_sent


def send_scope_to_client(db: Session, user_id: int, scope_id: int) -> Scope:
    scope = get_user_scope(db, user_id, scope_id)
    if scope.status == "approved":
        raise ScopeLockedError("This scope is already approved and locked.")
    if scope.status == "draft":
        scope.status = "sent"
        scope.sent_at = utcnow()
        log_activity(db, scope.id, "Sent to client for approval")
        db.commit()
        db.refresh(scope)
    return scope


def approve_scope_by_token(
    db: Session,
    public_token: str,
    approver_name: str,
    client_ip: str,
) -> tuple[Scope, bool]:
    """Approve and lock a sent scope. Returns (scope, newly_approved)."""
    scope = db.scalar(
        select(Scope)
        .where(Scope.public_token == public_token)
        .options(selectinload(Scope.activities))
    )
    if not scope:
        raise NotFoundError("This agreement link is invalid or has been replaced by a newer draft.")
    if scope.status == "approved":
        return scope, False
    if scope.status != "sent":
        raise DomainError(
            "This scope is still in draft and not yet open for approval. Please contact the freelancer for an updated link.",
            status_code=409,
        )

    clean_name = (approver_name or "").strip()
    if len(clean_name) < 2:
        raise DomainError("Please type your full name to approve and lock this scope.")
    if len(clean_name) > 160:
        raise DomainError("Approver name is too long.")

    scope.status = "approved"
    scope.approved_at = utcnow()
    scope.approved_by_name = clean_name
    scope.approved_ip = (client_ip or "unknown")[:64]
    log_activity(
        db,
        scope.id,
        f"Scope approved and locked by {clean_name} (IP: {scope.approved_ip})",
    )
    db.commit()
    db.refresh(scope)
    return scope, True


def add_change_request(
    db: Session,
    user_id: int,
    scope_id: int,
    description: str,
    price: int,
    extra_days: int = 0,
) -> ChangeRequest:
    scope = get_user_scope(db, user_id, scope_id)
    if scope.status != "approved":
        raise DomainError(
            "Change requests can only be added to an approved (locked) scope. "
            "Edit this scope directly while it is in draft or sent status.",
            status_code=409,
        )
    desc = (description or "").strip()
    if not desc:
        raise DomainError("Please describe the extra work for this change request.")
    if len(desc) > 2000:
        raise DomainError("Description must be 2,000 characters or fewer.")
    cr_price = _clean_int(price, "Change request price", minimum=0)
    cr_days = _clean_int(extra_days, "Extra days", minimum=0, maximum=3650)

    cr = ChangeRequest(
        scope_id=scope.id,
        description=desc,
        price=cr_price,
        extra_days=cr_days,
        status="pending",
        public_token=generate_token(24),
        created_at=utcnow(),
    )
    db.add(cr)
    db.flush()
    log_activity(
        db,
        scope.id,
        f"Change request #{cr.id} requested: {desc[:80]} ({format_money(cr_price, scope.currency)}, +{cr_days} days)",
    )
    db.commit()
    db.refresh(cr)
    return cr


def decide_change_request_by_token(
    db: Session,
    public_token: str,
    action: str,
    approver_name: str,
    client_ip: str,
) -> tuple[ChangeRequest, bool]:
    cr = db.scalar(
        select(ChangeRequest)
        .where(ChangeRequest.public_token == public_token)
        .options(selectinload(ChangeRequest.scope))
    )
    if not cr:
        raise NotFoundError("This change request link is invalid.")
    if cr.status != "pending":
        return cr, False

    norm_action = (action or "").strip().lower()
    if norm_action not in ("approve", "reject", "decline"):
        raise DomainError("Invalid action. Expected approve or decline.")

    clean_ip = (client_ip or "unknown")[:64]
    clean_name = (approver_name or "").strip()[:160]

    if norm_action == "approve":
        if len(clean_name) < 2:
            raise DomainError("Please type your full name to approve this change request.")
        cr.status = "approved"
        cr.approved_at = utcnow()
        cr.approved_by_name = clean_name
        cr.approved_ip = clean_ip
        log_activity(
            db,
            cr.scope_id,
            f"Change request #{cr.id} approved by {clean_name} (IP: {clean_ip})",
        )
    else:
        cr.status = "rejected"
        cr.approved_at = utcnow()
        cr.approved_by_name = clean_name or "Client"
        cr.approved_ip = clean_ip
        log_activity(
            db,
            cr.scope_id,
            f"Change request #{cr.id} declined by {cr.approved_by_name} (IP: {clean_ip})",
        )

    db.commit()
    db.refresh(cr)
    return cr, True


def _next_invoice_number(db: Session) -> str:
    year = utcnow().year
    prefix = f"SL-{year}-"
    existing_numbers = db.scalars(
        select(Invoice.number).where(Invoice.number.like(f"{prefix}%"))
    ).all()
    max_seq = 0
    for num in existing_numbers:
        suffix = num[len(prefix) :]
        if suffix.isdigit():
            max_seq = max(max_seq, int(suffix))
    return f"{prefix}{max_seq + 1:04d}"


def create_invoices_from_scope(
    db: Session,
    user_id: int,
    scope_id: int,
    advance_percent: int = 50,
) -> dict[str, list[Invoice]]:
    """Idempotently generate Advance, Final, and per-approved-ChangeRequest Extra invoices."""
    scope = get_user_scope(db, user_id, scope_id)
    if scope.status != "approved":
        raise DomainError(
            "Invoices can only be generated from an approved (locked) scope.",
            status_code=409,
        )
    pct = _clean_int(advance_percent, "Advance percent", minimum=1, maximum=100)

    today = date.today()
    created: list[Invoice] = []
    existing_invoices = list(scope.invoices)

    has_advance = any(inv.label == "Advance" for inv in existing_invoices)
    has_final = any(inv.label == "Final" for inv in existing_invoices)
    extra_cr_ids = {inv.change_request_id for inv in existing_invoices if inv.label == "Extra" and inv.change_request_id is not None}

    advance_amount = round(scope.price * pct / 100)
    final_amount = scope.price - advance_amount

    if not has_advance and advance_amount > 0:
        inv = Invoice(
            scope_id=scope.id,
            user_id=user_id,
            change_request_id=None,
            number=_next_invoice_number(db),
            label="Advance",
            amount=advance_amount,
            status="unpaid",
            due_date=today + timedelta(days=7),
            public_token=generate_token(24),
            created_at=utcnow(),
        )
        db.add(inv)
        db.flush()
        log_activity(db, scope.id, f"Invoice created: {inv.number} (Advance — {format_money(inv.amount, scope.currency)})")
        created.append(inv)
        existing_invoices.append(inv)

    if not has_final and final_amount > 0:
        inv = Invoice(
            scope_id=scope.id,
            user_id=user_id,
            change_request_id=None,
            number=_next_invoice_number(db),
            label="Final",
            amount=final_amount,
            status="unpaid",
            due_date=today + timedelta(days=30),
            public_token=generate_token(24),
            created_at=utcnow(),
        )
        db.add(inv)
        db.flush()
        log_activity(db, scope.id, f"Invoice created: {inv.number} (Final — {format_money(inv.amount, scope.currency)})")
        created.append(inv)
        existing_invoices.append(inv)

    for cr in scope.change_requests:
        if cr.status == "approved" and cr.id not in extra_cr_ids and cr.price > 0:
            inv = Invoice(
                scope_id=scope.id,
                user_id=user_id,
                change_request_id=cr.id,
                number=_next_invoice_number(db),
                label="Extra",
                amount=cr.price,
                status="unpaid",
                due_date=today + timedelta(days=14),
                public_token=generate_token(24),
                created_at=utcnow(),
            )
            db.add(inv)
            db.flush()
            log_activity(
                db,
                scope.id,
                f"Invoice created: {inv.number} (Extra for CR #{cr.id} — {format_money(inv.amount, scope.currency)})",
            )
            created.append(inv)
            existing_invoices.append(inv)

    if created:
        db.commit()
        for inv in created:
            db.refresh(inv)

    return {"created": created, "all": existing_invoices}


def mark_invoice_paid(db: Session, user_id: int, invoice_id: int) -> Invoice:
    inv = db.scalar(
        select(Invoice)
        .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
        .options(selectinload(Invoice.scope))
    )
    if not inv:
        raise NotFoundError(f"Invoice #{invoice_id} not found.")
    if inv.status != "paid":
        inv.status = "paid"
        inv.paid_at = utcnow()
        log_activity(
            db,
            inv.scope_id,
            f"Invoice {inv.number} ({inv.label}) marked as paid ({format_money(inv.amount, inv.scope.currency)})",
        )
        db.commit()
        db.refresh(inv)
    return inv


def list_user_scopes(db: Session, user_id: int, status: str | None = None) -> list[Scope]:
    stmt = (
        select(Scope)
        .where(Scope.user_id == user_id)
        .options(selectinload(Scope.change_requests), selectinload(Scope.invoices))
        .order_by(Scope.created_at.desc(), Scope.id.desc())
    )
    if status:
        norm = status.strip().lower()
        if norm not in ALLOWED_SCOPE_STATUSES:
            raise DomainError("Status must be one of: draft, sent, approved.")
        stmt = stmt.where(Scope.status == norm)
    return list(db.scalars(stmt).all())


def list_user_invoices(db: Session, user_id: int, status: str | None = None) -> list[Invoice]:
    stmt = (
        select(Invoice)
        .where(Invoice.user_id == user_id)
        .options(selectinload(Invoice.scope))
        .order_by(Invoice.id.desc())
    )
    if status:
        norm = status.strip().lower()
        if norm not in ALLOWED_INVOICE_STATUSES:
            raise DomainError("Status must be one of: unpaid, paid.")
        stmt = stmt.where(Invoice.status == norm)
    return list(db.scalars(stmt).all())


def dashboard_totals(scopes: list[Scope], invoices: list[Invoice]) -> dict[str, int]:
    agreed = sum(s.total_agreed for s in scopes)
    invoiced = sum(i.amount for i in invoices)
    paid = sum(i.amount for i in invoices if i.status == "paid")
    return {
        "agreed": agreed,
        "invoiced": invoiced,
        "paid": paid,
        "unpaid": invoiced - paid,
    }


def build_upi_link(upi_id: str, amount: int, currency: str = "INR", payee_name: str = "", note: str = "") -> str:
    clean_upi = (upi_id or "").strip()
    if not clean_upi:
        return ""
    params = {
        "pa": clean_upi,
        "am": str(int(amount)),
        "cu": (currency or "INR").upper(),
    }
    if payee_name:
        params["pn"] = payee_name.strip()[:80]
    if note:
        params["tn"] = note.strip()[:80]
    return f"upi://pay?{urlencode(params)}"


def generate_qr_data_uri(payload: str) -> str:
    if not payload:
        return ""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#111827", back_color="#ffffff")
    buffer = BytesIO()
    img.save(buffer, format="PNG")
    b64 = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"
