import { Badge } from '@/components/ui/badge'

/** Marks a generation that an agent made, rather than the user on the web. */
export function AgentBadge() {
  return (
    <Badge className="normal-case tracking-normal">
      <span className="sr-only">Made by an </span>
      Agent
    </Badge>
  )
}
