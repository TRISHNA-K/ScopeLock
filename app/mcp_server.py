"""Remote MCP server (Streamable HTTP, stateless_http=True, json_response=True).

Uses the official `mcp` Python SDK (v2 `MCPServer`, formerly `FastMCP`).
Every request is authenticated by the secret `/mcp/{user_token}` URL path segment.
"""
from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope as ASGIScope, Send

from app.config import BASE_URL
from app.database import SessionLocal
from app.models import Scope, User
from app import services


# Per-request authenticated context set by the /mcp/{user_token} ASGI wrapper.
_current_user_id: ContextVar[int | None] = ContextVar("scopelock_mcp_user_id", default=None)
_current_base_url: ContextVar[str] = ContextVar("scopelock_mcp_base_url", default=BASE_URL)
_session_factory_override: ContextVar[Callable[[], Session] | None] = ContextVar(
    "scopelock_mcp_session_factory", default=None
)


def set_mcp_context(
    user_id: int,
    base_url: str = "",
    session_factory: Callable[[], Session] | None = None,
) -> tuple[Any, Any, Any]:
    """Bind user context (used by ASGI auth wrapper and unit tests)."""
    t_uid = _current_user_id.set(user_id)
    t_base = _current_base_url.set((base_url or BASE_URL or "http://localhost:8000").rstrip("/"))
    t_sf = _session_factory_override.set(session_factory)
    return t_uid, t_base, t_sf


def reset_mcp_context(tokens: tuple[Any, Any, Any]) -> None:
    t_uid, t_base, t_sf = tokens
    _current_user_id.reset(t_uid)
    _current_base_url.reset(t_base)
    _session_factory_override.reset(t_sf)


def _require_user_id() -> int:
    uid = _current_user_id.get()
    if uid is None:
        raise services.DomainError("Unauthorized MCP request: missing user token.", status_code=401)
    return uid


def _open_db() -> Session:
    factory = _session_factory_override.get() or SessionLocal
    return factory()


def _url(path: str) -> str:
    base = (_current_base_url.get() or BASE_URL or "").rstrip("/")
    return f"{base}{path}" if base else path


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **payload}


