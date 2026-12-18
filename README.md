# Analytics Dashboard

Pulls your Instagram and TikTok post performance (views, likes, comments,
saves, shares, watch time, profile visits, and bio-link taps attributed to
each post) into one sortable, filterable dashboard, and correlates it with
your Wix site's traffic and form submissions (project applications) -- click
a point on the traffic chart to filter your posts to whatever you published
around that date. Threads isn't wired up yet -- the database schema already
has room for it (`Platform` enum in `backend/app/db/models.py`), same shape
TikTok was added in.

Note: the TikTok integration (`backend/app/integrations/tiktok/`) was built
from TikTok's public docs via web search rather than a live-verified call --
direct fetch of developers.tiktok.com is blocked in the environment this was
built in. Treat the first real sync as the actual test; see that module's
docstrings if something 400s.

```
backend/    FastAPI API + sync worker (Python)
frontend/   React + Vite dashboard (TypeScript)
render.yaml Render Blueprint: Postgres + API + cron sync job + static site
```

## How it fits together

- **`analytics-dash-api`** (Render Web Service) serves the REST API the
  dashboard calls, handles the Instagram and TikTok OAuth redirects, and
  receives the Wix "App Instance Installed" webhook.
- **`analytics-dash-sync`** (Render Cron Job) runs every few hours, pulls
  fresh data for every connected Instagram account, TikTok account, and
  Wix site. For Instagram and TikTok it stores a new metrics *snapshot*
  per post each run (neither API gives history, only current totals, so
  this is what lets the dashboard show trends later instead of just
  current values). For Wix it re-syncs a rolling window of recent
  traffic/form-submission data (older days don't change, so it doesn't
  re-fetch everything every time).
- **`analytics-dash-frontend`** (Render Static Site) is the dashboard UI.
- **`analytics-dash-mcp`** (Render Web Service) is a separate, read-only
  [MCP](https://modelcontextprotocol.io) server so an LLM (Claude,
  ChatGPT, etc.) can query Superlunar's posts/leads/traffic directly --
  see section 5.
- **`analytics-dash-db`** (Render Postgres) holds everything.

## 1. Create a Meta developer app (one-time)

Instagram's API only allows a Business or Creator account to authorize
access, and it goes through Meta's developer platform even for a single
personal account.

1. Convert your Instagram account to a **Business** or **Creator** account
   if it isn't already (Instagram app → Settings → Account type).
