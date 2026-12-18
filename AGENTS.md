# basarai Development Guidelines

Auto-generated from all feature plans. Last updated: 2026-12-19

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


<!-- MANUAL ADDITIONS START -->

## Workflow

- Feature specs live in `specs/<feature-id>/` (e.g., `specs/001-foundation/spec.md`)
- Use speckit slash commands (`/speckit.specify`, `/speckit.plan`, `/speckit.tasks`, `/speckit.implement`) for the full feature lifecycle
- Feature branches follow `NNN-feature-name` convention (e.g., `002-dockerization`)
- Always run `/speckit.analyze` after generating tasks to check cross-artifact consistency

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

<!-- MANUAL ADDITIONS END -->