def _err(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": str(exc)}


mcp = MCPServer(
    name="ScopeLock",
    title="ScopeLock",
    description=(
        "Manage freelance project scopes, lock client agreements, track change requests, "
        "and generate invoices. Agree it. Lock it. Get paid."
    ),
    instructions=(
        "Use these tools to store and manage scopes drafted from the user's conversation. "
        "Create drafts with create_scope, refine them with update_scope while draft or sent, "
        "generate a client approval link with send_scope_to_client, propose extra work on "
        "approved (locked) scopes with add_change_request, and generate Advance/Final/Extra "
        "invoices with create_invoices_from_scope."
    ),
)


@mcp.tool(
    name="create_scope",
    description=(
        "Create a new DRAFT project scope from structured details. "
        "Returns the scope_id and dashboard edit URL so the freelancer can review and edit before sending."
    ),
)
def create_scope(
    client_name: str,
    client_email: str,
    title: str,
    summary: str,
    deliverables: list[str],
    exclusions: list[str],
    price: int,
    currency: str = "INR",
    payment_terms: str = "",
    timeline: str = "",
    revision_rounds: int = 2,
) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        scope = services.create_scope(
            db,
            user_id,
            client_name=client_name,
            client_email=client_email,
            title=title,
            summary=summary,
            deliverables=deliverables,
            exclusions=exclusions,
            price=price,
            currency=currency,
            payment_terms=payment_terms,
            timeline=timeline,
            revision_rounds=revision_rounds,
        )
        return _ok(
            {
                "scope_id": scope.id,
                "status": scope.status,
                "title": scope.title,
                "client_name": scope.client_name,
                "price": scope.price,
                "currency": scope.currency,
                "edit_url": _url(f"/scopes/{scope.id}"),
            }
        )
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="update_scope",
    description=(
        "Update fields on a draft or sent scope. Allowed keys in `fields`: "
        "client_name, client_email, title, summary, deliverables, exclusions, price, "
        "currency, payment_terms, timeline, revision_rounds. "
        "Editing a 'sent' scope reverts it to 'draft' and invalidates its old approval link. "
        "Approved scopes are LOCKED and cannot be updated — use add_change_request instead."
    ),
)
def update_scope(scope_id: int, fields: dict[str, Any]) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        scope, reverted = services.update_scope(db, user_id, scope_id, fields)
        payload: dict[str, Any] = {
            "scope_id": scope.id,
            "status": scope.status,
            "reverted_to_draft": reverted,
            "edit_url": _url(f"/scopes/{scope.id}"),
        }
        if reverted:
            payload["note"] = (
                "Because this scope was already sent, editing reverted it to draft and "
                "invalidated the previous client approval link. Call send_scope_to_client "
                "when ready to share the new link."
            )
        return _ok(payload)
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="send_scope_to_client",
    description=(
        "Mark a draft scope as 'sent' and return the public client approval URL. "
        "If already sent, returns the active approval URL."
    ),
)
def send_scope_to_client(scope_id: int) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        scope = services.send_scope_to_client(db, user_id, scope_id)
        return _ok(
            {
                "scope_id": scope.id,
                "status": scope.status,
                "approval_url": _url(f"/s/{scope.public_token}"),
                "edit_url": _url(f"/scopes/{scope.id}"),
            }
        )
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="add_change_request",
    description=(
        "Add a change request for extra work on an APPROVED (locked) scope. "
        "Returns the change_request_id and the public client approval URL for the extra work."
    ),
)
def add_change_request(
    scope_id: int,
    description: str,
    price: int,
    extra_days: int = 0,
) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        cr = services.add_change_request(db, user_id, scope_id, description, price, extra_days)
        return _ok(
            {
                "scope_id": cr.scope_id,
                "change_request_id": cr.id,
                "status": cr.status,
                "price": cr.price,
                "extra_days": cr.extra_days,
                "approval_url": _url(f"/c/{cr.public_token}"),
                "scope_url": _url(f"/scopes/{cr.scope_id}"),
            }
        )
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="list_scopes",
    description=(
        "List the freelancer's scopes with id, client, title, price, status, and dates. "
        "Optional `status` filter: 'draft', 'sent', or 'approved'."
    ),
)
def list_scopes(status: str | None = None) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        scopes = services.list_user_scopes(db, user_id, status=status)
        items = [
            {
                "id": s.id,
                "client": s.client_name,
                "title": s.title,
                "price": s.price,
                "currency": s.currency,
                "status": s.status,
                "has_pending_changes": s.has_pending_changes,
                "created_at": services.format_dt(s.created_at),
                "sent_at": services.format_dt(s.sent_at),
                "approved_at": services.format_dt(s.approved_at),
                "edit_url": _url(f"/scopes/{s.id}"),
            }
            for s in scopes
        ]
        return _ok({"count": len(items), "scopes": items})
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="get_scope",
    description="Get full details of a single scope including deliverables, exclusions, change requests, and invoices.",
)
def get_scope(scope_id: int) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        s = services.get_user_scope(db, user_id, scope_id)
        return _ok(
            {
                "id": s.id,
                "client_name": s.client_name,
                "client_email": s.client_email,
                "title": s.title,
                "summary": s.summary,
                "deliverables": list(s.deliverables or []),
                "exclusions": list(s.exclusions or []),
                "price": s.price,
                "currency": s.currency,
                "payment_terms": s.payment_terms,
                "timeline": s.timeline,
                "revision_rounds": s.revision_rounds,
                "status": s.status,
                "locked": s.status == "approved",
                "edit_url": _url(f"/scopes/{s.id}"),
                "approval_url": _url(f"/s/{s.public_token}") if s.status in ("sent", "approved") else None,
                "created_at": services.format_dt(s.created_at),
                "sent_at": services.format_dt(s.sent_at),
                "approved_at": services.format_dt(s.approved_at),
                "approved_by_name": s.approved_by_name,
                "change_requests": [
                    {
                        "id": cr.id,
                        "description": cr.description,
                        "price": cr.price,
                        "extra_days": cr.extra_days,
                        "status": cr.status,
                        "approval_url": _url(f"/c/{cr.public_token}"),
                        "created_at": services.format_dt(cr.created_at),
                        "approved_at": services.format_dt(cr.approved_at),
                    }
                    for cr in s.change_requests
                ],
                "invoices": [
                    {
                        "id": inv.id,
                        "number": inv.number,
                        "label": inv.label,
                        "amount": inv.amount,
                        "status": inv.status,
                        "due_date": inv.due_date.isoformat(),
                        "invoice_url": _url(f"/i/{inv.public_token}"),
                        "paid_at": services.format_dt(inv.paid_at),
                    }
                    for inv in s.invoices
                ],
            }
        )
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="create_invoices_from_scope",
    description=(
        "Generate invoices for an APPROVED scope: an Advance invoice and Final invoice from the "
        "locked price (split by `advance_percent`, default 50), plus one Extra invoice per APPROVED "
        "change request. Safe to call repeatedly — never duplicates existing invoices."
    ),
)
def create_invoices_from_scope(scope_id: int, advance_percent: int = 50) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        result = services.create_invoices_from_scope(db, user_id, scope_id, advance_percent)
        scope = db.get(Scope, scope_id)
        currency = scope.currency if scope else "INR"
        return _ok(
            {
                "scope_id": scope_id,
                "currency": currency,
                "created_count": len(result["created"]),
                "invoices": [
                    {
                        "id": inv.id,
                        "number": inv.number,
                        "label": inv.label,
                        "amount": inv.amount,
                        "status": inv.status,
                        "due_date": inv.due_date.isoformat(),
                        "invoice_url": _url(f"/i/{inv.public_token}"),
                    }
                    for inv in result["all"]
                ],
            }
        )
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


