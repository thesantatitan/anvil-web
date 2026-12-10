import { Move3d, RotateCw } from 'lucide-react'
import { lazy, Suspense, useEffect, useMemo, useState, type ReactNode } from 'react'

import { drawnRobot, type DrawnRobot } from '@/api/endEffectors'
import type { Health } from '@/api/motors'
import type { MountChange, PlacedMount } from '@/api/placement'
import type { WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Loading } from '@/components/Loading'
import type { FrustumCamera } from '@/pages/robot-info/cameraFrustums'
import type { Tone } from '@/pages/robot-info/clearance'
import type { PlaceMode } from '@/pages/robot-info/placementScene'
import type { ArmLabel } from '@/pages/robot-info/scene'
import { cn } from '@/lib/utils'

// three.js and the URDF loader are most of the page's weight; only this view needs them here.
const RobotScene = lazy(() => import('@/pages/robot-info/RobotScene'))

// The view draws the robot alone: none of the robot view's overlays, boxes or cameras.
const NO_OVERLAYS = { tint: 'off', clampFlash: false, targetGhost: false, gripperTrails: false } as const
const NO_BOXES = { boxes: [], tones: new Map<string, Tone>() }
const NO_HEALTH = new Map<number, Health>()
// The same arrays every render: the scene is built again for a new one, which would take a drag's handles from under it.
const NO_LABELS: ArmLabel[] = []
const NO_CAMERAS: FrustumCamera[] = []
const degrees = (rad: number) => Math.round(((rad * 180) / Math.PI) * 10) / 10
const radians = (deg: number) => (deg * Math.PI) / 180

/** What the handles in the view are on: the end effector itself, or the tool point the arm is steered by. */
type Part = 'mount' | 'tool'

/** Where the end effector sits on the flange: its position, meters, and its roll, pitch and yaw, degrees. */
export interface Seat {
  xyz_m: number[]
  rpy_deg: number[]
}

/**
 * An end effector on the arm it is being set up for, before anything is saved, placed the way a unit is placed on the
 * bench in Configure workcell: handles in a 3D view that slide it across the flange or turn it in 5° steps, moving as
 * they are dragged. Where the tool point is ours to place, it is dragged the same way. The robot is drawn once per `drawn`, a change of what is drawn rather than of where it sits.
 */
