import { Hand, Link2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router'

import { call, client } from '@/api/client'
import { useForceFeedback } from '@/api/forceFeedback'
import { useRobot } from '@/api/robot'
import { useEvents, type StreamEvent } from '@/api/stream'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Spinner } from '@/components/ui/Spinner'
import { Switch } from '@/components/ui/Switch'
import { useAction } from '@/lib/useAction'

/** Whether the followers mirror their leaders, read again whenever any controller is retuned. */
function useEngaged(): [boolean | null, () => void] {
  const [engaged, setEngaged] = useState<boolean | null>(null)
  const reload = useCallback(() => {
    call(client.GET('/api/v1/engagement')).then(
      (engagement) => setEngaged(engagement.engaged),
      () => setEngaged(null)
    )
  }, [])
  useEffect(reload, [reload])
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings') reload()
      },
      [reload]
    )
  )
  return [engaged, reload]
}

/** While the leader arms drive: disengage to hold the followers still and reposition the leaders, engage to move each
 *  follower to its leader and mirror again. It says what the followers do, in place of the hint under the record
 *  button, or `holding`, which followers hold still for a leader joint out, while there are any. */
export function Engage({ holding }: { holding: string | null }) {
  const [engaged, reload] = useEngaged()
  const action = useAction()
  if (engaged === null) return null
  const put = (next: boolean) =>
    action.run(next ? 'engage' : 'disengage', async () => {
      await call(client.PUT('/api/v1/engagement', { body: { engaged: next } }))
      reload()
    })

  return (
    <div className="flex shrink-0 flex-col gap-1.5" data-testid="engage">
      <Button
        variant={engaged ? 'quiet' : 'dark'}
        className="h-12 rounded-lg text-[16px]"
        disabled={action.pending !== null}
        onClick={() => void put(!engaged)}
      >
        {action.pending !== null ? <Spinner /> : engaged ? <Hand /> : <Link2 />}
        {engaged ? 'Disengage' : 'Engage'}
      </Button>
      <span className="px-1 text-center text-[13px] text-muted">
        {engaged && holding !== null
          ? holding
          : engaged
            ? 'The followers mirror the leader arms. Disengage to hold them still and set the leaders down anywhere'
            : 'Disengaged: the followers hold still and the leaders float. Engage moves each follower to its leader'}
      </span>
      <ForceFeedbackSwitch />
      <ErrorNote error={action.error} />
    </div>
  )
}

/** Force feedback on or off where the leaders are used, how strong it is a link away under Settings. */
function ForceFeedbackSwitch() {
  const { feedback, error, write } = useForceFeedback(useRobot())
  if (feedback === undefined) return null
  return (
    <div className="flex flex-col gap-1">
      <label className="flex items-center justify-between gap-2 rounded-md bg-surface px-3 py-2 text-sm font-medium">
        Force feedback on the leaders
        <Switch
          checked={feedback.enabled}
          onCheckedChange={(enabled) => void write({ enabled })}
          aria-label="Force feedback"
        />
      </label>
      <Link to="/settings?tab=leader-follower" className="px-1 text-[13px] text-muted underline hover:text-ink">
        Set how strong
      </Link>
      <ErrorNote error={error} />
    </div>
  )
}
