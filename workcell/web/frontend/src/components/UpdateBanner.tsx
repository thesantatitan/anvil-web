import { CircleArrowUp } from 'lucide-react'
import { useCallback, useState } from 'react'

import { call, client, errorText, orAskPassword, type Schemas } from '@/api/client'
import { loadSoftware, newerRelease } from '@/api/software'
import dropsUrl from '@/assets/animations/openyam-drops-3d.json?url'
import { useAction } from '@/lib/useAction'
import { usePoll } from '@/lib/usePoll'

import { Animation } from './Animation'
import { PasswordDialog } from './PasswordDialog'
import { Button } from './ui/Button'

// The backend asks PyPI every 15 minutes; the page asks the backend this often, so a new release shows within the two.
const CHECK_MS = 10 * 60 * 1000
// How often a running update is asked after; the backend restarts at its end, and the page reloads into the new build.
const UPDATE_POLL_MS = 2000

/**
 * Across the top of every page while PyPI has a newer release than this machine runs, where the page can install it.
 * No way to close it but updating: a notice among the others is one an operator dismisses and forgets.
 */
export function UpdateBanner() {
  const [status, setStatus] = useState<Schemas['SoftwareStatus'] | undefined>(undefined)
  const [asking, setAsking] = useState(false)
  // What the update this banner started installs; one started from Settings may be to a beta, which the status omits.
  const [updatingTo, setUpdatingTo] = useState<string | null>(null)
  const action = useAction()
  const check = useCallback(() => void loadSoftware().then(setStatus, () => undefined), [])
  const updating = status?.updating === true
  usePoll(check, updating ? UPDATE_POLL_MS : CHECK_MS)

  const update = useCallback(async (password: string | null) => {
    const started = await call(client.POST('/api/v1/system/software/update', { body: { password, betas: false } }))
    setUpdatingTo(newerRelease(started, started.installed))
    setStatus(started)
  }, [])

  if (status === undefined || status.command !== null || (!status.update_available && !updating)) return null
  return (
    <div role="status" className="flex shrink-0 items-center gap-4 border-b-2 border-warn bg-warn-bg px-6 py-3">
      <CircleArrowUp className="size-6 shrink-0 text-warn" />
      <div className="flex min-w-0 flex-1 flex-col gap-0.5 text-sm">
        <span className="font-semibold text-ink">
          {updating
            ? `Updating${updatingTo === null ? '' : ` to ${updatingTo}`}: the page reloads when it is done`
            : `${newerRelease(status, status.installed)} is available; the robot’s computer runs anvil-web ${status.installed}`}
        </span>
        <span className="text-ink-2">
          {action.error !== null
            ? errorText(action.error)
            : updating
              ? null
              : 'Updating restarts the web app, so bring the robot down and stop any recording first.'}
        </span>
      </div>
      {updating ? (
        // An OpenYAM picking up the dots of a “…” and dropping them back, for as long as the update takes.
        <Animation src={dropsUrl} className="-my-3 h-16 w-22 shrink-0" />
      ) : (
        <Button
          variant="primary"
          size="sm"
          disabled={action.pending !== null}
          onClick={() =>
            void action.run('update', () =>
              orAskPassword(
                () => update(null),
                () => setAsking(true)
              )
            )
          }
        >
          Update
        </Button>
      )}
      <PasswordDialog
        open={asking}
        title="Update"
        description="This runs as root, so it takes your password on the robot’s computer. It is handed to sudo and kept nowhere."
        confirm="Update"
        onSubmit={update}
        onClose={() => setAsking(false)}
      />
    </div>
  )
}