2. Go to [developers.facebook.com/apps](https://developers.facebook.com/apps)
   and create a new app using the **Business** use case.
3. In the app dashboard, add the **Instagram** product ("Add Product" →
   Instagram → Set Up), using the newer **Instagram API with Instagram
   Login** flow (it doesn't require linking a Facebook Page).
4. Under the Instagram product's settings, add yourself as a **tester**
   (your own Instagram account) and accept the invite from the Instagram
   app on your phone (Settings → Apps and Websites → Tester Invites). This
   is what lets you authorize the app **without needing Meta's App Review**
   -- App Review is only required to onboard other people's accounts.
5. Note your **App ID** and **App Secret** (App Dashboard → App Settings →
   Basic) -- these become `META_APP_ID` / `META_APP_SECRET`.
6. Add a **Valid OAuth Redirect URI**. Locally this is
   `http://localhost:8000/api/instagram/oauth/callback`; on Render it'll be
   `https://<your-api-service>.onrender.com/api/instagram/oauth/callback`
   (you'll get the real Render URL after the first deploy -- add it here
   once you have it).

## 2. Create a Wix custom app (one-time, optional -- website traffic correlation)

Skip this section if you only want the Instagram side.

Wix's newer app auth model has no redirect handshake to build -- the site
owner installs the app through Wix's own UI, and the backend learns the
result purely via a webhook.

1. Go to [manage.wix.com/account/custom-apps](https://manage.wix.com/account/custom-apps)
   and create a new app.
2. Under **Permissions**, add:
   - **Read Site Analytics** (`SCOPE.DC-ANALYTICS-AND-REPORTS.READ-SITE-ANALYTICS`)
     -- traffic/sessions data.
   - **`WIX_FORMS.SUBMISSION_READ_ANY`** and **`WIX_FORMS.FORM_SCHEMA_READ`**
     (search "forms" in the permissions picker) -- needed for the actual
     form submission answers (first name, custom question responses, etc.)
     and each form's question labels. Without these, form syncing fails
     with a 403 in the sync run's error message.
3. Under **OAuth**, note the **App ID** and **App Secret** -- these become
   `WIX_APP_ID` / `WIX_APP_SECRET`.
4. Under **Webhooks**, add a webhook:
   - API Category: **App Management**
   - Event: **App Instance Installed**
   - Callback URL: `https://<your-api-service>.onrender.com/api/wix/webhooks/app-instance-installed`
     (you'll only have this URL after the API's first deploy -- add it once
     you do)
   - Click **Get Public Key** and save it -- this becomes `WIX_WEBHOOK_PUBLIC_KEY`.
5. Once the API is deployed and the webhook URL is set, install the app on
   your own site: from the app's dashboard, use **Test Your App** (or the
   install link Wix provides) and select your site. You'll be prompted to
   grant the permissions from step 2 -- approve them.
6. The dashboard's **Connect Wix** button (under "Show website traffic
   correlation") also links to the same install flow, if you'd rather start
   from there. It doesn't redirect you back to the dashboard afterward --
   `/installer/install` rejects a `redirectUrl` param unless that exact URL
   is pre-registered somewhere Wix doesn't expose for a self-managed app
   with no dashboard-page extension, so the app just omits it. You'll land
   on Wix's own generic confirmation page after approving; go back to the
   dashboard tab and refresh to see the connected status (the backend
   already has it via the webhook regardless of where the browser ends up).

## 3. Create a TikTok developer app (one-time, optional)

Skip this section if you don't want the TikTok side.

1. Go to [developers.tiktok.com/apps](https://developers.tiktok.com/apps) and
   create a new app.
2. Add the **Login Kit** product, and under its settings request these
   scopes:
   - `user.info.basic` -- profile (display name, username).
   - `video.list` -- your own posted videos and their view/like/comment/
     share counts.
3. Note the app's **Client Key** and **Client Secret** -- these become
   `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET`.
4. Add a redirect URI. Locally this is
   `http://localhost:8000/api/tiktok/oauth/callback`; on Render it'll be
   `https://<your-api-service>.onrender.com/api/tiktok/oauth/callback` (add
   it once you have the real Render URL after the first deploy).
5. TikTok requires the account being authorized to be a **Business** or
   **Creator** account (TikTok app → Settings → Account → Switch to
   Business/Creator Account) for video-list API access.
6. Since this app only ever authorizes its own owner's account, TikTok's
   app review process for public distribution shouldn't be required --
   check the app dashboard for whether it needs to be moved out of
   "Sandbox"/development mode to authorize your own account; if so, follow
   whatever TikTok's dashboard prompts for that (this wasn't verified live,
   see the note at the top of this README).

## 4. Connect the Video Analyzer app (one-time, optional)

Skip this section if you don't have a Video Analyzer app (the separate
sibling app that does AI topic/performance analysis on individual
videos) deployed. When configured, the post detail drawer gets an
**Analyze** button that triggers or displays that app's analysis for the
post's video.

This isn't a public third-party API -- it's a direct connection to that
app's own Render service and Postgres database, so there's no developer
app to register. You just need three values from that app's own Render
dashboard:

1. **`VIDEO_ANALYZER_APP_URL`** -- the Video Analyzer app's own Render
   URL (e.g. `https://video-analysis-ai.onrender.com`). Used to trigger
   new analyses via its `/api/analyze` endpoint.
2. **`VIDEO_ANALYZER_AUTH_TOKEN`** -- the token that app's own
   `/api/analyze` endpoint expects (check that app's environment
   variables / `mcp_server.py` for the name it uses, e.g. `MCP_AUTH_TOKEN`).
3. **`VIDEO_ANALYZER_DATABASE_URL`** -- the **External Database URL** of
   that app's own Postgres instance, from its Render dashboard. This is a
   direct, read-only connection used to read analysis results (there's no
   REST endpoint for reading results, only for triggering) -- the same
   way that app's own MCP server reads them.

## 5. Connect an LLM (Claude, ChatGPT, or anything else that speaks MCP)

`mcp_server/` is a small, separate read-only [MCP](https://modelcontextprotocol.io)
server exposing Superlunar's own posts/metrics, Wix leads (form
submissions), and website traffic -- so an LLM can reason over "which
content brought in project/audit leads" directly from a chat, rather
than you eyeballing the traffic chart.

It's a separate Render service from `analytics-dash-api` on purpose:
the `mcp` package's current major version needs a much newer
starlette/pydantic than the API's pinned versions tolerate, and
bumping those shared pins just for this would risk the whole dashboard
for an unrelated feature. It reads the same Postgres database directly
over a raw SQL connection (not the backend's ORM models), so there's no
shared Python dependency surface between the two services at all.

Auth works two ways, both checked on every request except `/healthz`:

1. A shared bearer token you set yourself (`MCP_AUTH_TOKEN`) -- paste it
   straight into any connector UI that just takes a token/API key (this
   is what Claude's custom connector setup offers).
2. A minimal hand-rolled OAuth 2.1 authorization-code + PKCE flow (see
   `mcp_server/server.py`) -- for ChatGPT's custom MCP connector, which
   (as of this writing) only offers "No authentication" or a real OAuth
   handshake, with no field to just paste a static token. It's a single
   fixed public client, no client secret, and `/authorize` just asks for
   `MCP_AUTH_TOKEN` again as a login password -- not real OAuth-spec
   multi-user auth, since this is still one person's own private
   connector to their own data, just shaped the way ChatGPT's UI expects.
   Issued codes/tokens are stored in two small tables in the same
   Postgres database (`mcp_oauth_codes`, `mcp_oauth_tokens`, created on
   startup if missing) rather than kept in process memory -- Render can
   run more than one instance of a web service behind its load
   balancer, so a token minted by whichever instance handled `/token`
   has to be visible to whichever different instance handles the next
   `/mcp` call, which an in-memory store can't guarantee.

Superlunar-only for now (Tinasuze's content doesn't move Superlunar's
own leads, so mixing it in would just be noise for this specific
question) -- see `mcp_server/server.py`'s `BRAND` constant if that
changes later.

**Setup, after deploying `analytics-dash-mcp` (see the next section):**

1. Generate a token: `python -c "import secrets; print(secrets.token_urlsafe(32))"`
2. Set it as `MCP_AUTH_TOKEN` on the `analytics-dash-mcp` service and redeploy.
3. In Claude (claude.ai → Settings → Connectors → Add custom connector,
   or the equivalent in Claude Code's own connector settings), add the
   service's URL with `/mcp` on the end (e.g.
   `https://analytics-dash-mcp.onrender.com/mcp`), and paste the token
   wherever it asks for a bearer token / API key / custom header
   (`Authorization: Bearer <token>`).
4. In ChatGPT (Settings → Connectors → Create → Add custom MCP server,
   naming/location may move around): set the **Server URL** to the same
   `/mcp` URL, and for **Authentication**, choose the OAuth option --
   if it asks you to register a client yourself ("User-Defined OAuth
   Client" or similar), use:
   - **OAuth client ID**: `superlunar-analytics-mcp`
   - **OAuth client secret**: leave blank
   - **Token endpoint auth method**: `none`

   When ChatGPT opens the authorize page, it'll ask for a password --
   that's `MCP_AUTH_TOKEN` again, typed in rather than pasted into a
   connector field.

The exact steps/wording in either product's UI can change without
notice -- if a step above doesn't match what you see, the two things
that matter are: the full server URL ending in `/mcp`, and the token
going in as an `Authorization: Bearer` header somewhere in that UI.

Three tools are exposed: `list_posts`, `list_leads`,
`get_daily_traffic` -- each takes an optional date range, so you can
ask something like "what did we post in the week before each Project
Inquiry submission this quarter" and let the model pull both sides and
look for a pattern itself, rather than this server trying to
precompute "the" correlation for you.

## 6. Deploy to Render

1. Push this repo to GitHub/GitLab and create a new **Blueprint** in Render
   pointing at it -- Render will read `render.yaml` and provision the
   database, API, cron job, MCP server, and static site.
2. Generate an encryption key locally:
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
3. On **both** the `analytics-dash-api` service and the `analytics-dash-sync`
   cron job (Environment tab on each), set the same values:
   - `TOKEN_ENCRYPTION_KEY` -- the key from step 2
   - `META_APP_ID` / `META_APP_SECRET` -- from step 1
   - If using TikTok: `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET` -- from step 3

   These have to match exactly on both services, since they encrypt and
   decrypt the same stored OAuth tokens. (Render blueprints can't predefine
   a shared group with values you fill in after creation, so it's two
   copy-pastes instead of one.)
4. On the `analytics-dash-api` service, also set:
   - `INSTAGRAM_REDIRECT_URI` = `https://<api-service>.onrender.com/api/instagram/oauth/callback`
     (and add this same URL to the Meta app's Valid OAuth Redirect URIs)
   - If using TikTok: `TIKTOK_REDIRECT_URI` = `https://<api-service>.onrender.com/api/tiktok/oauth/callback`
     (and add this same URL as the TikTok app's redirect URI)
   - `FRONTEND_BASE_URL` = `https://<frontend-service>.onrender.com`
   - If using Wix: `WIX_APP_ID`, `WIX_APP_SECRET`, `WIX_WEBHOOK_PUBLIC_KEY`
     from step 2 above
   - If using the Video Analyzer: `VIDEO_ANALYZER_APP_URL`,
     `VIDEO_ANALYZER_AUTH_TOKEN`, `VIDEO_ANALYZER_DATABASE_URL` from step 4
     above
5. If using Wix: on the `analytics-dash-sync` cron job, also set
   `WIX_APP_ID` / `WIX_APP_SECRET` (must match the API service exactly).
6. On the `analytics-dash-frontend` service, set:
   - `VITE_API_BASE_URL` = `https://<api-service>.onrender.com`
7. Redeploy the API and frontend services so the new env vars take effect,
   then open the frontend URL and click **Connect Instagram** (and, if
   using Wix, install the Wix app on your site per step 2.5 above; if using
   TikTok, click **Connect TikTok**).

Note: Render has no free tier for cron jobs (~$1/month minimum on the
cheapest paid plan); the API and static site do run on the free plan.

## 7. Local development

Backend:

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in META_APP_ID / META_APP_SECRET / TOKEN_ENCRYPTION_KEY / WIX_*
alembic upgrade head
uvicorn app.main:app --reload
```

Frontend:

```bash
cd frontend
npm install
cp .env.example .env.local   # VITE_API_BASE_URL=http://localhost:8000
npm run dev
```

Visit `http://localhost:5173`, click **Connect Instagram**, and authorize.
Then click **Sync now** to pull your posts, or run the same sync manually
with `python sync_cron.py` from `backend/`.

Testing the Wix webhook locally requires a public URL (Wix can't reach
`localhost`) -- use a tunnel tool (e.g. ngrok) and point the app's webhook
Callback URL at the tunnel's address while developing.

MCP server (own venv -- deliberately not installed alongside the backend's,
see section 5):

```bash
cd mcp_server
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
MCP_AUTH_TOKEN=dev-token DATABASE_URL=postgresql://localhost/analytics_dash python server.py
```

A local LLM client won't be able to reach `localhost` either -- this is
mainly for checking the tools/queries themselves (e.g. with the `mcp`
package's own client, or a raw `curl -H "Authorization: Bearer dev-token"`
against `/mcp`) before deploying.

## Notes on what's actually available from Instagram

- **Views, reach, likes, comments, saves, shares, total interactions**:
  available per post.
- **Profile visits and bio-link taps per post**: available via Instagram's
  `profile_activity` breakdown metric on feed/reel posts -- this is separate
  from the account-level `profile_views`/`website_clicks` metrics Meta
  deprecated in Jan 2025, and survived that deprecation.
- **Watch time**: Reels expose an average watch-time metric; total watch
  time is stored too where the API provides it.
- **Topic detection**: not an Instagram feature. The `posts.topic` column
  and the dashboard's topic badge exist but are left `null` for now -- you
  chose to skip this for the first version. When you want it, the natural
  approach is a Claude API call per post caption (see
  `backend/app/services/instagram_sync.py` for where to hook it in).
- Meta has changed which metrics are valid multiple times over the last two
  years. If a sync run starts failing with "Invalid metric" errors, check
  `backend/app/integrations/instagram/client.py` against
  [Meta's current Instagram Media Insights docs](https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights/).

## Notes on what's actually available from Wix

- **Sessions, views, unique visitors, per-page breakdown**: from the
  `traffic` semantic model, bucketed daily. This is what feeds the traffic
  chart and the top-pages list.
- **Form submissions** (e.g. project applications), with every question's
  actual answer (first name, custom checkbox/dropdown responses, etc.):
  from Wix's Form Submission + Form Schema APIs
  (`backend/app/integrations/wix/forms_client.py`), not the analytics
  semantic model -- that API only ever returns real completed submissions
  with a genuine permanent ID and the full raw answer set, so there's no
  page-view/bot noise to filter and no timezone-boundary dedup concern
  the way the semantic-model-based traffic sync has. Clicking a row in
  "Recent applications" opens a detail drawer (like the Instagram post
  drawer) showing every answered question with its real label, pulled
  from `GET /api/website/form-schema`. Wix returns every form on the site
  together, so the dashboard shows a toggle for which form(s) count as
  "Applications" -- each gets its own color-coded line on the combined
  traffic/forms chart. Pick from `GET /api/website/form-names` once some
  submissions have synced.
- All three APIs' field names were confirmed live against a real Wix Studio
  site, but Wix doesn't publicly document the full field list the way Meta
  does -- if a sync starts failing, check
  `backend/app/integrations/wix/client.py`'s field lists against
  `GET /analytics/semantic-model/v3/semantic-models/{id}` for the
  `traffic`/`forms-actions` model IDs.
- **Sync only re-processes a rolling 60-day window** after the first
  connection (`ROLLING_REFRESH_DAYS` in `wix_sync.py`); the one-time initial
  connection backfills 1000 days (`FULL_BACKFILL_DAYS` -- covers the earliest
  data confirmed on the reference site; check your own site's actual history
  via `GET /analytics/semantic-model/v3/semantic-models/query-data` if
  you need to adjust it, since Wix's own retention is the real limit, not
  this number). If a query/filter change needs to correct data older than
  60 days -- e.g. a stricter filter that should purge rows a past bug
  over-synced -- a normal sync's delete-then-reinsert never reaches that
  far back, so the bad rows just sit there. Use "Force full resync" in the
  traffic panel (or `POST /api/wix/sync?full=true`) to re-run the full
  backfill window and actually clean it up. This takes longer than a
  normal sync.
- Wix's install model has no refresh token to rotate -- the backend mints a
  new short-lived (4h) access token on every sync run using just
  `WIX_APP_ID`/`WIX_APP_SECRET`/the stored `instance_id`.

## Notes on what's actually available from TikTok

- Video performance (views/likes/comments/shares) comes straight off each
  video object from `video.list` -- unlike Instagram, there's no separate
  per-post insights call. There's also no equivalent of Instagram's
  watch-time or profile-visit/bio-link-tap metrics available through this
  API, so those columns show "--" for TikTok posts.
- Access tokens last ~24h and are refreshed automatically using the stored
  refresh token (~365 days) -- same `access_token_encrypted`/
  `refresh_token_encrypted` columns on `Account` that Instagram uses.
- See the caveat at the top of this README: the exact TikTok API shapes
  used here haven't been confirmed against a live call.

## Notes on what's actually available from the Video Analyzer app

- This integration is read-only against that app's own database for
  results, plus one write call (its `/api/analyze` endpoint) to trigger a
  new analysis -- it never writes to that app's database directly.
- Analyses typically take 3-9 minutes to run on that app's server; the
  drawer polls for completion while a result is "processing".
- Clicking **Analyze** first checks whether that video (matched by its
  Instagram/TikTok permalink, normalized the same way that app's own
  `normalize_video_url()` does) already has *any* analysis in that app's
  database -- from its own web UI, a direct MCP call, or an earlier click
  here -- and reuses it instead of triggering a duplicate run. **Re-analyze**
  skips that reuse check and always starts a fresh run.
- Results are cached locally in `post_video_analyses` (one row per post) so
  the drawer doesn't need a cross-database read on every open; a
  still-processing row is re-checked against that app's database each time
  its detail is requested.
- All three `VIDEO_ANALYZER_*` settings are optional. With any of them
  unset, the drawer still shows the **Analyze** button (it doesn't know
  ahead of time whether the backend is configured), but clicking it
  returns an error instead of starting an analysis.

## What's scaffolded but not built yet

- **Threads**: no integration started. The `Platform` enum and the
  `posts` / `post_metric_snapshots` tables are already platform-agnostic,
  so no schema changes should be needed -- follow the same shape as
  `backend/app/integrations/tiktok/` (oauth.py + client.py +
  `services/<platform>_sync.py` + `api/<platform>.py`, wired into
  `sync_cron.py` and `app/main.py`).
