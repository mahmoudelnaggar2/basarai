'use client'

import { useEffect, useState } from 'react'
import { Check, Copy } from 'lucide-react'
import { Button } from '@/components/ui/button'

/** Text to paste elsewhere, with a button that copies it. */
export function CopyField({ label, value }: { label: string; value: string }) {
  const [result, setResult] = useState<'copied' | 'failed' | null>(null)

  useEffect(() => {
    if (result !== 'copied') return
    const timer = setTimeout(() => setResult(null), 2000)
    return () => clearTimeout(timer)
  }, [result])

  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setResult('copied')
    } catch {
      // Blocked by the browser, or the page isn't on HTTPS
      setResult('failed')
    }
  }

  return (
    <div>
      <div className="flex items-start gap-2">
        <code className="min-w-0 flex-1 select-all break-words rounded-md border bg-secondary px-3 py-2 font-mono text-[12px] leading-[18px]">
          {value}
        </code>
        <Button
          type="button"
          variant="outline"
          className="h-9 w-[88px] shrink-0"
          onClick={copy}
          aria-label={`Copy ${label}`}
        >
          {result === 'copied' ? <Check aria-hidden /> : <Copy aria-hidden />}
          {result === 'copied' ? 'Copied' : 'Copy'}
        </Button>
      </div>
      <p role="status" className={result === 'failed' ? 'mt-1.5 text-[12px] text-destructive' : 'sr-only'}>
        {result === 'copied' && 'Copied'}
        {result === 'failed' && "Couldn't copy. Select the text and copy it yourself."}
      </p>
    </div>
  )
}
