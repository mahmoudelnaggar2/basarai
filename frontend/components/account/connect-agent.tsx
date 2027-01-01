'use client'

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { CopyField } from '@/components/account/copy-field'
import { AgentAccessSwitch } from '@/components/account/agent-access-switch'
import { useAgentAccess } from '@/hooks/use-agent-access'

const link = 'text-brand underline underline-offset-2'
const steps = 'list-decimal space-y-2 pl-5'

/** How to give Claude or Codex access to Basar. Shows nothing while agent access is off. */
export function ConnectAgent() {
  const { access, failed, save } = useAgentAccess()

  if (!access?.server_url && !failed) return null

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-[16px]">Connect an agent</CardTitle>
        <CardDescription className="text-[13px]">
          Let Claude or Codex work in Basar for you. A connected agent can see all your brands and
          their history, create and rename brands, edit brand kits, and generate images with your
          provider keys.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-6 text-[13px] leading-relaxed">
        {access?.server_url ? (
          <>
            <AgentAccessSwitch enabled={access.enabled} onSave={save} />
            {access.enabled && <Instructions serverUrl={access.server_url} />}
            <Disconnect enabled={access.enabled} />
          </>
        ) : (
          <p className="text-destructive">Couldn&apos;t load agent access. Reload the page to try again.</p>
        )}
      </CardContent>
    </Card>
  )
}

function Instructions({ serverUrl }: { serverUrl: string }) {
  const isLocal = ['localhost', '127.0.0.1'].includes(new URL(serverUrl).hostname)

  return (
    <>
      <section className="space-y-2">
        <h2 className="font-medium">Server address</h2>
        <CopyField label="server address" value={serverUrl} />
      </section>

      <section className="space-y-2">
        <h2 className="font-medium">Claude on the web or desktop</h2>
        {isLocal ? (
          <p>
            Claude needs an address it can reach from the internet, so it can&apos;t use this local
            one. Claude Code and Codex on this computer can.
          </p>
        ) : (
          <>
            <ol className={steps}>
              <li>
                Open{' '}
                <a className={link} href="https://claude.ai/customize/connectors" target="_blank" rel="noreferrer">
                  Claude&apos;s connectors
                </a>
                , select <b>Add</b>, then <b>Add custom connector</b>.
              </li>
              <li>Paste the server address and add the connector. Keep the sign-in settings Claude detects.</li>
              <li>
                Select <b>Connect</b> and sign in to Basar.
              </li>
            </ol>
            <p className="text-muted-foreground">
              On a Team or Enterprise plan, an owner adds the connector first. Then each person connects it.
            </p>
          </>
        )}
      </section>

      <section className="space-y-2">
        <h2 className="font-medium">Claude Code</h2>
        <ol className={steps}>
          <li>
            Run this in a terminal:
            <div className="mt-1.5">
              <CopyField
                label="Claude Code command"
                value={`claude mcp add --transport http --scope user basar ${serverUrl}`}
              />
            </div>
          </li>
          <li>
            In Claude Code, run <Command>/mcp</Command>, select <b>basar</b> and sign in.
          </li>
        </ol>
      </section>

      <section className="space-y-2">
        <h2 className="font-medium">Codex</h2>
        <ol className={steps}>
          <li>
            Run this in a terminal:
            <div className="mt-1.5">
              <CopyField label="Codex command" value={`codex mcp add basar --url ${serverUrl}`} />
            </div>
          </li>
          <li>
            If it doesn&apos;t ask you to sign in, run <Command>codex mcp login basar</Command>.
          </li>
        </ol>
      </section>

    </>
  )
}

function Disconnect({ enabled }: { enabled: boolean }) {
  return (
    <section className="space-y-2 border-t pt-6">
      <h2 className="font-medium">Disconnect an agent</h2>
      <p>
        {enabled && 'To stop every agent at once, turn off agent access above. '}
        To disconnect one agent, sign it out where you use it:
      </p>
      <ul className="list-disc space-y-2 pl-5">
        <li>
          <b>Claude:</b> open{' '}
          <a className={link} href="https://claude.ai/customize/connectors/yours" target="_blank" rel="noreferrer">
            your connectors
          </a>
          , select Basar and choose <b>Disconnect</b>.
        </li>
        <li>
          <b>Claude Code:</b> run <Command>claude mcp logout basar</Command>, then{' '}
          <Command>claude mcp remove basar</Command>.
        </li>
        <li>
          <b>Codex:</b> run <Command>codex mcp logout basar</Command>, then{' '}
          <Command>codex mcp remove basar</Command>.
        </li>
      </ul>
      <p className="text-muted-foreground">
        Basar can&apos;t confirm that signing out ended an agent&apos;s access. Turning off agent
        access is the sure way to stop it.
      </p>
    </section>
  )
}

function Command({ children }: { children: string }) {
  return <code className="break-words rounded bg-secondary px-1 py-0.5 font-mono text-[12px]">{children}</code>
}
