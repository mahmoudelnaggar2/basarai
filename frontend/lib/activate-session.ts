import type { useClerk } from '@clerk/nextjs'
import { isClerkAPIResponseError } from '@clerk/nextjs/errors'

type Clerk = ReturnType<typeof useClerk>

const ACTIVATION_TIMEOUT_MS = 15_000

/** Clerk created the session, but the browser could not fetch a token for it. */
export class SessionActivationError extends Error {
  constructor() {
    super(
      "You're signed in, but we couldn't reach the sign-in service to open your session. Check your connection, VPN or proxy, then try again.",
    )
    this.name = 'SessionActivationError'
  }
}

/**
 * Makes a session active and confirms it has a token, so the server will accept
 * the next navigation. setActive alone is not enough: when the token request
 * fails it either retries for minutes or, if the browser reports being offline,
 * resolves without setting the session cookie.
 */
export async function activateSession(clerk: Clerk, sessionId: string): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new SessionActivationError()), ACTIVATION_TIMEOUT_MS)
  })

  async function activate() {
    await clerk.setActive({ session: sessionId })
    if (!(await clerk.session?.getToken())) throw new SessionActivationError()
  }

  try {
    await Promise.race([activate(), timeout])
  } catch (err) {
    throw isClerkAPIResponseError(err) ? err : new SessionActivationError()
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Recovers from Clerk's "already signed in" error by activating the session this
 * browser already holds. Returns false when the error is something else, or the
 * session belongs to a different email than the one entered.
 */
export async function resumeExistingSession(
  clerk: Clerk,
  err: unknown,
  email: string,
): Promise<boolean> {
  if (!isClerkAPIResponseError(err) || err.errors[0]?.code !== 'session_exists') return false

  const entered = email.trim().toLowerCase()
  const existing = clerk.client?.signedInSessions.find((session) =>
    session.user?.emailAddresses.some((e) => e.emailAddress.toLowerCase() === entered),
  )
  if (!existing) return false

  await activateSession(clerk, existing.id)
  return true
}
