# basarai Development Guidelines

- **Data**: Supabase PostgreSQL, with read-only views `admin_stats` and `admin_brand_overview`
- **Storage**: public `brand-assets` bucket for logos and generated images (`brands/{brandId}/generations/{generationId}.png`)
- **Provider keys**: Supabase Vault, referenced by `vault_secret_id`
- **Container**: multi-stage Docker build, tini, Node.js 20, Python 3.13, uvicorn


## Commands

```bash
# Backend
cd backend && pytest && ruff check .

# Frontend
cd frontend && npm run dev
```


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



### CRITICAL: API Key Migration (2026-03)

Supabase deprecated legacy key names. This project uses the NEW naming:
- **Backend**: `SUPABASE_SECRET_KEY` (was `SUPABASE_SERVICE_ROLE_KEY`) — the only backend key needed for DB, storage, and vault
- **Frontend**: `NEXT_PUBLIC_SUPABASE_URL` stays (next/image remotePatterns for Storage). Do NOT add `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` — auth is Clerk, not Supabase Auth
- **Removed entirely**: `SUPABASE_ANON_KEY`, `SUPABASE_JWT_SECRET`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` — dead code, do NOT re-add
- **JWT verification**: Clerk session JWTs, RS256 via `PyJWKClient`. Issuer is `CLERK_ISSUER`; JWKS is `{CLERK_ISSUER}/.well-known/jwks.json`. `azp` must be in `CLERK_AUTHORIZED_PARTIES`. Do not use HS256 or a shared secret
- Docs: https://supabase.com/docs/guides/api/api-keys | https://clerk.com/docs/backend-requests/handling/manual-jwt
- `get_user_client()` was deleted (dead code) — only `get_service_client()` exists


## Agent skills

### Issue tracker

GitHub Issues on the fork `mahmoudelnaggar2/basarai` (not upstream). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

