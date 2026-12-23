"""FastAPI web application and mounted remote MCP server for ScopeLock."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from starlette.routing import Route

from app import services
from app.config import (
    BASE_URL,
    COOKIE_SECURE,
    DEMO_EMAIL,
    DEMO_PASSWORD,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
)
from app.database import SessionLocal, get_db, init_db
from app.mcp_server import mcp, mcp_token_asgi
from app.models import ChangeRequest, Invoice, Scope, User
from app.security import (
    decode_session,
    encode_session,
    generate_token,
    make_public_csrf_token,
    public_rate_limiter,
    verify_csrf_token,
    verify_password,
    verify_public_csrf_token,
)
from app.seed import seed_demo_data


ROOT_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(ROOT_DIR / "templates"))
templates.env.filters["money"] = services.format_money
templates.env.filters["dt"] = services.format_dt

NOTICE_MESSAGES = {
    "created": ("success", "Draft scope created. Review the details and send it when ready."),
    "saved": ("success", "Changes saved."),
    "reverted": (
        "warning",
        "Changes saved. Because this scope was already sent, it has been reverted to draft and the previous client link is now invalid.",
    ),
    "sent": ("success", "Scope is now marked as Sent. Copy the approval link below and share it with your client."),
    "cr_added": ("success", "Change request created. Share its approval link with your client."),
    "invoices_created": ("success", "Invoices generated from the locked scope."),
    "invoices_exists": ("info", "All eligible invoices already exist — no duplicates were created."),
    "paid": ("success", "Invoice marked as paid."),
    "profile_saved": ("success", "Business profile and UPI details saved."),
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seed_demo_data(db)
    finally:
        db.close()

    async with mcp.session_manager.run():
        yield


app = FastAPI(title="ScopeLock", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=str(ROOT_DIR / "static")), name="static")

# Mount Streamable HTTP MCP handler at both /mcp/{user_token} and /mcp/{user_token}/
# using Starlette Route directly so there are NO 307 trailing-slash redirects.
app.router.routes.append(
    Route(
        "/mcp/{user_token}",
        endpoint=mcp_token_asgi,
        methods=["GET", "POST", "DELETE"],
    )
)
app.router.routes.append(
    Route(
        "/mcp/{user_token}/",
        endpoint=mcp_token_asgi,
        methods=["GET", "POST", "DELETE"],
    )
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


# ---------------------------------------------------------------------------
# Request & session helpers
# ---------------------------------------------------------------------------

def _get_base_url(request: Request) -> str:
    if BASE_URL:
        return BASE_URL
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",", 1)[0].strip()
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost:8000"))
    host = host.split(",", 1)[0].strip()
    return f"{proto}://{host}"


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",", 1)[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",", 1)[0].strip()
    return COOKIE_SECURE or proto.lower() == "https"


def _get_session(request: Request) -> dict[str, Any]:
    data = decode_session(request.cookies.get(SESSION_COOKIE_NAME))
    return data if data else {}


def _set_session_cookie(response: Response, request: Request, data: dict[str, Any]) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=encode_session(data),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def _get_current_user(request: Request, db: Session) -> tuple[User | None, dict[str, Any]]:
    sess = _get_session(request)
    uid = sess.get("user_id")
    if not uid:
        return None, sess
    user = db.get(User, int(uid))
    if not user:
        return None, {}
    return user, sess


def _ensure_csrf(sess: dict[str, Any]) -> tuple[str, bool]:
    token = sess.get("csrf")
    if token:
        return str(token), False
    token = generate_token(24)
    sess["csrf"] = token
    return token, True


def _render_error(
    request: Request,
    status_code: int,
    title: str,
    message: str,
    user: User | None = None,
    csrf_token: str = "",
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="error.html",
        context={
            "title": title,
            "message": message,
            "status_code": status_code,
            "user": user,
            "csrf_token": csrf_token,
        },
        status_code=status_code,
    )


def _notice_from_query(request: Request) -> tuple[str, str] | None:
    key = request.query_params.get("ok", "")
    return NOTICE_MESSAGES.get(key)


def _parse_list_field(form_values: list[str], fallback_text: str) -> list[str]:
    if form_values:
        return [v.strip() for v in form_values if v.strip()]
    if fallback_text:
        return [line.strip() for line in fallback_text.splitlines() if line.strip()]
    return []


# ---------------------------------------------------------------------------
# Health & Landing
# ---------------------------------------------------------------------------

@app.get("/health")
def health_check() -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "scopelock"})


@app.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if user:
        return RedirectResponse(url="/dashboard", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={"user": None, "csrf_token": ""},
    )


# ---------------------------------------------------------------------------
# Auth: /signup, /login, /logout
# ---------------------------------------------------------------------------

@app.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if user:
        return RedirectResponse(url="/dashboard", status_code=302)
    csrf, created = _ensure_csrf(sess)
    resp = templates.TemplateResponse(
        request=request,
        name="auth_signup.html",
        context={"csrf_token": csrf, "error": None, "form": {}, "user": None},
    )
    if created:
        _set_session_cookie(resp, request, sess)
    return resp


@app.post("/signup", response_class=HTMLResponse)
def signup_submit(
    request: Request,
    name: str = Form(""),
    email: str = Form(""),
    business_name: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    sess = _get_session(request)
    if not verify_csrf_token(sess.get("csrf"), csrf_token):
        csrf, _ = _ensure_csrf(sess)
        resp = templates.TemplateResponse(
            request=request,
            name="auth_signup.html",
            context={
                "csrf_token": csrf,
                "error": "Your session expired. Please submit the form again.",
                "form": {"name": name, "email": email, "business_name": business_name},
                "user": None,
            },
            status_code=403,
        )
        _set_session_cookie(resp, request, sess)
        return resp

    try:
        user = services.create_user(
            db,
            email=email,
            password=password,
            name=name,
            business_name=business_name,
        )
    except services.DomainError as exc:
        return templates.TemplateResponse(
            request=request,
            name="auth_signup.html",
            context={
                "csrf_token": sess.get("csrf", ""),
                "error": exc.message,
                "form": {"name": name, "email": email, "business_name": business_name},
                "user": None,
            },
            status_code=exc.status_code,
        )

    new_sess = {"user_id": user.id, "csrf": generate_token(24)}
    resp = RedirectResponse(url="/dashboard", status_code=303)
    _set_session_cookie(resp, request, new_sess)
    return resp


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if user:
        return RedirectResponse(url="/dashboard", status_code=302)
    csrf, created = _ensure_csrf(sess)
    resp = templates.TemplateResponse(
        request=request,
        name="auth_login.html",
        context={
            "csrf_token": csrf,
            "error": None,
            "email": "",
            "user": None,
            "demo_email": DEMO_EMAIL,
            "demo_password": DEMO_PASSWORD,
        },
    )
    if created:
        _set_session_cookie(resp, request, sess)
    return resp


@app.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    sess = _get_session(request)
    if not verify_csrf_token(sess.get("csrf"), csrf_token):
        csrf, _ = _ensure_csrf(sess)
        resp = templates.TemplateResponse(
            request=request,
            name="auth_login.html",
            context={
                "csrf_token": csrf,
                "error": "Your session expired. Please try logging in again.",
                "email": email,
                "user": None,
                "demo_email": DEMO_EMAIL,
                "demo_password": DEMO_PASSWORD,
            },
            status_code=403,
        )
        _set_session_cookie(resp, request, sess)
        return resp

    clean_email = (email or "").strip().lower()
    user = db.scalar(select(User).where(User.email == clean_email))
    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            request=request,
            name="auth_login.html",
            context={
                "csrf_token": sess.get("csrf", ""),
                "error": "Invalid email or password.",
                "email": clean_email,
                "user": None,
                "demo_email": DEMO_EMAIL,
                "demo_password": DEMO_PASSWORD,
            },
            status_code=401,
        )

    new_sess = {"user_id": user.id, "csrf": generate_token(24)}
    resp = RedirectResponse(url="/dashboard", status_code=303)
    _set_session_cookie(resp, request, new_sess)
    return resp


@app.post("/logout")
def logout(request: Request, csrf_token: str = Form("")):
    sess = _get_session(request)
    if sess.get("user_id") and not verify_csrf_token(sess.get("csrf"), csrf_token):
        return RedirectResponse(url="/dashboard", status_code=303)
    resp = RedirectResponse(url="/login", status_code=303)
    _clear_session_cookie(resp)
    return resp


@app.get("/logout")
def logout_get():
    resp = RedirectResponse(url="/login", status_code=302)
    _clear_session_cookie(resp)
    return resp


# ---------------------------------------------------------------------------
# Authenticated app pages
# ---------------------------------------------------------------------------

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf, created = _ensure_csrf(sess)

    scopes = services.list_user_scopes(db, user.id)
    invoices = services.list_user_invoices(db, user.id)
    unpaid_invoices = [i for i in invoices if i.status == "unpaid"]
    totals = services.dashboard_totals(scopes, invoices)
    base_url = _get_base_url(request)

    resp = templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "user": user,
            "csrf_token": csrf,
            "scopes": scopes,
            "unpaid_invoices": unpaid_invoices,
            "totals": totals,
            "base_url": base_url,
            "notice": _notice_from_query(request),
            "active_nav": "dashboard",
        },
    )
    if created:
        _set_session_cookie(resp, request, sess)
    return resp


@app.get("/scopes/new", response_class=HTMLResponse)
def scope_new_page(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf, created = _ensure_csrf(sess)
    resp = templates.TemplateResponse(
        request=request,
        name="scope_new.html",
        context={
            "user": user,
            "csrf_token": csrf,
            "error": None,
            "form": {"currency": "INR", "revision_rounds": 2},
            "active_nav": "dashboard",
        },
    )
    if created:
        _set_session_cookie(resp, request, sess)
    return resp


@app.post("/scopes/new", response_class=HTMLResponse)
async def scope_new_submit(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    form = await request.form()
    if not verify_csrf_token(sess.get("csrf"), str(form.get("csrf_token", ""))):
        return _render_error(request, 403, "Invalid session", "Please go back and submit the form again.", user, sess.get("csrf", ""))

    deliverables = _parse_list_field(
        [str(x) for x in form.getlist("deliverables")],
        str(form.get("deliverables_text", "")),
    )
    exclusions = _parse_list_field(
        [str(x) for x in form.getlist("exclusions")],
        str(form.get("exclusions_text", "")),
    )

    try:
        scope = services.create_scope(
            db,
            user.id,
            client_name=str(form.get("client_name", "")),
            client_email=str(form.get("client_email", "")),
            title=str(form.get("title", "")),
            summary=str(form.get("summary", "")),
            deliverables=deliverables,
            exclusions=exclusions,
            price=form.get("price", 0),  # validated in service
            currency=str(form.get("currency", "INR")),
            payment_terms=str(form.get("payment_terms", "")),
            timeline=str(form.get("timeline", "")),
            revision_rounds=form.get("revision_rounds", 2),
        )
    except services.DomainError as exc:
        return templates.TemplateResponse(
            request=request,
            name="scope_new.html",
            context={
                "user": user,
                "csrf_token": sess.get("csrf", ""),
                "error": exc.message,
                "form": {
                    "client_name": form.get("client_name", ""),
                    "client_email": form.get("client_email", ""),
                    "title": form.get("title", ""),
                    "summary": form.get("summary", ""),
                    "deliverables": deliverables,
                    "exclusions": exclusions,
                    "price": form.get("price", ""),
                    "currency": form.get("currency", "INR"),
                    "payment_terms": form.get("payment_terms", ""),
                    "timeline": form.get("timeline", ""),
                    "revision_rounds": form.get("revision_rounds", 2),
                },
                "active_nav": "dashboard",
            },
            status_code=exc.status_code,
        )

    return RedirectResponse(url=f"/scopes/{scope.id}?ok=created", status_code=303)


def _render_scope_detail(
    request: Request,
    user: User,
    csrf: str,
    scope: Scope,
    *,
    error: str | None = None,
    notice: tuple[str, str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    base_url = _get_base_url(request)
    return templates.TemplateResponse(
        request=request,
        name="scope_detail.html",
        context={
            "user": user,
            "csrf_token": csrf,
            "scope": scope,
            "base_url": base_url,
            "approval_url": f"{base_url}/s/{scope.public_token}",
            "error": error,
            "notice": notice if notice is not None else _notice_from_query(request),
            "active_nav": "dashboard",
        },
        status_code=status_code,
    )


@app.get("/scopes/{scope_id}", response_class=HTMLResponse)
def scope_detail(scope_id: int, request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf, created = _ensure_csrf(sess)
    try:
        scope = services.get_user_scope(db, user.id, scope_id)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Scope not found", exc.message, user, csrf)

    resp = _render_scope_detail(request, user, csrf, scope)
    if created:
        _set_session_cookie(resp, request, sess)
    return resp


@app.post("/scopes/{scope_id}/edit", response_class=HTMLResponse)
async def scope_edit(scope_id: int, request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    form = await request.form()
    csrf = sess.get("csrf", "")
    if not verify_csrf_token(csrf, str(form.get("csrf_token", ""))):
        return _render_error(request, 403, "Invalid session", "Please refresh and try again.", user, csrf)

    try:
        scope = services.get_user_scope(db, user.id, scope_id)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Scope not found", exc.message, user, csrf)

    deliverables = _parse_list_field(
        [str(x) for x in form.getlist("deliverables")],
        str(form.get("deliverables_text", "")),
    )
    exclusions = _parse_list_field(
        [str(x) for x in form.getlist("exclusions")],
        str(form.get("exclusions_text", "")),
    )

    fields = {
        "client_name": form.get("client_name", ""),
        "client_email": form.get("client_email", ""),
        "title": form.get("title", ""),
        "summary": form.get("summary", ""),
        "deliverables": deliverables,
        "exclusions": exclusions,
        "price": form.get("price", 0),
        "currency": form.get("currency", scope.currency),
        "payment_terms": form.get("payment_terms", ""),
        "timeline": form.get("timeline", ""),
        "revision_rounds": form.get("revision_rounds", 0),
    }

    try:
        _scope, reverted = services.update_scope(db, user.id, scope_id, fields)
    except services.DomainError as exc:
        scope = services.get_user_scope(db, user.id, scope_id)
        return _render_scope_detail(request, user, csrf, scope, error=exc.message, status_code=exc.status_code)

    ok_key = "reverted" if reverted else "saved"
    return RedirectResponse(url=f"/scopes/{scope_id}?ok={ok_key}", status_code=303)


@app.post("/scopes/{scope_id}/send", response_class=HTMLResponse)
def scope_send(
    scope_id: int,
    request: Request,
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf = sess.get("csrf", "")
    if not verify_csrf_token(csrf, csrf_token):
        return _render_error(request, 403, "Invalid session", "Please refresh and try again.", user, csrf)

    try:
        services.send_scope_to_client(db, user.id, scope_id)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Scope not found", exc.message, user, csrf)
    except services.DomainError as exc:
        scope = services.get_user_scope(db, user.id, scope_id)
        return _render_scope_detail(request, user, csrf, scope, error=exc.message, status_code=exc.status_code)

    return RedirectResponse(url=f"/scopes/{scope_id}?ok=sent", status_code=303)


@app.post("/scopes/{scope_id}/change-requests", response_class=HTMLResponse)
def scope_add_cr(
    scope_id: int,
    request: Request,
    description: str = Form(""),
    price: str = Form("0"),
    extra_days: str = Form("0"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf = sess.get("csrf", "")
    if not verify_csrf_token(csrf, csrf_token):
        return _render_error(request, 403, "Invalid session", "Please refresh and try again.", user, csrf)

    try:
        services.add_change_request(db, user.id, scope_id, description, price, extra_days)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Scope not found", exc.message, user, csrf)
    except services.DomainError as exc:
        scope = services.get_user_scope(db, user.id, scope_id)
        return _render_scope_detail(request, user, csrf, scope, error=exc.message, status_code=exc.status_code)

    return RedirectResponse(url=f"/scopes/{scope_id}?ok=cr_added", status_code=303)


@app.post("/scopes/{scope_id}/invoices", response_class=HTMLResponse)
def scope_generate_invoices(
    scope_id: int,
    request: Request,
    advance_percent: str = Form("50"),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf = sess.get("csrf", "")
    if not verify_csrf_token(csrf, csrf_token):
        return _render_error(request, 403, "Invalid session", "Please refresh and try again.", user, csrf)

    try:
        result = services.create_invoices_from_scope(db, user.id, scope_id, advance_percent)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Scope not found", exc.message, user, csrf)
    except services.DomainError as exc:
        scope = services.get_user_scope(db, user.id, scope_id)
        return _render_scope_detail(request, user, csrf, scope, error=exc.message, status_code=exc.status_code)

    ok_key = "invoices_created" if result["created"] else "invoices_exists"
    return RedirectResponse(url=f"/scopes/{scope_id}?ok={ok_key}", status_code=303)


@app.post("/invoices/{invoice_id}/mark-paid")
def invoice_mark_paid(
    invoice_id: int,
    request: Request,
    csrf_token: str = Form(""),
    next_url: str = Form("/dashboard"),
    db: Session = Depends(get_db),
):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf = sess.get("csrf", "")
    if not verify_csrf_token(csrf, csrf_token):
        return _render_error(request, 403, "Invalid session", "Please refresh and try again.", user, csrf)

    try:
        inv = services.mark_invoice_paid(db, user.id, invoice_id)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Invoice not found", exc.message, user, csrf)

    safe_next = next_url if (next_url.startswith("/dashboard") or next_url.startswith("/scopes/")) else f"/scopes/{inv.scope_id}"
    return RedirectResponse(url=f"{safe_next}?ok=paid", status_code=303)


@app.get("/connect", response_class=HTMLResponse)
def connect_page(request: Request, db: Session = Depends(get_db)):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf, created = _ensure_csrf(sess)
    mcp_url = f"{_get_base_url(request)}/mcp/{user.mcp_token}"
    resp = templates.TemplateResponse(
        request=request,
        name="connect.html",
        context={
            "user": user,
            "csrf_token": csrf,
            "mcp_url": mcp_url,
            "notice": _notice_from_query(request),
            "error": None,
            "active_nav": "connect",
        },
    )
    if created:
        _set_session_cookie(resp, request, sess)
    return resp


@app.post("/connect/profile", response_class=HTMLResponse)
def connect_profile_save(
    request: Request,
    name: str = Form(""),
    business_name: str = Form(""),
    upi_id: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    user, sess = _get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    csrf = sess.get("csrf", "")
    if not verify_csrf_token(csrf, csrf_token):
        return _render_error(request, 403, "Invalid session", "Please refresh and try again.", user, csrf)

    try:
        services.update_user_profile(db, user, name=name, business_name=business_name, upi_id=upi_id)
    except services.DomainError as exc:
        mcp_url = f"{_get_base_url(request)}/mcp/{user.mcp_token}"
        return templates.TemplateResponse(
            request=request,
            name="connect.html",
            context={
                "user": user,
                "csrf_token": csrf,
                "mcp_url": mcp_url,
                "notice": None,
                "error": exc.message,
                "active_nav": "connect",
            },
            status_code=exc.status_code,
        )

    return RedirectResponse(url="/connect?ok=profile_saved", status_code=303)


# ---------------------------------------------------------------------------
# Public client-facing pages (no login, unguessable tokens, CSRF + rate limit)
# ---------------------------------------------------------------------------

@app.get("/s/{public_token}", response_class=HTMLResponse)
def public_scope_view(public_token: str, request: Request, db: Session = Depends(get_db)):
    scope = db.scalar(
        select(Scope)
        .where(Scope.public_token == public_token)
        .options(selectinload(Scope.user))
    )
    if not scope:
        return _render_error(
            request,
            404,
            "Agreement link not found",
            "This link is invalid or has been replaced after the scope was edited. Please ask the freelancer for the latest link.",
        )

    return templates.TemplateResponse(
        request=request,
        name="public_scope.html",
        context={
            "scope": scope,
            "owner": scope.user,
            "csrf_token": make_public_csrf_token("scope", public_token),
            "error": None,
            "just_approved": request.query_params.get("approved") == "1",
        },
    )


@app.post("/s/{public_token}/approve", response_class=HTMLResponse)
def public_scope_approve(
    public_token: str,
    request: Request,
    approver_name: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    ip = _client_ip(request)
    if not public_rate_limiter.allow(f"scope:{ip}:{public_token}"):
        return _render_error(
            request,
            429,
            "Too many attempts",
            "Please wait a minute before trying to approve again.",
        )

    if not verify_public_csrf_token("scope", public_token, csrf_token):
        return _render_error(
            request,
            403,
            "Form expired",
            "Please reload this page and submit your approval again.",
        )

    try:
        scope, newly = services.approve_scope_by_token(db, public_token, approver_name, ip)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Agreement link not found", exc.message)
    except services.DomainError as exc:
        scope = db.scalar(
            select(Scope)
            .where(Scope.public_token == public_token)
            .options(selectinload(Scope.user))
        )
        if not scope:
            return _render_error(request, exc.status_code, "Unable to approve", exc.message)
        return templates.TemplateResponse(
            request=request,
            name="public_scope.html",
            context={
                "scope": scope,
                "owner": scope.user,
                "csrf_token": make_public_csrf_token("scope", public_token),
                "error": exc.message,
                "just_approved": False,
            },
            status_code=exc.status_code,
        )

    return RedirectResponse(url=f"/s/{public_token}?approved={1 if newly else 0}", status_code=303)


@app.get("/c/{public_token}", response_class=HTMLResponse)
def public_cr_view(public_token: str, request: Request, db: Session = Depends(get_db)):
    cr = db.scalar(
        select(ChangeRequest)
        .where(ChangeRequest.public_token == public_token)
        .options(selectinload(ChangeRequest.scope).selectinload(Scope.user))
    )
    if not cr:
        return _render_error(
            request,
            404,
            "Change request not found",
            "This change request link is invalid.",
        )

    return templates.TemplateResponse(
        request=request,
        name="public_change_request.html",
        context={
            "cr": cr,
            "scope": cr.scope,
            "owner": cr.scope.user,
            "csrf_token": make_public_csrf_token("cr", public_token),
            "error": None,
        },
    )


@app.post("/c/{public_token}/decide", response_class=HTMLResponse)
def public_cr_decide(
    public_token: str,
    request: Request,
    action: str = Form(""),
    approver_name: str = Form(""),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    ip = _client_ip(request)
    if not public_rate_limiter.allow(f"cr:{ip}:{public_token}"):
        return _render_error(
            request,
            429,
            "Too many attempts",
            "Please wait a minute before trying again.",
        )

    if not verify_public_csrf_token("cr", public_token, csrf_token):
        return _render_error(
            request,
            403,
            "Form expired",
            "Please reload this page and submit again.",
        )

    try:
        services.decide_change_request_by_token(db, public_token, action, approver_name, ip)
    except services.NotFoundError as exc:
        return _render_error(request, 404, "Change request not found", exc.message)
    except services.DomainError as exc:
        cr = db.scalar(
            select(ChangeRequest)
            .where(ChangeRequest.public_token == public_token)
            .options(selectinload(ChangeRequest.scope).selectinload(Scope.user))
        )
        if not cr:
            return _render_error(request, exc.status_code, "Unable to save decision", exc.message)
        return templates.TemplateResponse(
            request=request,
            name="public_change_request.html",
            context={
                "cr": cr,
                "scope": cr.scope,
                "owner": cr.scope.user,
                "csrf_token": make_public_csrf_token("cr", public_token),
                "error": exc.message,
            },
            status_code=exc.status_code,
        )

    return RedirectResponse(url=f"/c/{public_token}", status_code=303)


@app.get("/i/{public_token}", response_class=HTMLResponse)
def public_invoice_view(public_token: str, request: Request, db: Session = Depends(get_db)):
    inv = db.scalar(
        select(Invoice)
        .where(Invoice.public_token == public_token)
        .options(selectinload(Invoice.scope), selectinload(Invoice.user))
    )
    if not inv:
        return _render_error(
            request,
            404,
            "Invoice not found",
            "This invoice link is invalid.",
        )

    business_name = inv.user.business_name or inv.user.name or "Freelancer"
    upi_link = services.build_upi_link(
        upi_id=inv.user.upi_id,
        amount=inv.amount,
        currency=inv.scope.currency or "INR",
        payee_name=business_name,
        note=f"{inv.number} {inv.label}",
    )
    qr_data_uri = services.generate_qr_data_uri(upi_link) if (upi_link and inv.status == "unpaid") else ""

    return templates.TemplateResponse(
        request=request,
        name="public_invoice.html",
        context={
            "invoice": inv,
            "scope": inv.scope,
            "owner": inv.user,
            "business_name": business_name,
            "upi_link": upi_link,
            "qr_data_uri": qr_data_uri,
        },
    )
