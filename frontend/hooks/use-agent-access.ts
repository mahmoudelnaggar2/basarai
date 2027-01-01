'use client'

import { useEffect, useState } from 'react'
import { apiRequest } from '@/lib/api'
import { AgentAccess } from '@/types'

export function useAgentAccess() {
  const [serverUrl, setServerUrl] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    apiRequest<AgentAccess>('/me/agent-access')
      .then((access) => setServerUrl(access.server_url))
      .catch(() => setFailed(true))
  }, [])

  return { serverUrl, failed }
}
