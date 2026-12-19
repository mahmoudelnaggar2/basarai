# Run agent generations in the backend process

A generation can take up to two minutes, but Codex stops a tool call after 60 seconds by default. Agents therefore get a generation ID straight away and check back for the result, while the work runs as a background task inside the existing FastAPI process. This keeps the single-container deployment. Web generations still wait for the result.

## Considered Options

- **A job queue with a separate worker**: survives restarts, but adds infrastructure the current volume doesn't justify.
- **Making the agent wait**: the simplest choice, but it exceeds Codex's default limit, and a dropped connection could lose track of an image the user has paid for.

## Consequences

- A restart interrupts running generations. Any left unfinished for several minutes are marked failed.
- Interrupted generations are never retried automatically, because the provider may already have charged the user.
