import { Check, RotateCcw, TriangleAlert, Undo2 } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'

import type { RobotStatus } from '@/api/client'
import {
  defaultSpeeds,
  groupsOf,
  loadLimits,
  sameSpeeds,
  saveSpeeds,
  speedStanding,
  speedsOf,
  type ArmLimits,
  type ArmSpeeds,
  type SpeedStanding,
} from '@/api/limits'
import { isLive } from '@/api/motors'
import { useEvents, type StreamEvent } from '@/api/stream'
import { variantLabel, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Card, CardLabel } from '@/components/ui/Card'
import { InfoTip } from '@/components/ui/InfoTip'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'
import { jointLabel } from '@/pages/control/glance'

import { armLabel, useLoaded } from '../robot-info/data'
import { NumberField } from './NumberField'

/** An angle as the table writes it, with a real minus sign. */
const degrees = (deg: number) => `${deg < 0 ? '−' : ''}${Math.abs(deg)}°`

// How a speed field looks by how its limit stands: a raised one a calm yellow, one the backend would refuse red.
const FIELD_TONE: Record<SpeedStanding, string> = {
  default: '',
  lowered: '',
  raised: 'border-hold bg-hold-bg',
  'past-top': 'border-bad bg-bad-bg text-bad-ink',
  invalid: 'border-bad bg-bad-bg text-bad-ink',
}

/** Which arms a table is for, said the short way when it is every arm, or every one in a role. */
function armsText(wire: WorkcellWire | null | undefined, all: ArmLimits[], group: ArmLimits[]): string {
  const role = group[0]!.role
  const led = all.some((arm) => arm.role === 'leader')
  const whole = group.length === all.filter((arm) => arm.role === role).length
  if (!whole || group.length === 1) return group.map((arm) => armLabel(wire, arm.arm)).join(', ')
  const kind = led ? `${role}s` : 'arms'
  return group.length === 2 ? `both ${kind}` : `all ${group.length} ${kind}`
}

/**
 * The limits every controller holds the arms to, whatever drives them: each joint's travel, which the arm's design
 * fixes and the page only shows, and how fast each joint and the tool frame may move, which are set here. Arms of one
 * kind share a table. Edits are staged, checked against what the arm ships with and the most each motor turns at, and
 * kept with Save while the robot is down, for every Activate from then: a robot that is up holds the limits it came up
 * with.
 */
