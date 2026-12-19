# basarai Development Guidelines

## Active Technologies
- **Backend**: Python 3.13, FastAPI, Pydantic 2, supabase-py (service client), httpx, Pillow (logo resize, post-processing, watermark), `google-genai` (Gemini images), PyJWT (Clerk tokens)
- **Frontend**: TypeScript 5, Next.js 15 (App Router), React 19, `@clerk/nextjs` 7 (login and signup use the `@clerk/nextjs/legacy` hooks), shadcn/ui conventions, Tailwind CSS 3, lucide-react
- **Data**: Supabase PostgreSQL, with read-only views `admin_stats` and `admin_brand_overview`
- **Storage**: public `brand-assets` bucket for logos and generated images (`brands/{brandId}/generations/{generationId}.png`)
- **Provider keys**: Supabase Vault, referenced by `vault_secret_id`
- **Container**: multi-stage Docker build, tini, Node.js 20, Python 3.13, uvicorn

## Project Structure

```text
backend/
frontend/
supabase/
```

## Commands

```bash
# Backend
cd backend && pytest && ruff check .

# Frontend
cd frontend && npm run dev
```

## Code Style

Python 3.13 (backend), TypeScript 5.x (frontend): Follow standard conventions

## Recent Changes
- 012-clerk-core3: Next.js 15, React 19 and Clerk Core 3
- 011-clerk-auth: Clerk replaced Supabase Auth
- 009-admin-dashboard: admin dashboard on two read-only views

## Project rules

These hold for every feature. Ask before breaking one.

- **Scope**: Basar only generates images. Users bring their own provider keys; there is no billing
- **Ownership**: each brand has one owner and no sharing. Every generation, brand kit and provider key belongs to exactly one brand
- **Access checks**: verify brand ownership on the server for every read and write; never trust a brand ID from the client. Keep RLS enabled on all tables
- **Hard delete**: deleting a brand or generation removes its database rows and its stored files. No soft delete
- **Provider keys**: store them in Supabase Vault and reference them by ID only. Never log them or send them to the client
- **Provider calls**: make them from the server only, through the official OpenAI and Gemini APIs
- **Logs**: request IDs and safe metadata only. No keys, tokens or personal data
- **Generations**: always record the prompt, provider, model, preset and image path. Output is PNG
- **Presets**: the user must choose a platform preset for each generation. No default
- **Brand kit**: the interview flow is the main way to create one; direct editing is secondary
- **History**: must be filterable by brand and provider

A feature is done when it works with OpenAI and Gemini, works with no brand kit and with a complete one, has its access rules tested or the checks documented, and any deletion is confirmed to remove both rows and files.

## Workflow

- `specs/` holds the specs of past features, kept for reference. Do not add new ones
- Feature branches follow `NNN-feature-name` convention (e.g., `002-dockerization`)

## Supabase

- Remote Supabase only — no local Supabase. Connect via `supabase link --project-ref <ref>`, push migrations with `supabase db push --remote` (CLI 3.x+ targets a local stack by default and will spin one up in Docker without `--remote`)
- Migrations: `supabase/migrations/`; config: `supabase/config.toml`

### CRITICAL: API Key Migration (2026-03)

Supabase deprecated legacy key names. This project uses the NEW naming:
- **Backend**: `SUPABASE_SECRET_KEY` (was `SUPABASE_SERVICE_ROLE_KEY`) — the only backend key needed for DB, storage, and vault
- **Frontend**: `NEXT_PUBLIC_SUPABASE_URL` stays (next/image remotePatterns for Storage). Do NOT add `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` — auth is Clerk, not Supabase Auth
- **Removed entirely**: `SUPABASE_ANON_KEY`, `SUPABASE_JWT_SECRET`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` — dead code, do NOT re-add
- **JWT verification**: Clerk session JWTs, RS256 via `PyJWKClient`. Issuer is `CLERK_ISSUER`; JWKS is `{CLERK_ISSUER}/.well-known/jwks.json`. `azp` must be in `CLERK_AUTHORIZED_PARTIES`. Do not use HS256 or a shared secret
- Docs: https://supabase.com/docs/guides/api/api-keys | https://clerk.com/docs/backend-requests/handling/manual-jwt
- `get_user_client()` was deleted (dead code) — only `get_service_client()` exists

## Deployment

- Target platform: Bunny Magic (container hosting)
- Single-container strategy: both frontend (Next.js) and backend (FastAPI) in one image
- HTTPS termination handled by platform; container serves HTTP only
- Docker commands: `make up` (build+run), `make logs`, `make down`, `make health`
- Build args (baked into JS): `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`
- Runtime env (via `--env-file backend/.env`): `SUPABASE_URL`, `SUPABASE_SECRET_KEY`, `CLERK_SECRET_KEY`, `CLERK_ISSUER`, `CLERK_AUTHORIZED_PARTIES`

## Code Review

- CodeRabbit is configured for PR reviews — expect automated review comments on PRs
- Address CodeRabbit feedback in dedicated fix commits (e.g., `fix: address CodeRabbit review feedback`)

## Agent skills

### Issue tracker

GitHub Issues on the fork `mahmoudelnaggar2/basarai` (not upstream). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

