import { Download } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

import { call, client, orAskPassword, type Schemas } from '@/api/client'
import { loadNewestBeta, loadPort, loadSoftware, newerRelease } from '@/api/software'
import { ErrorNote } from '@/components/ErrorNote'
import { PasswordDialog } from '@/components/PasswordDialog'
import { Button } from '@/components/ui/Button'
import { Card, CardLabel } from '@/components/ui/Card'
import { useAction } from '@/lib/useAction'
import { usePoll } from '@/lib/usePoll'

import { useLoaded } from '../robot-info/data'

import { Port } from './Port'
import { Restart } from './Restart'

// How often the page asks how an update is going; the backend restarts at its end, so some asks go unanswered.
const UPDATE_POLL_MS = 2000

/** The releases this machine runs and the newest on PyPI, the update between them, and the newest beta. */
export function Software() {
  const software = useLoaded(loadSoftware)
  const port = useLoaded(loadPort)
  // The cards below the first come in together once every ask has answered, so none moves another as it loads.
  const settled = [software, port].every((loaded) => loaded.value !== undefined || loaded.error !== null)
  const action = useAction()
  // What the password is asked for: the update, to the newest beta or not.
  const [asking, setAsking] = useState<{ betas: boolean } | null>(null)
  // The newest release, betas among them, once asked for: PyPI is asked only then.
  const [beta, setBeta] = useState<Schemas['BetaRelease'] | null>(null)
  // The release the machine ran when the update started: the page reloads into the new one once the backend reports it.
  const [updatingFrom, setUpdatingFrom] = useState<string | null>(null)
  // What the update this page started installs: the newest final release, or the newest beta, which the status omits.
  const [updatingTo, setUpdatingTo] = useState<string | null>(null)
  const status = software.value
  // Until the backend says it is done: unanswered while it restarts, it keeps the last answer, which said running.
  const updating = status?.updating === true
  const { reload: reloadSoftware } = software

  usePoll(reloadSoftware, updating ? UPDATE_POLL_MS : null)
  // Done and on the old release is a failed update, which the log below says the why of.
  useEffect(() => {
    if (updatingFrom !== null && status !== undefined && status.installed !== updatingFrom) window.location.reload()
  }, [updatingFrom, status])

  const update = useCallback(
    async (password: string | null, betas: boolean) => {
      const started = await call(client.POST('/api/v1/system/software/update', { body: { password, betas } }))
      setUpdatingFrom(started.installed)
      setUpdatingTo(newerRelease(betas && beta !== null ? beta : started, started.installed))
      reloadSoftware()
    },
    [reloadSoftware, beta]
  )

  const startUpdate = (betas: boolean) =>
    void action.run('update', () =>
      orAskPassword(
        () => update(null, betas),
        () => setAsking({ betas })
      )
    )

  const latest = status?.latest ?? null
  let summary = 'Checking…'
  if (updating) summary = updatingTo === null ? 'Updating…' : `Updating to ${updatingTo}…`
  else if (status?.update_available) summary = `${newerRelease(status, status.installed)} is available`
  else if (status !== undefined && latest === null) summary = 'Cannot reach PyPI to check for updates'
  else if (status !== undefined) summary = 'Up to date'

  return (
    <div className="flex flex-col gap-4">
      <Card className="gap-3">
        <div className="flex items-start justify-between gap-6">
          <div className="flex flex-col gap-1">
            <CardLabel>Software</CardLabel>
            <span className="text-[17px] font-semibold">{summary}</span>
            <p className="max-w-150 text-sm leading-5 text-muted">
              {status === undefined
                ? ''
                : status.command !== null
                  ? `Installed some other way than uv tool, so update it with: ${status.command}.`
                  : 'Updating restarts the web app, so the robot must be deactivated.'}
            </p>
          </div>
          {/* Whenever the page can update, not only once the backend's check found a newer release: the update asks
              PyPI itself, so it never waits on that check. */}
          {(status === undefined || status.command === null) && (
            <Button
              variant="primary"
              size="md"
              // Its place kept while the first answer comes, so the summary beside it does not move.
              className={status === undefined ? 'invisible' : undefined}
              disabled={status === undefined || updating || action.pending !== null}
              onClick={() => startUpdate(false)}
            >
              Update
            </Button>
          )}
        </div>
        {(status?.log.length ?? 0) > 0 && (
          <details open={updating}>
            <summary className="cursor-pointer text-sm text-muted">The last update&rsquo;s log</summary>
            <pre className="mt-2 max-h-60 overflow-auto rounded-sm bg-surface p-3 text-xs leading-5">
              {status?.log.join('\n')}
            </pre>
          </details>
        )}
      </Card>
      {settled && port.value !== undefined && <Port status={port.value} />}
      {settled && (
        <Card className="gap-3">
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
            <div className="flex flex-col gap-1">
              <CardLabel>Beta releases</CardLabel>
              <span className="text-[17px] font-semibold">
                {status?.betas === true ? 'The robot’s computer runs a beta' : 'Final releases'}
              </span>
              <p className="max-w-150 text-sm leading-5 text-muted">{betaSummary(beta, status?.installed)}</p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button
                variant="quiet"
                size="md"
                disabled={action.pending !== null}
                onClick={() => void action.run('beta', async () => setBeta(await loadNewestBeta()))}
              >
                {action.pending === 'beta' ? 'Checking…' : 'Check for a beta'}
              </Button>
              {beta?.update_available === true && status?.command === null && (
                <Button
                  variant="primary"
                  size="md"
                  disabled={updating || action.pending !== null}
                  onClick={() => startUpdate(true)}
                >
                  Update to the beta
                </Button>
              )}
            </div>
          </div>
        </Card>
      )}
      {settled && <Restart />}
      {settled && (
        <Card className="gap-3">
          <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
            <div className="flex flex-col gap-1">
              <CardLabel>Diagnostics</CardLabel>
              <span className="text-[17px] font-semibold">A file for Anvil support</span>
              <p className="max-w-150 text-sm leading-5 text-muted">
                The web app&rsquo;s logs, its versions, the CAN links, the cameras and the saved settings, in one file
                to send when something goes wrong. Gathering it takes a few seconds.
              </p>
            </div>
            <Button asChild variant="quiet" size="md">
              <a href="/api/v1/system/diagnostics" download>
                <Download className="size-4" />
                Download
              </a>
            </Button>
          </div>
        </Card>
      )}
      <PasswordDialog
        open={asking !== null}
        title={asking?.betas ? 'Update to the beta' : 'Update'}
        description="This runs as root, so it takes your password on the robot’s computer. It is handed to sudo and kept nowhere."
        confirm="Update"
        onSubmit={(password) => update(password, asking?.betas ?? false)}
        onClose={() => setAsking(null)}
      />
      <ErrorNote error={software.error ?? action.error} />
    </div>
  )
}

/** What checking for a beta found, in a line; before it, what a beta is. */
function betaSummary(beta: Schemas['BetaRelease'] | null, installed: string | undefined): string {
  if (beta === null) return 'Betas are releases ahead of the final ones, to try what is coming. This checks for one.'
  if (!beta.update_available) return `Nothing newer than anvil-web ${installed ?? ''}, betas included.`
  return `${newerRelease(beta, installed ?? '')} is the newest, betas included.`
}
