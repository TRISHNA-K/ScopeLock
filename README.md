# ScopeLock

> **Agree it. Lock it. Get paid.**

ScopeLock is a minimal, production-ready web app and remote MCP server for freelancers. You paste a messy client chat into **your own Claude account**, Claude drafts the structured scope and calls ScopeLock's MCP tools, and ScopeLock handles storage, human editing, client approval links, scope locking, change requests, and UPI-ready invoices.

**Zero AI inside:** ScopeLock contains no OpenAI, Anthropic, Google, or other AI SDK, API key, or model call anywhere in its code, config, or dependencies.

---

## Demo Login

On startup, ScopeLock automatically seeds a demo account (if missing) with 3 sample scopes (`draft`, `sent`, and `approved` with an approved change request and generated invoices):

- **Email:** `demo@scopelock.app`
- **Password:** `Demo@12345`

---

## Local Run Steps

```bash
# 1. Create and activate a virtual environment (Python 3.11+)
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the server (uses local SQLite file ./scopelock.db by default)
uvicorn app.main:app --reload --port 8000
```

Open `http://localhost:8000` in your browser. Health check: `http://localhost:8000/health`.

### Running Tests

```bash
pytest -q
```

---

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite:///./scopelock.db` | Postgres URL in production (`postgres://` is automatically normalized to `postgresql://`). |
| `SECRET_KEY` | random per process | Set a long random string in production so login sessions and CSRF tokens survive restarts. |
| `BASE_URL` | derived from request | Optional canonical public URL (e.g. `https://scopelock.onrender.com`) used in links returned by MCP tools. |
| `PORT` | `8000` | Port bound by Uvicorn (`Dockerfile` and `Procfile` read this automatically). |
| `COOKIE_SECURE` | `false` | Set `true` in production HTTPS (also auto-enabled when `X-Forwarded-Proto: https`). |
| `PUBLIC_RATE_LIMIT_MAX` | `10` | Max POST attempts per window on public approval endpoints. |
| `PUBLIC_RATE_LIMIT_WINDOW` | `60` | Sliding rate-limit window in seconds. |

---

## Deploy on Render (with Free Postgres)

1. Push this repository to GitHub or GitLab.
2. In the [Render Dashboard](https://dashboard.render.com), click **New → PostgreSQL**, choose the **Free** plan, and create the database. Copy its **Internal Database URL**.
3. Click **New → Web Service**, connect your repo, and choose **Docker** (uses the single `Dockerfile`) — or Python with start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
4. Add environment variables on the Web Service:
   - `DATABASE_URL` = the Postgres Internal Database URL
   - `SECRET_KEY` = a strong random value (Render can generate one)
   - `BASE_URL` = your Render service URL, e.g. `https://your-app.onrender.com`
   - `COOKIE_SECURE` = `true`
5. Set **Health Check Path** to `/health` and deploy. Tables and the demo account seed automatically on startup.

(Works the same way on Railway using the included `Dockerfile` or `Procfile`.)

---

## Connect to Claude (Including the FREE Plan)

1. Log in to ScopeLock and open **Connect to Claude** (`/connect`).
2. Copy your personal MCP URL (`https://<your-host>/mcp/<your_secret_token>`). Keep it private — it authenticates your account without OAuth.
3. In Claude (`claude.ai`):
   1. Open **Settings → Connectors → Add**
   2. Choose **Custom → Web**
   3. Paste your ScopeLock MCP URL and click **Continue**
   4. Paste any messy client chat into a Claude conversation and say: *"Create a scope for this in ScopeLock."*

> **Free plan note:** Claude's **Free plan allows 1 custom remote connector** at a time. Make sure you don't already have another custom connector occupying that slot before adding ScopeLock. (If you test locally, Claude's cloud servers cannot reach `localhost` — deploy to Render/Railway or use a temporary HTTPS tunnel.)

---

## MCP Tools

Served over **Streamable HTTP** (`stateless_http=True`, `json_response=True`) at `/mcp/{user_token}` using the official `mcp` Python SDK (`MCPServer`):

1. `create_scope(client_name, client_email, title, summary, deliverables, exclusions, price, currency="INR", payment_terms="", timeline="", revision_rounds=2)`
2. `update_scope(scope_id, fields)` — blocked on approved scopes; editing a `sent` scope reverts it to `draft` and invalidates its old link.
3. `send_scope_to_client(scope_id)` — marks `sent` and returns the public client approval URL.
4. `add_change_request(scope_id, description, price, extra_days=0)` — approved scopes only.
5. `list_scopes(status=None)`
6. `get_scope(scope_id)`
7. `create_invoices_from_scope(scope_id, advance_percent=50)` — idempotent (never duplicates invoices).
8. `list_invoices(status=None)`

---

## Test Checklist

- [ ] Sign up or log in with `demo@scopelock.app` / `Demo@12345`
- [ ] Verify `/dashboard` shows totals, 3 sample scopes (`draft`, `sent`, `approved` + extras), and unpaid invoices
- [ ] Copy MCP URL on `/connect` and save business name + UPI ID
- [ ] Call `create_scope` via Claude or MCP client → confirm new draft appears on `/dashboard`
- [ ] Edit the draft on `/scopes/{id}` (add/remove deliverables & exclusions) and click **Send to client**
- [ ] Edit a `sent` scope → confirm it reverts to `draft` and old `/s/{token}` link stops working
- [ ] Send again, open `/s/{public_token}` in an incognito window, enter name, and click **Approve this scope**
- [ ] Confirm scope is **Locked** (UI fields disabled and MCP `update_scope` returns error)
- [ ] Add a change request via UI or `add_change_request`, open `/c/{public_token}`, and approve it
- [ ] Generate invoices twice (`create_invoices_from_scope`) and confirm Advance, Final, and Extra are not duplicated
- [ ] Open `/i/{public_token}`, verify UPI link + QR code render, test **Print / Save PDF**
- [ ] Click **Mark as paid** in `/dashboard` and confirm totals update and invoice page shows **PAID**
