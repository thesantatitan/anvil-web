import { useCallback } from 'react'

import { call, client } from '@/api/client'
import { useEvents, type StreamEvent } from '@/api/stream'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Card, CardLabel } from '@/components/ui/Card'
import { Switch } from '@/components/ui/Switch'
import { useAction } from '@/lib/useAction'

import { useLoaded } from '../robot-info/data'
import { NumberField } from './NumberField'

const loadGuard = () => call(client.GET('/api/v1/activation-guard'))

/**
 * The safety net under Activate: whether the robot lets every arm go limp should a joint move further on its own than
 * this as the drives take the arms up, and how far and for how long that is watched.
 */
export function ActivationGuard() {
  const loaded = useLoaded(loadGuard)
  const action = useAction()
  const { reload } = loaded
  // Changed from another page or tab, the guard read here is read again.
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings') reload()
      },
      [reload]
    )
  )
  const view = loaded.value
  const on = view?.on ?? true
  const patch = (body: Record<string, unknown>) =>
    action.run('activation_guard', async () => {
      await call(client.PATCH('/api/v1/activation-guard', { body }))
      reload()
    })
  const disabled = view === undefined || action.pending !== null
  const changed = (field: 'max_deg' | 'window_s') => view !== undefined && view.guard[field] !== view.shipped[field]

  return (
    <Card className="gap-3">
      <div className="flex items-start justify-between gap-6">
        <div className="flex flex-col gap-1">
          <CardLabel>Activation guard</CardLabel>
          <span className="text-[17px] font-semibold">
            {view === undefined
              ? 'A joint that moves on its own at Activate lets the arms go limp'
              : on
                ? `On: no joint moves more than ${view.guard.max_deg}° on its own in the first ${view.guard.window_s} s`
                : 'Off: Activate does not watch for a joint moving on its own'}
          </span>
          <p className="max-w-150 text-sm leading-5 text-muted">
            As Activate takes the arms up, every joint should stay where it is while its gains ease in. A motor whose
            reading or zero is off can throw its joint instead. On, the moment a joint moves further than this the arms
            are let go limp, as they were before Activate, and the robot stops, naming the joint. A joint a controller
            is moving on purpose is free to.
          </p>
        </div>
        <Switch
          checked={on}
          disabled={disabled}
          onCheckedChange={(next) => void patch({ on: next })}
          aria-label="Activation guard"
        />
      </div>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm text-muted">
        <label className="flex items-center gap-2">
          Most a joint moves on its own
          <NumberField
            label="Most a joint moves on its own, degrees"
            className="w-20"
            value={view?.guard.max_deg}
            disabled={disabled || !on}
            changed={changed('max_deg')}
            onCommit={(max_deg) => void patch({ max_deg })}
          />
          °
        </label>
        <label className="flex items-center gap-2">
          Watched for
          <NumberField
            label="Seconds watched after Activate"
            className="w-20"
            value={view?.guard.window_s}
            disabled={disabled || !on}
            changed={changed('window_s')}
            onCommit={(window_s) => void patch({ window_s })}
          />
          s after Activate
        </label>
        <Button
          size="sm"
          className="ml-auto"
          disabled={disabled || !on || !(changed('max_deg') || changed('window_s'))}
          onClick={() => void patch({ max_deg: null, window_s: null })}
        >
          Reset
        </Button>
      </div>
      <p className="text-[13px] text-muted">
        {view === undefined
          ? 'Takes effect at the next Activate.'
          : `Ships at ${view.shipped.max_deg}° over ${view.shipped.window_s} s. Takes effect at the next Activate.`}
      </p>
      <ErrorNote error={loaded.error ?? action.error} />
    </Card>
  )
}
