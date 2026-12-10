import { Download, Move3d, RotateCw, TriangleAlert } from 'lucide-react'
import { lazy, Suspense, useState } from 'react'

import { isLive } from '@/api/motors'
import {
  EXPORT_URL,
  usePlacement,
  type MountChange,
  type PlacedMount,
  type Placement as PlacementData,
} from '@/api/placement'
import type { WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Loading } from '@/components/Loading'
import { Button } from '@/components/ui/Button'
import { Card, CardLabel } from '@/components/ui/Card'
import { useHealth } from '@/health/context'
import { cn } from '@/lib/utils'

import type { Tone } from '../robot-info/clearance'
import { armLabel, useArmLabels } from '../robot-info/data'
import type { PlaceMode } from '../robot-info/placementScene'
import { Homing } from './Homing'
import { NumberField } from './NumberField'
import { NoWorkcell } from './NoWorkcell'

// three.js and the URDF loader are most of the page's weight; only the editor needs them here.
const RobotScene = lazy(() => import('../robot-info/RobotScene'))

// The editor draws the robot alone: none of the robot view's overlays, boxes or cameras.
const NO_OVERLAYS = { tint: 'off', clampFlash: false, targetGhost: false, gripperTrails: false } as const
const NO_BOXES = { boxes: [], tones: new Map<string, Tone>() }
const SELECT =
  'h-9 rounded-sm border border-line-strong bg-card px-2 text-sm disabled:cursor-not-allowed disabled:bg-surface disabled:text-muted'
// The ways a unit is commonly bolted down, as its roll and pitch in degrees: on a wall is the wall behind it, and the
// heading turns it to any other.
const STANDS = [
  { name: 'Upright', roll_deg: 0, pitch_deg: 0 },
  { name: 'Upside down', roll_deg: 180, pitch_deg: 0 },
  { name: 'On a wall', roll_deg: 0, pitch_deg: 90 },
]
const CUSTOM = 'Tilted'
const degrees = (rad: number) => Math.round(((rad * 180) / Math.PI) * 10) / 10
const radians = (deg: number) => (deg * Math.PI) / 180

/**
 * Configure workcell: where each unit of the robot stands on the bench and which way it faces, dragged in a 3D view of
 * the robot or typed in, and the homing run. Each change is saved as it is made, and the robot comes
 * up as saved; it is changed only with the robot stopped, since the controllers and the collision stop stand the arms
 * where the robot came up with them. Export hands the robot as it stands over as a URDF with its meshes.
 */
export function ConfigureWorkcell() {
  const { placement, error, move } = usePlacement()
  const { glance } = useHealth()
  const [picked, setPicked] = useState<string | null | undefined>(undefined)
  const [mode, setMode] = useState<PlaceMode>('translate')
  const up = glance.robot !== undefined && glance.robot.phase !== 'down' && glance.robot.phase !== 'failed'

  if (glance.saved === null) {
    return <NoWorkcell />
  }
  if (placement === undefined) {
    return error === null ? <p className="px-1 text-muted">Reading the placement…</p> : <ErrorNote error={error} />
  }
  // A workcell of one unit has nothing to choose between: its handles are up until the operator taps it away.
  const selected =
    picked === undefined && placement.mounts.length === 1 ? placement.mounts[0]!.prefix : (picked ?? null)

  return (
    <div className="flex flex-col gap-4">
      <Card className="gap-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-col gap-1">
            <CardLabel>Mounting</CardLabel>
            <p className="max-w-150 text-sm leading-5 text-muted">
              Drag each unit to where it is bolted on your bench. Control and collision checks depend on it matching.
            </p>
          </div>
          <Button asChild variant="quiet" size="sm">
            <a href={EXPORT_URL} download>
              <Download className="size-4" /> Export URDF
            </a>
          </Button>
        </div>
        {up && <p className="text-sm font-medium text-warn">Deactivate the robot to move its units.</p>}
        {placement.mounts.length === 0 ? (
          <p className="text-sm text-muted">
            This workcell was saved before units could be placed. Choose the robot again in Robot & control to place
            them.
          </p>
        ) : (
          <MountEditor
            placement={placement}
            selected={selected}
            mode={mode}
            disabled={up}
            onSelect={setPicked}
            onMode={setMode}
            onMove={move}
          />
        )}
        <ErrorNote error={error} />
      </Card>
      <Homing />
    </div>
  )
}