@mcp.tool(
    name="list_invoices",
    description=(
        "List the freelancer's invoices with amounts, due dates, links, and paid status. "
        "Optional `status` filter: 'unpaid' or 'paid'."
    ),
)
def list_invoices(status: str | None = None) -> dict[str, Any]:
    db = _open_db()
    try:
        user_id = _require_user_id()
        invoices = services.list_user_invoices(db, user_id, status=status)
        items = [
            {
                "id": inv.id,
                "number": inv.number,
                "scope_id": inv.scope_id,
                "scope_title": inv.scope.title,
                "client": inv.scope.client_name,
                "label": inv.label,
                "amount": inv.amount,
                "currency": inv.scope.currency,
                "status": inv.status,
                "due_date": inv.due_date.isoformat(),
                "paid_at": services.format_dt(inv.paid_at),
                "invoice_url": _url(f"/i/{inv.public_token}"),
            }
            for inv in invoices
        ]
        return _ok({"count": len(items), "invoices": items})
    except services.DomainError as exc:
        return _err(exc)
    finally:
        db.close()


# Build the Streamable HTTP ASGI sub-app once so `mcp.session_manager` is initialized
# and managed inside FastAPI's lifespan handler.
mcp_http_app = mcp.streamable_http_app(
    streamable_http_path="/",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _derive_base_url_from_scope(asgi_scope: ASGIScope) -> str:
    if BASE_URL:
        return BASE_URL
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in asgi_scope.get("headers", [])}
    proto = headers.get("x-forwarded-proto") or asgi_scope.get("scheme") or "http"
    proto = proto.split(",", 1)[0].strip()
    host = headers.get("x-forwarded-host") or headers.get("host") or "localhost:8000"
    host = host.split(",", 1)[0].strip()
    return f"{proto}://{host}"


class TokenAuthenticatedMCPASGI:
    """ASGI handler for /mcp/{user_token} without trailing-slash redirects."""

    def __init__(self, inner_app):
        self.inner_app = inner_app

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.inner_app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        token = scope.get("path_params", {}).get("user_token", "").strip()
        if not token and path.startswith("/mcp/"):
            token = path[len("/mcp/") :].strip("/").split("/", 1)[0]

        if not token:
            resp = JSONResponse({"error": "Missing MCP token."}, status_code=401)
            await resp(scope, receive, send)
            return

        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.mcp_token == token))
            user_id = user.id if user else None
        finally:
            db.close()

        if user_id is None:
            resp = JSONResponse({"error": "Invalid MCP token."}, status_code=401)
            await resp(scope, receive, send)
            return

        base_url = _derive_base_url_from_scope(scope)
        ctx_tokens = set_mcp_context(user_id=user_id, base_url=base_url)

        # Rewrite path to "/" so FastMCP's streamable_http_path="/" matches directly.
        rewritten = dict(scope)
        rewritten["path"] = "/"
        rewritten["raw_path"] = b"/"
        rewritten["root_path"] = ""

        # Ensure Accept header allows JSON/SSE cleanly for basic clients sending */*
        try:
            await self.inner_app(rewritten, receive, send)
        finally:
            reset_mcp_context(ctx_tokens)


mcp_token_asgi = TokenAuthenticatedMCPASGI(mcp_http_app)


def extract_tool_result(result: Any) -> dict[str, Any]:
    """Helper to parse MCP tool output into a dict for tests/scripts."""
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        return json.loads(result)
    return {"value": result}
