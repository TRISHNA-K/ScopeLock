"""SQLAlchemy ORM models for ScopeLock."""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    """Naive UTC datetime so SQLite and Postgres store consistent values."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    upi_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    business_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    mcp_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)

    scopes: Mapped[list["Scope"]] = relationship(
        "Scope", back_populates="user", cascade="all, delete-orphan"
    )
    invoices: Mapped[list["Invoice"]] = relationship(
        "Invoice", back_populates="user", cascade="all, delete-orphan"
    )


class Scope(Base):
    __tablename__ = "scopes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    client_name: Mapped[str] = mapped_column(String(160), nullable=False)
    client_email: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(220), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    deliverables: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    exclusions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    price: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="INR")
    payment_terms: Mapped[str] = mapped_column(Text, nullable=False, default="")
    timeline: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    revision_rounds: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", index=True)
    public_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_by_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approved_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)

    user: Mapped["User"] = relationship("User", back_populates="scopes")
    change_requests: Mapped[list["ChangeRequest"]] = relationship(
        "ChangeRequest",
        back_populates="scope",
        cascade="all, delete-orphan",
        order_by="ChangeRequest.created_at.asc(), ChangeRequest.id.asc()",
    )
    invoices: Mapped[list["Invoice"]] = relationship(
        "Invoice",
        back_populates="scope",
        cascade="all, delete-orphan",
        order_by="Invoice.id.asc()",
    )
    activities: Mapped[list["ActivityLog"]] = relationship(
        "ActivityLog",
        back_populates="scope",
        cascade="all, delete-orphan",
        order_by="ActivityLog.created_at.desc(), ActivityLog.id.desc()",
    )

    @property
    def has_pending_changes(self) -> bool:
        return any(cr.status == "pending" for cr in self.change_requests)

    @property
    def approved_extras_total(self) -> int:
        return sum(cr.price for cr in self.change_requests if cr.status == "approved")

    @property
    def total_agreed(self) -> int:
        if self.status != "approved":
            return 0
        return self.price + self.approved_extras_total


class ChangeRequest(Base):
    __tablename__ = "change_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    scope_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("scopes.id", ondelete="CASCADE"), index=True, nullable=False
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extra_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", index=True)
    public_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_by_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approved_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)

    scope: Mapped["Scope"] = relationship("Scope", back_populates="change_requests")


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("scope_id", "change_request_id", name="uq_invoice_scope_cr"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    scope_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("scopes.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    change_request_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("change_requests.id", ondelete="SET NULL"), nullable=True
    )
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(20), nullable=False)  # Advance | Final | Extra
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="unpaid", index=True)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    public_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    scope: Mapped["Scope"] = relationship("Scope", back_populates="invoices")
    user: Mapped["User"] = relationship("User", back_populates="invoices")


class ActivityLog(Base):
    __tablename__ = "activity_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    scope_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("scopes.id", ondelete="CASCADE"), index=True, nullable=False
    )
    event: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    scope: Mapped["Scope"] = relationship("Scope", back_populates="activities")
