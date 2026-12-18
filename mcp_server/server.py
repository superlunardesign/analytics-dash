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

Auth: a single shared bearer token (MCP_AUTH_TOKEN), checked by a thin
ASGI wrapper around the SDK's own Streamable HTTP app -- not the SDK's
built-in OAuth resource-server support, which expects a real OAuth
authorization server issuing the tokens (overkill for one person's own
private connector to their own data). Paste the token into whichever
header/field the connecting client's "custom connector" setup offers
for a bearer token or API key.
"""

from __future__ import annotations

import os
from datetime import date, datetime

import psycopg2
import psycopg2.extras
from mcp.server.mcpserver import MCPServer
from starlette.responses import PlainTextResponse

DATABASE_URL = os.environ["DATABASE_URL"]
if DATABASE_URL.startswith("postgres://"):
    # Render hands out the old "postgres://" scheme; psycopg2 accepts
    # either, but normalizing keeps this consistent with the main app.
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

AUTH_TOKEN = os.environ["MCP_AUTH_TOKEN"]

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


mcp.custom_route("/healthz", methods=["GET"])(_health)

_mcp_app = mcp.streamable_http_app()


async def app(scope, receive, send):
    """Bare ASGI wrapper enforcing the shared bearer token on every MCP
    request. Only /healthz (used by Render itself) skips the check."""
    if scope["type"] == "http" and scope["path"] != "/healthz":
        headers = dict(scope.get("headers") or [])
        auth_header = headers.get(b"authorization", b"").decode()
        if auth_header != f"Bearer {AUTH_TOKEN}":
            response = PlainTextResponse("Unauthorized", status_code=401)
            await response(scope, receive, send)
            return
    await _mcp_app(scope, receive, send)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
