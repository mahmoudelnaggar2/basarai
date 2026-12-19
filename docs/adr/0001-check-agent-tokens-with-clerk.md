# Check agent tokens with Clerk on every request

Agents sign in through Clerk OAuth and can spend a user's money through their provider keys, so disconnecting an agent must stop it immediately. We use opaque access tokens and ask Clerk to verify the token on every agent request. Web sessions keep using locally verified JWTs.

## Considered Options

- **JWT access tokens, verified locally**: Clerk's default, with no network call. Rejected because a revoked token keeps working until it expires, which can take a day.

## Consequences

- Every agent request adds a call to Clerk, and agents can't connect while Clerk is unreachable.
- Clerk's verification doesn't check the audience for us. The backend must confirm that each token was issued for Basar's MCP server.
