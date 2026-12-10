import { useCallback } from 'react'
import { Link } from 'react-router'

import { useExperimental } from '@/api/experimental'
import { call, client, type RobotStatus } from '@/api/client'
import { isLive } from '@/api/motors'
import { useEvents, type StreamEvent } from '@/api/stream'
import type { WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Card, CardLabel } from '@/components/ui/Card'
import { useAction } from '@/lib/useAction'
import { ExperimentalBadge } from '@/components/ui/ExperimentalBadge'

import { useLoaded } from '../robot-info/data'
import { ActivationGuard } from './ActivationGuard'
import { MotionLimits } from './MotionLimits'
import { MotorProtection } from './MotorProtection'
import { NoWorkcell } from './NoWorkcell'
import { NumberField } from './NumberField'
import { StrictStart } from './StrictStart'

const loadPreferences = () => call(client.GET('/api/v1/preferences'))

/**
 * What keeps the robot safe, in one place: the limits every controller holds the arms to, what happens as a motor
 * nears what its drive lets go at, how long gains take to reach a retune, how far a joint may move on its own as
 * Activate takes the arms up, whether Activate waits for all of the robot, and where collisions are set.
 */
export function Safety({ robot, saved }: { robot: RobotStatus | undefined; saved: WorkcellWire | null | undefined }) {
  const preferences = useLoaded(loadPreferences)
  const experimental = useExperimental()
  const action = useAction()
  const { reload } = preferences
  // Changed from another page or tab, the preference read here is read again.
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings') reload()
      },
      [reload]
    )
  )
  const setSlew = (gain_slew_s: number) =>
    action.run('gain_slew', async () => {
      await call(client.PATCH('/api/v1/preferences', { body: { gain_slew_s } }))
      reload()
    })

  const up = isLive(robot)

  return (
    <div className="flex flex-col gap-4">
      <p className="px-1 text-sm text-muted">
        {up
          ? 'Every change here but the motion limits and what Activate checks applies to the running robot at once.'
          : 'Every change here takes effect at the next Activate.'}
      </p>
      {saved === null ? <NoWorkcell /> : <MotionLimits robot={robot} saved={saved} />}
      <MotorProtection />
      <Card className="gap-3">
        <div className="flex items-start justify-between gap-6">
          <div className="flex flex-col gap-1">
            <CardLabel>Gain ramp</CardLabel>
            <span className="text-[17px] font-semibold">
              {preferences.value === undefined
                ? 'Stiffness changes ease in'
                : `Stiffness changes ease in over ${preferences.value.gain_slew_s} s`}
            </span>
            <p className="max-w-150 text-sm leading-5 text-muted">
              New gains blend in over this long instead of all at once, so the arms never jerk. 0.1 to 10 s. A change
              applies to a running robot at once.
            </p>
          </div>
          <label className="flex shrink-0 items-center gap-2 text-sm text-muted">
            <NumberField
              label="Gain ramp seconds"
              className="w-24"
              value={preferences.value?.gain_slew_s}
              disabled={action.pending !== null}
              onCommit={(value) => void setSlew(value)}
            />
            s
          </label>
        </div>
        <ErrorNote error={preferences.error ?? action.error} />
      </Card>
      <ActivationGuard />
      <StrictStart />
      {experimental.collision_avoidance && (
        <Card className="gap-1">
          <CardLabel className="flex items-center gap-1.5">
            Collisions <ExperimentalBadge />
          </CardLabel>
          <p className="max-w-150 text-sm leading-5 text-muted">
            What happens as the arms close on themselves, or on a keep-out box, is set for each under{' '}
            <Link to="/settings?tab=collisions" className="font-medium text-ink underline">
              Collisions
            </Link>
            .
          </p>
        </Card>
      )}
    </div>
  )
}
