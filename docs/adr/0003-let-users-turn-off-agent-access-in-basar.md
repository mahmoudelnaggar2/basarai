# Let users turn off agent access in Basar

[ADR-0001](0001-check-agent-tokens-with-clerk.md) says disconnecting an agent must stop it immediately. Clerk has no documented screen or API that lets a user end an agent's access without the agent's own token, and we don't store those. Each user therefore gets one switch on the Account page, on by default. Every agent request reads it after Clerk's check and never from a cache. While it is off, all of that user's agents are refused, including newly connected ones.

## Considered Options

- **Storing agent tokens so Basar can revoke them**: would allow disconnecting one agent at a time. Rejected because it means keeping credentials that can spend a user's money.
- **A switch for each agent**: more precise, but an agent could get around it by connecting again under another client.
- **Answering 401 while the switch is off**: agents treat it as a reason to sign in again, which can't help. We answer 403 with a message that says who can turn access back on, and without the header that asks agents to sign in.

## Consequences

- Turning the switch back on lets every agent with a valid token work again, so users should also disconnect agents they no longer want.
- Requests and generations that have already started are allowed to finish, because the provider may already have charged for them.
- Every agent request adds a database read. If the switch can't be read, agents are refused.