export default function EndEffectorPreview({
  robot,
  arm,
  drawn: drawnKey,
  mountJoint,
  toolJoint,
  seat,
  tool_m,
  onSeat,
  onTool,
  className,
}: {
  /** The robot being chosen, with the end effector on its arm at index `arm`. */
  robot: WorkcellWire['robot']
  arm: number
  drawn: string
  /** The joints of the end effector's own URDF that seat it on the flange and place its tool point, the second `null`
   * where the URDF brings a tool point of its own. */
  mountJoint: string
  toolJoint: string | null
  seat: Seat
  tool_m: number[]
  onSeat: (seat: Seat) => void
  onTool: (xyz_m: number[]) => void
  className?: string
}) {
  const [drawn, setDrawn] = useState<{ key: string; robot: DrawnRobot } | null>(null)
  const [refused, setRefused] = useState<{ key: string; error: unknown } | null>(null)
  const [part, setPart] = useState<Part>('mount')
  const [mode, setMode] = useState<PlaceMode>('translate')
  // The robot as it was stated when `drawn` last changed: where the end effector sits since is the handles' to show.
  const stated = JSON.stringify(robot)

  useEffect(() => {
    let current = true
    drawnRobot(JSON.parse(stated) as WorkcellWire['robot']).then(
      (next) => current && setDrawn({ key: drawnKey, robot: next }),
      (error: unknown) => current && setRefused({ key: drawnKey, error })
    )
    return () => {
      current = false
    }
    // Drawn again only when what is drawn changes; `stated` then is the robot to draw.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drawnKey])

  const toolLink = drawn?.robot.tcp_links[arm]
  // Every name of the end effector's URDF is under its arm's prefix on the robot.
  const prefix = toolLink?.replace(/hand_tcp$/, '') ?? ''
  const placedAt = JSON.stringify([seat.xyz_m, seat.rpy_deg, tool_m])
  const mounts = useMemo<PlacedMount[]>(() => {
    const [xyz_m, rpy_deg, tool] = JSON.parse(placedAt) as [number[], number[], number[]]
    const [roll, pitch, yaw] = rpy_deg.map(radians)
    const placed: PlacedMount[] = [
      {
        prefix: 'mount',
        joint: prefix + mountJoint,
        xyz_m: [xyz_m[0] ?? 0, xyz_m[1] ?? 0, xyz_m[2] ?? 0],
        roll_rad: roll ?? 0,
        pitch_rad: pitch ?? 0,
        yaw_rad: yaw ?? 0,
      },
    ]
    if (toolJoint !== null) {
      placed.push({
        prefix: 'tool',
        joint: prefix + toolJoint,
        xyz_m: [tool[0] ?? 0, tool[1] ?? 0, tool[2] ?? 0],
        roll_rad: 0,
        pitch_rad: 0,
        yaw_rad: 0,
      })
    }
    return placed
  }, [prefix, mountJoint, toolJoint, placedAt])
  const focus = useMemo(
    () => (toolLink === undefined ? undefined : { link: `${prefix}hand`, frames: [toolLink] }),
    [prefix, toolLink]
  )

  function placed(moved: MountChange) {
    if (moved.prefix === 'tool') onTool(moved.xyz_m)
    else onSeat({ xyz_m: moved.xyz_m, rpy_deg: [moved.roll_rad, moved.pitch_rad, moved.yaw_rad].map(degrees) })
  }

  const error = refused?.key === drawnKey ? refused.error : null
  const dragged = toolJoint === null ? 'mount' : part
  const turning = mode === 'rotate' && dragged === 'mount'
  return (
    <div className={cn('relative overflow-hidden rounded-md bg-[#f7f7f5]', className)}>
      {error !== null && <ErrorNote error={error} className="m-6" />}
      {drawn !== null && error === null && (
        <Suspense fallback={<Loading label="Loading the 3D view…" className="absolute inset-0" />}>
          <RobotScene
            urdf={drawn.robot.urdf}
            joints={drawn.robot.joints}
            labels={NO_LABELS}
            state={undefined}
            overlays={NO_OVERLAYS}
            tcpLinks={undefined}
            cameras={NO_CAMERAS}
            health={NO_HEALTH}
            selected={null}
            onSelect={() => undefined}
            keepOut={NO_BOXES}
            placing={{
              mounts,
              selected: dragged,
              mode: turning ? 'rotate' : 'translate',
              onPlace: placed,
              onPick: (picked) => picked === 'mount' && setPart('mount'),
            }}
            reach={false}
            focus={focus}
          />
        </Suspense>
      )}
      {/* Over the view, where the handles are, so placing it takes no room of its own. */}
      <div className="absolute top-2.5 left-2.5 z-10 flex flex-wrap items-center gap-1.5">
        {toolJoint !== null && (
          <Segments
            label="What to move"
            options={[
              { id: 'mount', label: 'End effector' },
              { id: 'tool', label: 'Tool point' },
            ]}
            chosen={dragged}
            onChoose={setPart}
          />
        )}
        {dragged === 'mount' && (
          <Segments
            label="How to move it"
            options={[
              { id: 'translate', label: 'Move', icon: <Move3d className="size-4" /> },
              { id: 'rotate', label: 'Turn', icon: <RotateCw className="size-4" /> },
            ]}
            chosen={turning ? 'rotate' : 'translate'}
            onChoose={setMode}
          />
        )}
      </div>
      <p className="pointer-events-none absolute right-3 bottom-2.5 z-10 rounded-sm bg-card/80 px-2 py-0.5 text-[13px] text-muted">
        {dragged === 'tool'
          ? 'Drag an arrow to where it grips'
          : turning
            ? 'Drag a ring to turn it, in 5° steps'
            : 'Drag an arrow until it sits on the wrist'}
      </p>
    </div>
  )
}

/** A choice of two or three, drawn as one control over the view. */
function Segments<Id extends string>({
  label,
  options,
  chosen,
  onChoose,
}: {
  label: string
  options: { id: Id; label: string; icon?: ReactNode }[]
  chosen: Id
  onChoose: (id: Id) => void
}) {
  return (
    <span role="group" aria-label={label} className="inline-flex gap-0.5 rounded-[9px] bg-card/90 p-0.5 shadow-sm">
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          aria-pressed={option.id === chosen}
          onClick={() => onChoose(option.id)}
          className={cn(
            'flex h-9 cursor-pointer items-center gap-1.5 rounded-[7px] px-3 text-sm',
            option.id === chosen ? 'bg-ink font-semibold text-white' : 'font-medium text-muted hover:text-ink'
          )}
        >
          {option.icon}
          {option.label}
        </button>
      ))}
    </span>
  )
}
