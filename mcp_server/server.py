"""Remote MCP server exposing Superlunar's own post/lead/traffic data for
an LLM (Claude, ChatGPT, or anything else that speaks MCP) to reason over
-- e.g. "which posts correlate with Project Inquiry submissions."

Deliberately a separate service from analytics-dash-api, with its own
requirements.txt, rather than mounted onto the existing FastAPI app:
the mcp package's current major version pulls a starlette/pydantic
major version well past what analytics-dash-api's pinned fastapi==0.115
tolerates, and bumping those shared pins just for this would risk
destabilizing the whole dashboard for an unrelated feature. Also reads
the same Postgres database directly via raw SQL (not the backend's own
SQLAlchemy models/app package) so this stays fully isolated -- no
shared Python dependency surface with the main app at all, only the
same DATABASE_URL.

Read-only: every tool here is a SELECT. There is no tool that writes
anything back.

Auth, two ways, both checked by the same ASGI wrapper around the SDK's
Streamable HTTP app:

1. A static shared bearer token (MCP_AUTH_TOKEN) -- paste it directly
   into any connector UI that just takes a bearer token/API key (e.g.
   Claude's custom connector setup).
2. A minimal OAuth 2.1 authorization-code + PKCE flow, implemented by
   hand below (not the SDK's own OAuth resource-server support, which
   expects an auth server to already exist elsewhere) -- for clients
   like ChatGPT's custom MCP connector, which only offers "No
   authentication" or a real OAuth handshake, with no field to just
   paste a static token.

   It's a single, fixed public client (CLIENT_ID below, no client
   secret -- "none" as the token endpoint auth method), and /authorize
   is gated by the same MCP_AUTH_TOKEN as a login password rather than
   real per-user accounts, since this is still one person's own
   private data, not a multi-tenant service. Issued codes/tokens are
   kept in memory only -- they don't survive a restart, so a reconnect
   would be needed after one, but that's an acceptable trade for not
   running a real persistent token store for a single-user tool.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from datetime import date, datetime
from urllib.parse import urlencode

import psycopg2
import psycopg2.extras
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

DATABASE_URL = os.environ["DATABASE_URL"]
if DATABASE_URL.startswith("postgres://"):
    # Render hands out the old "postgres://" scheme; psycopg2 accepts
    # either, but normalizing keeps this consistent with the main app.
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

AUTH_TOKEN = os.environ["MCP_AUTH_TOKEN"]

# The server's own externally-reachable base URL -- needed both as the
# OAuth issuer and because the metadata documents below have to hand out
# absolute, not relative, endpoint URLs. Render always sets this.
BASE_URL = f"https://{os.environ['RENDER_EXTERNAL_HOSTNAME']}" if os.environ.get("RENDER_EXTERNAL_HOSTNAME") else "http://localhost:8080"

CLIENT_ID = "superlunar-analytics-mcp"
AUTH_CODE_TTL_SECONDS = 300
ACCESS_TOKEN_TTL_SECONDS = 60 * 60 * 24 * 365  # a year -- see the no-refresh-token note below.

# In-memory only; see the module docstring. {code: {..., "exp": ts}}
_auth_codes: dict[str, dict] = {}
# {token: exp_ts}
_issued_tokens: dict[str, float] = {}


def _issue_token() -> str:
    token = secrets.token_urlsafe(32)
    _issued_tokens[token] = time.time() + ACCESS_TOKEN_TTL_SECONDS
    return token


def _token_is_valid(token: str) -> bool:
    if token == AUTH_TOKEN:
        return True
    exp = _issued_tokens.get(token)
    return exp is not None and exp > time.time()

# Only Superlunar for now -- Tinasuze's content/leads aren't relevant to
# "what drives project/audit leads," and mixing them in would just be
# noise for the one question this is actually for. Revisit if Tinasuze
# gets her own version of this later.
BRAND = "SUPERLUNAR"


def _query(sql: str, params: tuple = ()) -> list[dict]:
    conn = psycopg2.connect(DATABASE_URL)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    return datetime.fromisoformat(value).date()


mcp = MCPServer(
    name="superlunar-analytics",
    instructions=(
        "Read-only access to Superlunar's own Instagram/TikTok post performance, "
        "Wix website traffic, and Wix form submissions (leads -- e.g. 'Project Inquiry', "
        "the project-application form). Use list_posts and list_leads together, filtered "
        "to overlapping date ranges, to reason about which content around a given time "
        "window correlates with leads/audit-sale inquiries coming in. All dates are "
        "'YYYY-MM-DD'; all data is Superlunar's only, not Tinasuze's."
    ),
)


@mcp.tool()
def list_posts(
    platform: str | None = None,
    media_product_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "posted_at",
    limit: int = 50,
) -> list[dict]:
    """Lists Superlunar's Instagram/TikTok posts with their latest performance
    metrics (views, likes, comments, saves, shares, avg watch time).

    platform: "INSTAGRAM" or "TIKTOK", or omit for both.
    media_product_type: e.g. "FEED", "REELS", "TIKTOK", "AD" -- Stories are
    always excluded (they expire after 24h, nothing meaningful to analyze).
    date_from/date_to: "YYYY-MM-DD", inclusive; omit either side for an
    open-ended range.
    sort_by: "posted_at" (default), "views", "likes", "comments", "saves",
    "shares", or "total_interactions".
    limit: max rows, default 50, capped at 200.
    """
    limit = max(1, min(limit, 200))
    sort_column = {
        "posted_at": "p.posted_at",
        "views": "s.views",
        "likes": "s.likes",
        "comments": "s.comments",
        "saves": "s.saves",
        "shares": "s.shares",
        "total_interactions": "s.total_interactions",
    }.get(sort_by, "p.posted_at")

    conditions = ["a.brand = %s", "p.media_product_type != 'STORY'"]
    params: list = [BRAND]
    if platform:
        conditions.append("p.platform = %s")
        params.append(platform.upper())
    if media_product_type:
        conditions.append("p.media_product_type = %s")
        params.append(media_product_type.upper())
    if date_from:
        conditions.append("p.posted_at >= %s")
        params.append(_parse_date(date_from))
    if date_to:
        conditions.append("p.posted_at <= %s")
        params.append(_parse_date(date_to))

    sql = f"""
        SELECT
            p.id, p.platform, p.media_product_type, p.caption, p.permalink,
            p.posted_at,
            s.views, s.likes, s.comments, s.saves, s.shares,
            s.total_interactions, s.avg_watch_time_sec
        FROM posts p
        JOIN accounts a ON a.id = p.account_id
        LEFT JOIN LATERAL (
            SELECT * FROM post_metric_snapshots
            WHERE post_id = p.id
            ORDER BY captured_at DESC
            LIMIT 1
        ) s ON true
        WHERE {" AND ".join(conditions)}
        ORDER BY {sort_column} DESC NULLS LAST
        LIMIT %s
    """
    params.append(limit)
    return _query(sql, tuple(params))


@mcp.tool()
def list_leads(date_from: str | None = None, date_to: str | None = None, form_name: str | None = None) -> list[dict]:
    """Lists Superlunar's Wix form submissions (leads) -- e.g. the
    "Project Inquiry" project-application form, or any other connected
    form.

    date_from/date_to: "YYYY-MM-DD", inclusive; omit either side for an
    open-ended range.
    form_name: exact form name (e.g. "Project Inquiry"), or omit for all
    forms.
    """
    conditions = ["1=1"]
    params: list = []
    if date_from:
        conditions.append("submitted_at >= %s")
        params.append(_parse_date(date_from))
    if date_to:
        conditions.append("submitted_at <= %s")
        params.append(_parse_date(date_to))
    if form_name:
        conditions.append("form_name = %s")
        params.append(form_name)

    sql = f"""
        SELECT submitted_at, form_name, contact_name, contact_email, status, fields
        FROM website_form_submissions
        WHERE {" AND ".join(conditions)}
        ORDER BY submitted_at DESC
        LIMIT 500
    """
    return _query(sql, tuple(params))


@mcp.tool()
def get_daily_traffic(date_from: str | None = None, date_to: str | None = None) -> list[dict]:
    """Lists Superlunar's website traffic (sessions/views/visitors),
    rolled up per day across all pages.

    date_from/date_to: "YYYY-MM-DD", inclusive; omit either side for an
    open-ended range.
    """
    conditions = ["1=1"]
    params: list = []
    if date_from:
        conditions.append("date >= %s")
        params.append(_parse_date(date_from))
    if date_to:
        conditions.append("date <= %s")
        params.append(_parse_date(date_to))

    sql = f"""
        SELECT
            date::date AS date,
            SUM(sessions) AS sessions,
            SUM(views) AS views,
            SUM(visitors) AS visitors
        FROM website_daily_traffic
        WHERE {" AND ".join(conditions)}
        GROUP BY date::date
        ORDER BY date::date DESC
        LIMIT 400
    """
    return _query(sql, tuple(params))


async def _health(request):  # noqa: ARG001
    return PlainTextResponse("ok")


def _login_form_html(params: dict, error: str | None = None) -> str:
    hidden = "".join(f'<input type="hidden" name="{k}" value="{v}">' for k, v in params.items())
    error_html = f'<p style="color:#c0392b">{error}</p>' if error else ""
    return f"""
    <html><body style="font-family: sans-serif; max-width: 360px; margin: 80px auto;">
      <h2>Superlunar Analytics</h2>
      <p>Enter the access token to authorize this connection.</p>
      {error_html}
      <form method="POST">
        {hidden}
        <input type="password" name="token" placeholder="Access token" autofocus
               style="width:100%; padding:8px; font-size:14px; margin-bottom:12px;">
        <button type="submit" style="width:100%; padding:8px; font-size:14px;">Authorize</button>
      </form>
    </body></html>
    """


async def _authorize_get(request: Request) -> HTMLResponse:
    return HTMLResponse(_login_form_html(dict(request.query_params)))


async def _authorize_post(request: Request):
    form = await request.form()
    params = {k: v for k, v in form.items() if k != "token"}
    token = form.get("token", "")

    redirect_uri = params.get("redirect_uri")
    state = params.get("state")
    code_challenge = params.get("code_challenge")
    code_challenge_method = params.get("code_challenge_method", "S256")

    if not redirect_uri:
        return PlainTextResponse("Missing redirect_uri", status_code=400)
    if token != AUTH_TOKEN:
        return HTMLResponse(_login_form_html(params, error="Wrong token -- try again."), status_code=401)

    code = secrets.token_urlsafe(32)
    _auth_codes[code] = {
        "exp": time.time() + AUTH_CODE_TTL_SECONDS,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
    }
    query = {"code": code}
    if state is not None:
        query["state"] = state
    return RedirectResponse(f"{redirect_uri}?{urlencode(query)}", status_code=302)


async def _token(request: Request) -> JSONResponse:
    form = await request.form()
    grant_type = form.get("grant_type")

    if grant_type != "authorization_code":
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    code = form.get("code", "")
    entry = _auth_codes.pop(code, None)
    if not entry or entry["exp"] < time.time():
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    if entry["redirect_uri"] != form.get("redirect_uri"):
        return JSONResponse({"error": "invalid_grant", "error_description": "redirect_uri mismatch"}, status_code=400)

    if entry["code_challenge"]:
        verifier = form.get("code_verifier", "")
        digest = hashlib.sha256(verifier.encode()).digest()
        computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if computed != entry["code_challenge"]:
            return JSONResponse({"error": "invalid_grant", "error_description": "PKCE verification failed"}, status_code=400)

    return JSONResponse(
        {
            "access_token": _issue_token(),
            "token_type": "bearer",
            "expires_in": ACCESS_TOKEN_TTL_SECONDS,
        }
    )


async def _oauth_authorization_server_metadata(request: Request) -> JSONResponse:  # noqa: ARG001
    return JSONResponse(
        {
            "issuer": BASE_URL,
            "authorization_endpoint": f"{BASE_URL}/authorize",
            "token_endpoint": f"{BASE_URL}/token",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }
    )


async def _oauth_protected_resource_metadata(request: Request) -> JSONResponse:  # noqa: ARG001
    return JSONResponse(
        {
            "resource": f"{BASE_URL}/mcp",
            "authorization_servers": [BASE_URL],
        }
    )


mcp.custom_route("/healthz", methods=["GET"])(_health)
mcp.custom_route("/authorize", methods=["GET"])(_authorize_get)
mcp.custom_route("/authorize", methods=["POST"])(_authorize_post)
mcp.custom_route("/token", methods=["POST"])(_token)
mcp.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])(_oauth_authorization_server_metadata)
mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])(_oauth_protected_resource_metadata)
# RFC 9728's own algorithm for a resource whose path isn't "/" inserts
# ".well-known/oauth-protected-resource" right after the host and then
# appends the resource's path -- i.e. "/.well-known/oauth-protected-
# resource/mcp" for a resource at "/mcp", NOT the bare root path above.
# Registering both: ChatGPT's own client tried this exact path (plus,
# for good measure, "/mcp/.well-known/oauth-protected-resource", the
# other convention some implementations use) and got a 401 from the
# blanket auth check below instead of the metadata document, which is
# what actually broke discovery -- confirmed from analytics-dash-mcp's
# own request logs.
mcp.custom_route("/.well-known/oauth-protected-resource/mcp", methods=["GET"])(_oauth_protected_resource_metadata)
mcp.custom_route("/mcp/.well-known/oauth-protected-resource", methods=["GET"])(_oauth_protected_resource_metadata)

_mcp_app = mcp.streamable_http_app()

# Paths handled above that must stay reachable without the bearer-token
# check -- OAuth clients hit these *to obtain* a token in the first
# place, and metadata discovery has no token to send at all yet.
_PUBLIC_PATHS = {
    "/healthz",
    "/authorize",
    "/token",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
    "/mcp/.well-known/oauth-protected-resource",
}


async def app(scope, receive, send):
    """Bare ASGI wrapper enforcing bearer-token auth on every MCP request
    (see _token_is_valid -- the static MCP_AUTH_TOKEN or anything issued
    through the /authorize+/token flow above both work). The OAuth and
    health-check routes themselves are exempted, for the reasons in
    _PUBLIC_PATHS's comment."""
    if scope["type"] == "http" and scope["path"] not in _PUBLIC_PATHS:
        headers = dict(scope.get("headers") or [])
        auth_header = headers.get(b"authorization", b"").decode()
        token = auth_header.removeprefix("Bearer ")
        if not _token_is_valid(token):
            # Per RFC 9728 / the MCP authorization spec, a 401 on a
            # protected resource should point at its protected-resource
            # metadata via WWW-Authenticate -- an OAuth-aware client's
            # very first request here has no token yet by definition, and
            # without this header some clients apparently treat that
            # initial 401 as a hard failure rather than "go do OAuth."
            response = PlainTextResponse(
                "Unauthorized",
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer resource_metadata="{BASE_URL}/.well-known/oauth-protected-resource"'},
            )
            await response(scope, receive, send)
            return
    await _mcp_app(scope, receive, send)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