export function MotionLimits({
  robot,
  saved,
}: {
  robot: RobotStatus | undefined
  saved: WorkcellWire | null | undefined
}) {
  const loaded = useLoaded(saved === null ? null : loadLimits)
  const action = useAction()
  const [draft, setDraft] = useState<ArmSpeeds[] | null>(null)
  const [savedNote, setSavedNote] = useState<string | null>(null)
  const { reload } = loaded
  // Saved from another page or tab, the limits are read again, unless this page has changes of its own over them.
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings' && draft === null) reload()
      },
      [reload, draft]
    )
  )
  const limits = loaded.value
  const kept = useMemo(() => (limits ? speedsOf(limits) : null), [limits])
  const groups = useMemo(() => (limits ? groupsOf(limits) : []), [limits])
  if (limits === undefined || kept === null) {
    return (
      <Card className="gap-1">
        <CardLabel>Motion limits</CardLabel>
        {loaded.error === null ? <p className="text-muted">Reading the limits…</p> : <ErrorNote error={loaded.error} />}
      </Card>
    )
  }

  const shown = draft ?? kept
  const shipped = defaultSpeeds(limits)
  const up = isLive(robot)
  const busy = action.pending !== null
  const stage = (next: ArmSpeeds[]) => {
    setSavedNote(null)
    setDraft(sameSpeeds(next, kept) ? null : next)
  }
  /** `shown` with one limit of every arm in `arms` set by `change`. */
  const withLimit = (arms: number[], change: (speeds: ArmSpeeds) => void) => {
    const next = structuredClone(shown)
    for (const index of arms) change(next[index]!)
    stage(next)
  }

  // Every limit as it stands, to say once what is worth a look and what cannot be saved.
  const standings = limits.arms.flatMap((arm, armIndex) => [
    ...arm.joints.map((joint, jointIndex) =>
      speedStanding(shown[armIndex]!.max_dps[jointIndex]!, joint.default_max_dps, joint.top_dps)
    ),
    ...(arm.role === 'leader' ? [] : [speedStanding(shown[armIndex]!.tcp_max_mps, arm.default_tcp_max_mps, null)]),
  ])
  const refused = standings.some((standing) => standing === 'past-top' || standing === 'invalid')
  const changes = draft === null ? 0 : countChanges(kept, draft)
  const save = () =>
    action.run('limits', async () => {
      if (draft === null) return
      await saveSpeeds(draft)
      setDraft(null)
      setSavedNote('Saved. The next Activate starts with these limits.')
      reload()
    })

  return (
    <Card className="gap-5">
      <div className="flex flex-col gap-1">
        <CardLabel>Motion limits</CardLabel>
        <span className="text-[17px] font-semibold">Every joint stays inside its travel and under its speed limit</span>
        <p className="max-w-150 text-sm leading-5 text-muted">
          These hold whatever is driving the arms: teleop, a policy or your own code. How far a joint turns is fixed by
          the arm. How fast it moves is yours to set.
        </p>
      </div>
      {groups.map((arms) => (
        <LimitsTable
          key={arms.join(',')}
          title={`${variantLabel(limits.arms[arms[0]!]!.variant)} · ${armsText(
            saved,
            limits.arms,
            arms.map((index) => limits.arms[index]!)
          )}`}
          arm={limits.arms[arms[0]!]!}
          speeds={shown[arms[0]!]!}
          disabled={busy}
          onJoint={(joint, value) => withLimit(arms, (speeds) => (speeds.max_dps[joint] = value))}
          onTool={(value) => withLimit(arms, (speeds) => (speeds.tcp_max_mps = value))}
        />
      ))}
      <Notes limits={limits.arms} shown={shown} />
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <span className={cn('text-sm', changes > 0 ? 'font-medium text-ink' : 'text-muted')} role="status">
          {changes > 0
            ? `${changes} unsaved ${changes === 1 ? 'change' : 'changes'}. ${
                up ? 'Deactivate to save them.' : 'Nothing reaches the robot until Save.'
              }`
            : (savedNote ??
              (up
                ? 'The running robot holds these limits. Deactivate to change them.'
                : 'The robot comes up with these limits at Activate.'))}
        </span>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || sameSpeeds(shown, shipped)}
            onClick={() => stage(shipped)}
            title="Put every limit back to what the arm ships with"
          >
            <RotateCcw className="size-4" /> Defaults
          </Button>
          <Button size="sm" disabled={busy || changes === 0} onClick={() => setDraft(null)}>
            <Undo2 className="size-4" /> Discard
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={busy || up || changes === 0 || refused}
            onClick={() => void save()}
          >
            <Check className="size-4" /> Save limits
          </Button>
        </div>
      </div>
      <ErrorNote error={action.error} />
    </Card>
  )
}

/** How many limits `draft` changed from `kept`. */
function countChanges(kept: ArmSpeeds[], draft: ArmSpeeds[]): number {
  return kept.reduce(
    (count, arm, index) =>
      count +
      arm.max_dps.filter((speed, joint) => speed !== draft[index]?.max_dps[joint]).length +
      (arm.tcp_max_mps === draft[index]?.tcp_max_mps ? 0 : 1),
    0
  )
}

/**
 * One kind of arm's limits: a row per joint, its travel drawn on one scale, and the tool frame's speed beneath, but for
 * a leader, whose handle is moved by hand.
 */