/**
 * A warning over the view while two units overlap with every joint at zero, the pose the view draws: one placed through
 * another. Drawn over the view so the view never moves under a drag.
 */
function Overlap({ placement }: { placement: PlacementData }) {
  const nearest = placement.nearest_pair
  if (nearest === null || nearest.distance_m > 0) return null
  return (
    <p className="absolute inset-x-3 top-3 z-10 flex items-center gap-2 rounded-sm bg-card/90 px-3 py-2 text-sm font-medium text-bad-ink">
      <TriangleAlert className="size-4 shrink-0" />
      <span>
        <span className="font-mono">{nearest.link_a}</span> and <span className="font-mono">{nearest.link_b}</span>{' '}
        overlap. Move the units apart.
      </span>
    </p>
  )
}

/** The robot in 3D with handles on the selected unit, and each unit's position and heading typed in. */
function MountEditor({
  placement,
  selected,
  mode,
  disabled,
  onSelect,
  onMode,
  onMove,
}: {
  placement: PlacementData
  selected: string | null
  mode: PlaceMode
  disabled: boolean
  onSelect: (prefix: string | null) => void
  onMode: (mode: PlaceMode) => void
  onMove: (mount: MountChange) => void
}) {
  const { glance, joints, urdf } = useHealth()
  const labels = useArmLabels(glance.saved, glance.motors)
  const live = isLive(glance.robot) ? glance.state : undefined
  return (
    <div className="flex flex-col gap-2">
      <div className="relative h-[32rem] overflow-hidden rounded-md bg-[#f7f7f5]">
        {urdf.error !== null && <ErrorNote error={urdf.error} className="m-10" />}
        <Overlap placement={placement} />
        {urdf.value !== undefined && joints !== undefined && (
          <Suspense fallback={<Loading label="Loading the 3D view…" className="absolute inset-0" />}>
            <RobotScene
              urdf={urdf.value}
              joints={joints}
              labels={labels}
              state={live}
              overlays={NO_OVERLAYS}
              tcpLinks={undefined}
              cameras={[]}
              health={glance.health}
              selected={null}
              onSelect={() => undefined}
              keepOut={NO_BOXES}
              placing={{
                mounts: placement.mounts,
                selected: disabled ? null : selected,
                mode,
                onPlace: onMove,
                onPick: (prefix) => {
                  if (!disabled) onSelect(prefix)
                },
              }}
              reach={false}
            />
          </Suspense>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant={mode === 'translate' ? 'dark' : 'quiet'}
          size="sm"
          aria-pressed={mode === 'translate'}
          onClick={() => onMode('translate')}
        >
          <Move3d className="size-4" /> Move
        </Button>
        <Button
          variant={mode === 'rotate' ? 'dark' : 'quiet'}
          size="sm"
          aria-pressed={mode === 'rotate'}
          onClick={() => onMode('rotate')}
        >
          <RotateCw className="size-4" /> Turn
        </Button>
        <span className="text-[13px] text-muted">
          {selected === null || disabled
            ? 'Click a unit in the view to place it.'
            : mode === 'translate'
              ? `Drag an arrow to slide the ${mountLabel(selected, glance.saved).toLowerCase()}, or the square to move it across the floor.`
              : `Drag a ring to turn the ${mountLabel(selected, glance.saved).toLowerCase()}, in 5° steps.`}
        </span>
      </div>
      <details className="group" open>
        <summary className="w-fit cursor-pointer text-[13px] text-muted hover:text-ink">Type exact values</summary>
        <div className="overflow-x-auto pt-2">
          <table className="w-full min-w-[760px] text-left text-sm">
            <thead className="text-[13px] text-muted">
              <tr>
                <th className="py-2 pr-3 font-semibold">Unit</th>
                <th className="py-2 pr-3 font-semibold">Forward, mm</th>
                <th className="py-2 pr-3 font-semibold">Left, mm</th>
                <th className="py-2 pr-3 font-semibold">Up, mm</th>
                <th className="py-2 pr-3 font-semibold">Heading, °</th>
                <th className="py-2 pr-3 font-semibold">Stands</th>
                <th className="py-2 pr-3 font-semibold">Roll, °</th>
                <th className="py-2 font-semibold">Pitch, °</th>
              </tr>
            </thead>
            <tbody>
              {placement.mounts.map((mount) => (
                <MountRow
                  key={mount.prefix}
                  mount={mount}
                  label={mountLabel(mount.prefix, glance.saved)}
                  selected={mount.prefix === selected && !disabled}
                  disabled={disabled}
                  onSelect={() => onSelect(mount.prefix === selected ? null : mount.prefix)}
                  onMove={onMove}
                />
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  )
}

function MountRow({
  mount,
  label,
  selected,
  disabled,
  onSelect,
  onMove,
}: {
  mount: PlacedMount
  label: string
  selected: boolean
  disabled: boolean
  onSelect: () => void
  onMove: (mount: MountChange) => void
}) {
  const { prefix, xyz_m, yaw_rad, roll_rad, pitch_rad } = mount
  const change = (changed: Partial<MountChange>) => onMove({ prefix, xyz_m, yaw_rad, roll_rad, pitch_rad, ...changed })
  const at = (axis: number, mm: number) => {
    const xyz_m: [number, number, number] = [...mount.xyz_m]
    xyz_m[axis] = mm / 1000
    change({ xyz_m })
  }
  const stands =
    STANDS.find((way) => way.roll_deg === degrees(mount.roll_rad) && way.pitch_deg === degrees(mount.pitch_rad))
      ?.name ?? CUSTOM
  const angle = (name: string, rad: number, onCommit: (deg: number) => void) => (
    <NumberField
      label={`${label} ${name} in degrees`}
      className="h-9 w-16"
      value={degrees(rad)}
      disabled={disabled}
      onCommit={onCommit}
    />
  )
  return (
    <tr className={cn('border-t border-line', selected && 'bg-surface')}>
      <td className="py-1.5 pr-3">
        <button
          type="button"
          disabled={disabled}
          aria-pressed={selected}
          className={cn(
            'flex h-9 cursor-pointer items-center gap-2 rounded-sm px-2 font-semibold hover:bg-surface disabled:cursor-not-allowed',
            selected && 'outline outline-1 outline-accent'
          )}
          onClick={onSelect}
        >
          <Move3d className="size-4 text-muted" />
          {label}
        </button>
      </td>
      {[0, 1, 2].map((axis) => (
        <td key={axis} className="py-1.5 pr-3">
          <NumberField
            label={`${label} ${['forward', 'left', 'up'][axis]} in millimeters`}
            className="h-9 w-20"
            value={Math.round(mount.xyz_m[axis]! * 10000) / 10}
            disabled={disabled}
            onCommit={(mm) => at(axis, mm)}
          />
        </td>
      ))}
      <td className="py-1.5 pr-3">{angle('heading', mount.yaw_rad, (deg) => change({ yaw_rad: radians(deg) }))}</td>
      <td className="py-1.5 pr-3">
        <select
          aria-label={`${label} stands`}
          className={SELECT}
          value={stands}
          disabled={disabled}
          onChange={(event) => {
            const way = STANDS.find((candidate) => candidate.name === event.target.value)
            if (way) change({ roll_rad: radians(way.roll_deg), pitch_rad: radians(way.pitch_deg) })
          }}
        >
          {STANDS.map((way) => (
            <option key={way.name}>{way.name}</option>
          ))}
          {stands === CUSTOM && <option>{CUSTOM}</option>}
        </select>
      </td>
      <td className="py-1.5 pr-3">{angle('roll', mount.roll_rad, (deg) => change({ roll_rad: radians(deg) }))}</td>
      <td className="py-1.5">{angle('pitch', mount.pitch_rad, (deg) => change({ pitch_rad: radians(deg) }))}</td>
    </tr>
  )
}

/**
 * A unit as the page names it: the arm a yam's copy carries, by the arm's own label, or for an `openarm` torso the role
 * of the arms it carries.
 */
function mountLabel(prefix: string, saved: WorkcellWire | null | undefined): string {
  const arm = prefix.replace(/_$/, '') || 'follower'
  if (saved?.robot.arms.some((candidate) => candidate.name === arm)) return armLabel(saved, arm)
  return `${arm.charAt(0).toUpperCase()}${arm.slice(1)} torso`
}
