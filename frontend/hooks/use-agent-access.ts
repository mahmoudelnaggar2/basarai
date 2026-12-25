'use client'

import { useCallback, useEffect, useState } from 'react'
import { apiRequest } from '@/lib/api'
import { AgentAccess } from '@/types'

const PATH = '/me/agent-access'

export function useAgentAccess() {
  const [access, setAccess] = useState<AgentAccess | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    apiRequest<AgentAccess>(PATH)
      .then(setAccess)
      .catch(() => setFailed(true))
  }, [])

  /** Saves the switch. Returns what is wrong, or null if it was saved. */
  const save = useCallback(async (enabled: boolean): Promise<string | null> => {
    try {
      setAccess(await apiRequest<AgentAccess>(PATH, { method: 'PATCH', body: JSON.stringify({ enabled }) }))
      return null
    } catch {
      // The change may have been saved even though the answer never arrived
    }
    try {
      const current = await apiRequest<AgentAccess>(PATH)
      setAccess(current)
      if (current.enabled === enabled) return null
      return `Couldn't save the change. Agent access is still ${current.enabled ? 'on' : 'off'}.`
    } catch {
      return "Couldn't confirm the change. Reload the page to see whether agent access is on."
    }
  }, [])

  return { access, failed, save }
}