function LimitsTable({
  title,
  arm,
  speeds,
  disabled,
  onJoint,
  onTool,
}: {
  title: string
  arm: ArmLimits
  speeds: ArmSpeeds
  disabled: boolean
  onJoint: (joint: number, value: number) => void
  onTool: (value: number) => void
}) {
  // One scale for every joint's travel, through zero, so the bars compare.
  const low = Math.min(0, ...arm.joints.map((joint) => joint.min_deg))
  const high = Math.max(0, ...arm.joints.map((joint) => joint.max_deg))
  const along = (deg: number) => `${((deg - low) / (high - low)) * 100}%`
  const toolStanding = speedStanding(speeds.tcp_max_mps, arm.default_tcp_max_mps, null)
  return (
    <div className="flex flex-col gap-2">
      <span className="text-[15px] font-semibold">{title}</span>
      <table className="w-full border-separate border-spacing-y-1 text-sm">
        <thead>
          <tr className="text-[13px] text-muted">
            <th className="w-14 text-left font-semibold">Joint</th>
            <th className="text-left font-semibold">
              <span className="inline-flex items-center gap-1">
                Travel
                <InfoTip>
                  How far the joint turns, from the arm&rsquo;s own design. Every controller holds it there, and it is
                  not changed here.
                </InfoTip>
              </span>
            </th>
            <th className="w-40 text-right font-semibold whitespace-nowrap">
              Max speed <span className="font-normal">°/s</span>
            </th>
            <th className="w-36 pl-4 text-left font-semibold">Default</th>
          </tr>
        </thead>
        <tbody>
          {arm.joints.map((joint, index) => {
            const speed = speeds.max_dps[index]!
            const standing = speedStanding(speed, joint.default_max_dps, joint.top_dps)
            return (
              <tr key={joint.name}>
                <td className="font-mono text-[13px]" title={joint.name}>
                  {jointLabel(joint.name)}
                </td>
                <td>
                  <div className="flex items-center gap-3 pr-6">
                    <span className="w-32 shrink-0 font-mono text-[13px] whitespace-nowrap tabular-nums">
                      {degrees(joint.min_deg)} to {degrees(joint.max_deg)}
                    </span>
                    <span aria-hidden className="relative h-1.5 min-w-0 flex-1 rounded-full bg-surface-2">
                      <span
                        className="absolute inset-y-0 rounded-full bg-ink/30"
                        style={{ left: along(joint.min_deg), right: `calc(100% - ${along(joint.max_deg)})` }}
                      />
                      <span className="absolute -inset-y-1 w-px bg-ink/45" style={{ left: along(0) }} />
                    </span>
                  </div>
                </td>
                <td className="relative">
                  <NumberField
                    label={`${joint.name} max speed`}
                    value={speed}
                    disabled={disabled}
                    onCommit={(value) => onJoint(index, value)}
                    className={cn(joint.top_dps !== null && 'pl-14', FIELD_TONE[standing])}
                  />
                  {joint.top_dps !== null && (
                    <span
                      className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-[11px] text-subtle"
                      title="The fastest this joint's motor turns, the most this may be"
                    >
                      ≤ {joint.top_dps}
                    </span>
                  )}
                </td>
                <td className="pl-4">
                  <Default
                    value={joint.default_max_dps}
                    differs={standing !== 'default'}
                    disabled={disabled}
                    onReset={() => joint.default_max_dps !== null && onJoint(index, joint.default_max_dps)}
                  />
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {arm.role !== 'leader' && (
        <div className="flex items-center justify-between gap-4 border-t border-line pt-3">
          <span className="flex min-w-0 flex-col gap-0.5">
            <span className="text-[13px] font-semibold text-ink">
              Tool max speed <span className="font-normal text-muted">m/s</span>
            </span>
            <span className="text-[13px] leading-[18px] text-muted">
              The fastest the end-effector&rsquo;s tool frame moves, however the joints get it there.
            </span>
          </span>
          <div className="flex shrink-0 items-center">
            <NumberField
              label="Tool max speed"
              className={cn('w-40', FIELD_TONE[toolStanding])}
              value={speeds.tcp_max_mps}
              disabled={disabled}
              onCommit={onTool}
            />
            <span className="w-36 pl-4">
              <Default
                value={arm.default_tcp_max_mps}
                differs={toolStanding !== 'default'}
                disabled={disabled}
                onReset={() => arm.default_tcp_max_mps !== null && onTool(arm.default_tcp_max_mps)}
              />
            </span>
          </div>
        </div>
      )}
    </div>
  )
}

/** What a limit ships as, and the way back to it once it is something else; a dash for an arm that ships none. */
function Default({
  value,
  differs,
  disabled,
  onReset,
}: {
  value: number | null
  differs: boolean
  disabled: boolean
  onReset: () => void
}) {
  if (value === null) return <span className="text-subtle">—</span>
  return (
    <span className="flex h-11 items-center gap-1">
      <span className={cn('font-mono text-[13px] tabular-nums', differs ? 'text-ink' : 'text-subtle')}>{value}</span>
      {differs && (
        <button
          type="button"
          disabled={disabled}
          onClick={onReset}
          className="h-11 cursor-pointer rounded-sm px-2 text-[13px] font-medium text-ink underline underline-offset-2 hover:bg-surface disabled:cursor-not-allowed disabled:opacity-40"
        >
          Reset
        </button>
      )}
    </span>
  )
}

/**
 * What the limits as shown are worth a word about, each said once: a calm note for any set above what the arm ships
 * with, and a plain one for any that cannot be saved.
 */
function Notes({ limits, shown }: { limits: ArmLimits[]; shown: ArmSpeeds[] }) {
  const raised: string[] = []
  const pastTop: string[] = []
  let invalid = false
  // Arms sharing a table say a limit once.
  const said = new Set<string>()
  const once = (list: string[], text: string) => {
    if (!said.has(text)) list.push(text)
    said.add(text)
  }
  limits.forEach((arm, armIndex) => {
    arm.joints.forEach((joint, index) => {
      const standing = speedStanding(shown[armIndex]!.max_dps[index]!, joint.default_max_dps, joint.top_dps)
      const name = jointLabel(joint.name)
      if (standing === 'raised') once(raised, `${name} (default ${joint.default_max_dps} °/s)`)
      if (standing === 'past-top') once(pastTop, `${name} tops out at ${joint.top_dps} °/s`)
      if (standing === 'invalid') invalid = true
    })
    if (arm.role === 'leader') return
    const tool = speedStanding(shown[armIndex]!.tcp_max_mps, arm.default_tcp_max_mps, null)
    if (tool === 'raised') once(raised, `the tool (default ${arm.default_tcp_max_mps} m/s)`)
    if (tool === 'invalid') invalid = true
  })
  if (raised.length === 0 && pastTop.length === 0 && !invalid) return null
  return (
    <div className="flex flex-col gap-2">
      {(pastTop.length > 0 || invalid) && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-lg border border-bad-line bg-bad-bg px-4 py-3 text-sm text-bad-ink"
        >
          <TriangleAlert className="mt-0.5 size-4.5 shrink-0" />
          <span>
            {pastTop.length > 0 && `A motor cannot turn faster than its top speed: ${pastTop.join(', ')}. `}
            {invalid && 'A speed limit has to be more than 0. '}
            Fix this to save.
          </span>
        </div>
      )}
      {raised.length > 0 && (
        <div
          role="status"
          className="flex items-start gap-3 rounded-lg border border-hold/50 bg-warn-bg px-4 py-3 text-sm text-hold-ink"
        >
          <TriangleAlert className="mt-0.5 size-4.5 shrink-0" />
          <span>
            Faster than the default: {raised.join(', ')}. That is fine if you mean it. The arms carry more speed into
            whatever they meet, so keep the space around them clear.
          </span>
        </div>
      )}
    </div>
  )
}
