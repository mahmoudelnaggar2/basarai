'use client'

import { useState } from 'react'
import { cn } from '@/lib/utils'

interface AgentAccessSwitchProps {
  enabled: boolean
  /** Returns what is wrong, or null if it was saved. */
  onSave: (enabled: boolean) => Promise<string | null>
}

export function AgentAccessSwitch({ enabled, onSave }: AgentAccessSwitchProps) {
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function toggle() {
    if (saving) return
    setSaving(true)
    setError(null)
    setError(await onSave(!enabled))
    setSaving(false)
  }

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-4">
        <h2 id="agent-access" className="font-medium">Agent access</h2>
        <div className="flex items-center gap-2">
          <span role="status" className="text-muted-foreground">
            {saving ? 'Saving…' : enabled ? 'On' : 'Off'}
          </span>
          {/* Not disabled while saving, which would drop keyboard focus */}
          <button
            type="button"
            role="switch"
            aria-checked={enabled}
            aria-disabled={saving}
            aria-labelledby="agent-access"
            aria-describedby="agent-access-help"
            onClick={toggle}
            className={cn(
              'inline-flex h-6 w-11 shrink-0 items-center rounded-full border px-0.5 transition-colors duration-fast ease-out focus-visible:outline-none focus-visible:border-brand focus-visible:shadow-[0_0_0_3px_var(--brand-ring)] aria-disabled:opacity-50',
              enabled ? 'border-brand bg-brand' : 'border-muted-foreground bg-secondary',
            )}
          >
            <span
              className={cn(
                'size-4 rounded-full transition-transform duration-fast ease-out',
                enabled ? 'translate-x-[22px] bg-white' : 'bg-muted-foreground',
              )}
            />
          </button>
        </div>
      </div>
      <p id="agent-access-help" className="text-muted-foreground">
        {enabled
          ? 'Turn this off to stop all your agents from their next request. Images they have already started will still finish.'
          : 'Basar refuses all your agents. If you turn this on, agents that are still signed in can work again, so first disconnect any you no longer want.'}
      </p>
      {error && <p role="alert" className="text-destructive">{error}</p>}
    </section>
  )
}
