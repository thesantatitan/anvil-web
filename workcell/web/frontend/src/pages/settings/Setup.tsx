import type { RobotStatus } from '@/api/client'
import type { Mode, WorkcellWire } from '@/api/workcell'
import { useHealth } from '@/health/context'
import { Card, CardLabel } from '@/components/ui/Card'
import { CanReading } from '@/pages/mode/CanReading'
import { ControlLabel } from '@/pages/mode/ControlLabel'
import { RobotEditor, SaveButton } from '@/pages/mode/RobotEditor'

import { EndEffectorJoints } from './EndEffectorJoints'

/** Setup: the robot and how it is controlled, changing either and its ports, and the joints the customer's code moves. */
export function Setup({
  robot,
  saved,
  onSaved,
}: {
  robot: RobotStatus | undefined
  saved: WorkcellWire | null | undefined
  onSaved: () => void
}) {
  const { mode } = useHealth().glance

  if (saved === null) return <ChangeRobot robot={robot} saved={null} mode={null} onSaved={onSaved} />
  if (saved === undefined || mode === null) return <p className="px-1 text-muted">Reading the saved workcell…</p>

  return (
    <div className="flex max-w-5xl flex-col gap-4">
      <Card className="flex-row flex-wrap items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <CardLabel>Robot</CardLabel>
          <span className="text-2xl font-semibold tracking-[-0.01em]">{mode.robotLabel}</span>
          <span className="text-sm text-muted">
            <ControlLabel mode={mode} /> · {mode.robotDescription}
          </span>
        </div>
      </Card>
      <ChangeRobot robot={robot} saved={saved} mode={mode} onSaved={onSaved} />
      <EndEffectorJoints saved={saved} />
    </div>
  )
}

/** The robot editor as a card: a robot, how it is driven and the port each arm is on, saved as the workcell. */
function ChangeRobot({
  robot,
  saved,
  mode,
  onSaved,
}: {
  robot: RobotStatus | undefined
  saved: WorkcellWire | null
  mode: Mode | null
  onSaved: () => void
}) {
  return (
    <Card className="gap-3">
      <CardLabel>
        {saved === null ? 'Choose robot & control' : 'Change robot & control, or the CAN interfaces'}
      </CardLabel>
      <RobotEditor robot={robot} saved={saved} mode={mode} guideLink onSaved={onSaved} onConverted={onSaved}>
        {({ lead, body, save }) => (
          <>
            {lead && <p className="text-sm text-muted">{lead}</p>}
            {body}
            <div className="flex items-center justify-end gap-3">
              {save.reading && <CanReading />}
              <SaveButton save={save} />
            </div>
          </>
        )}
      </RobotEditor>
    </Card>
  )
}
