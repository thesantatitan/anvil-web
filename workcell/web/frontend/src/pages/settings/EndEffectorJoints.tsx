import { useEffect, useState } from 'react'

import { urdfJoints, type UrdfJoint } from '@/api/motors'
import { useTopic, type StateData } from '@/api/stream'
import type { WorkcellWire } from '@/api/workcell'
import { Card, CardLabel } from '@/components/ui/Card'

// How often the card reads where the joints stand: enough to see a command or a report arrive.
const EXTERNAL_RATE_HZ = 5

/** How long ago something came, as the card says it. */
function ago(age_s: number): string {
  return age_s < 1 ? `${Math.round(age_s * 1000)} ms ago` : `${age_s.toFixed(1)} s ago`
}

/**
 * Each joint of an end effector the customer's code sends commands to, while the robot is up: where it stands, measured
 * by the hw interface or else reported by their code and how long ago, and what it was last commanded to, by whom and
 * how long ago. How to see a script's commands and reports arrive. Nothing where no follower carries such a joint.
 */
export function EndEffectorJoints({ saved }: { saved: WorkcellWire }) {
  const [joints, setJoints] = useState<UrdfJoint[]>([])
  const state = useTopic('state', EXTERNAL_RATE_HZ)?.data
  useEffect(() => {
    urdfJoints().then(
      // A mimic carries the index of the joint it follows; the first of each is the joint driven.
      (all) =>
        setJoints(
          all.filter(
            (joint, at) => joint.external !== null && all.findIndex((one) => one.external === joint.external) === at
          )
        ),
      () => setJoints([])
    )
  }, [saved])
  if (joints.length === 0) return null
  return (
    <Card className="gap-3">
      <div className="flex flex-col gap-1">
        <CardLabel>End effector joints</CardLabel>
        <p className="max-w-150 text-sm leading-5 text-muted">
          The joints your code sends commands to: where each stands and what it was last told.
        </p>
      </div>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-0.5 text-sm">
        {joints.map((joint) => (
          <div key={joint.name} className="contents">
            <dt className="font-mono text-[13px]">{joint.name}</dt>
            <dd className="text-muted">{state ? externalText(state, joint.external ?? -1) : 'the robot is down'}</dd>
          </div>
        ))}
      </dl>
    </Card>
  )
}

/** Where the external joint at `index` stands and what it was last commanded to, as the card says it. */
function externalText(state: StateData, index: number): string {
  const q = state.external_q[index] ?? null
  const reportedAge_s = state.external_reported_age_s[index] ?? null
  const stands =
    q === null
      ? 'never reported'
      : state.external_measured[index]
        ? `at ${q.toFixed(4)}, measured`
        : `at ${q.toFixed(4)}, reported ${reportedAge_s === null ? 'by your code' : ago(reportedAge_s)}`
  const commanded = state.external_q_commanded[index] ?? null
  const by = state.external_commanded_by[index] ?? null
  const commandedAge_s = state.external_commanded_age_s[index] ?? null
  if (commanded === null || commandedAge_s === null) return `${stands}; never commanded`
  return `${stands}; commanded to ${commanded.toFixed(4)} by ${by ?? 'code'} ${ago(commandedAge_s)}`
}
