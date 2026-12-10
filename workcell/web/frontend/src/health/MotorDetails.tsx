import { ScanSearch } from 'lucide-react'
import { useMemo, type ReactNode } from 'react'

import type { RobotStatus } from '@/api/client'
import { armsOf, isLive, statusLabel, type Health, type Motor, type UrdfJoint } from '@/api/motors'
import { stops, type MotorProtection } from '@/api/protection'
import type { StateData } from '@/api/stream'
import type { DriverStatus } from '@/api/teleop'
import type { WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import type { Tone } from '@/components/ui/Dot'
import { Spinner } from '@/components/ui/Spinner'
import { cn } from '@/lib/utils'
import { jointLabel, jointShort, type Glance } from '@/pages/control/glance'
import { armLabel, slaveIdOf, type HardwareReport } from '@/pages/robot-info/data'
import { celsius, degrees, fixed, newtonMeters } from '@/pages/robot-info/format'
import {
  loopReadings,
  positionText,
  scannedReadings,
  type MotorReading,
  type ReadingSource,
  type Readings,
} from '@/pages/robot-info/readings'
import { actuatorLimitsOf, sharesOf } from '@/pages/robot-info/tint'

import { CARD_TONES } from './cards'
import { Stat } from './Stat'

// A column's head, by its motor's health.
const HEADS: Record<Health, string> = {
  ok: 'bg-[#e9f5ee] text-ok-ink',
  disabled: 'bg-surface text-muted',
  off: 'bg-surface text-muted',
  fault: 'bg-bad text-white',
  unreachable: 'bg-[#f6d3cf] text-[#8e3b34]',
}
// The rows of an arm's table, each as tall in the labels' column as in every motor's.
const ROWS = {
  head: 'h-7',
  position: 'h-8',
  velocity: 'h-5',
  torque: 'h-8',
  mos: 'h-5',
  rotor: 'h-8',
  firmware: 'h-5',
}

/** The rows there is something to read for: a scan reads no velocity or torque, and says each drive's firmware; the
 * sim's motors have no temperature. */
interface RowsShown {
  motion: boolean
  temps: boolean
  firmware: boolean
}
const LABEL = 'flex items-center text-[11px] font-semibold text-muted'
// What a joint is commanded to, as the view's target ghost is colored.
const TARGET = '#4f7cac'
const DEG = 180 / Math.PI

/** What a meter is filled with by how near its limit it stands, 0 to 1: green through amber to red. */
function rampColor(share: number): string {
  const [from, to, part] =
    share < 0.5 ? ['--color-ok', '--color-warn-dot', share * 2] : ['--color-warn-dot', '--color-bad', share * 2 - 1]
  return `color-mix(in oklab, var(${to}) ${Math.round(part * 100)}%, var(${from}))`
}

/** How near each actuator stands to each of its limits, 0 to 1, as the view's tints measure them. */
interface Shares {
  torque: Map<number, number> | null
  temperature: Map<number, number> | null
  limits: Map<number, number> | null
}

/** What motor protection makes of one motor now: the action each of its levels asks for, and why none can be judged. */
function protectionOf(protection: MotorProtection | undefined, actuator: number) {
  const hot = (protection?.hot ?? []).filter((motor) => motor.actuator === actuator)
  return {
    driver: hot.find((motor) => motor.sensor === 'driver'),
    winding: hot.find((motor) => motor.sensor === 'winding'),
    overloaded: protection?.overloaded.find((motor) => motor.actuator === actuator),
    unwatched: (protection?.unwatched ?? []).filter((motor) => motor.actuator === actuator).map((motor) => motor.why),
  }
}

/** The arm's interface, as the loop has it or as the scan placed it; `null` where neither says. */
function interfaceOf(report: HardwareReport | undefined, arm: string): string | null {
  const placed = report?.report?.hardware as { arm: string; interface: string | null }[] | undefined
  return (
    report?.links?.find((link) => link.arm === arm)?.interface ??
    placed?.find((one) => one.arm === arm)?.interface ??
    null
  )
}

/** What drives an arm, beside its name: the program while it has the arms, else what the driver says of it, the
 * Quest's clutch state, whether a follower follows, or whether it floats free. */
function armState(driver: DriverStatus | null, program: boolean, arm: string): string | null {
  if (program) return 'program'
  if (driver === null) return null
  if (driver.kind === 'episode_replay') return 'replay'
  if (driver.kind === 'float') return driver.status.floating ? 'floating' : null
  if (driver.kind === 'keyboard') return driver.status.driven === arm ? 'keys' : null
  if (driver.kind === 'leader_follower') {
    const follower = driver.status.followers.find((one) => one.name === arm)
    return follower === undefined ? null : follower.lag_rad === null ? 'not following' : 'following'
  }
  const quest = driver.status.arms.find((one) => one.name === arm)
  if (quest?.state === undefined || quest.state === null) return null
  return { idle: 'idle', anchoring: 'engaging', driving: 'driving', reclutch: 'release the clutch' }[quest.state]
}

/**
 * The motors' details: the readings summed up, then a table an arm, a column a motor and a row a reading, each beside
 * the limit it is read against and colored by how near it stands. Off the loop while the robot is active, and off a
 * scan of the CAN interfaces while it is not, which reads again from here. A motor tapped opens its joint on Robot
 * info.
 */
export function MotorDetails({
  glance,
  joints,
  onJoint,
}: {
  glance: Glance
  joints: UrdfJoint[] | undefined
  onJoint: (actuator: number) => void
}) {
  const { motors, saved, robot, state, hardware, driver } = glance
  const sim = robot?.sim === true
  const scanned = useMemo(() => scannedReadings(hardware.report, saved, motors), [hardware.report, saved, motors])
  const readings = useMemo(() => (state ? loopReadings(state, motors) : scanned), [state, motors, scanned])
  const source = state ? (isLive(robot) ? 'live' : 'last') : scanned ? 'scan' : 'none'
  const limits = useMemo(() => actuatorLimitsOf(joints ?? []), [joints])
  const shares = useMemo<Shares>(
    () => ({
      torque: state ? sharesOf('torque', state, limits) : null,
      temperature: state ? sharesOf('temperature', state, limits) : null,
      limits: state ? sharesOf('limits', state, limits) : null,
    }),
    [state, limits]
  )
  const shown: RowsShown = { motion: source !== 'scan', temps: !sim, firmware: source === 'scan' }
  const scannable = robot?.sim === false && !hardware.live
  if (motors.length === 0) return null

  return (
    <>
      <div className="flex items-center justify-between gap-4">
        <p className="text-sm text-muted">
          {sourceText(source, sim, hardware.readAt)} A bar fills toward the limit its reading is held to, green to red.
          Tap a motor for its details.
        </p>
        {scannable && (
          <Button
            size="sm"
            className="shrink-0"
            disabled={hardware.scanning || robot?.phase !== 'down'}
            onClick={() => void hardware.scan()}
            title="Probes every CAN interface for motors and reads each one's status, position and temperatures; holds the robot down meanwhile, and moves nothing"
          >
            {hardware.scanning ? <Spinner className="size-4" /> : <ScanSearch className="size-4" />}
            {source === 'scan' ? 'Scan again' : 'Scan CAN interfaces'}
          </Button>
        )}
      </div>
      <ErrorNote error={hardware.error} />
      <Summary
        motors={motors}
        saved={saved}
        readings={readings}
        robot={robot}
        state={state}
        limits={limits}
        source={source}
      />
      {armsOf(motors).map((arm) => (
        <ArmTable
          key={arm}
          label={armLabel(saved, arm)}
          interfaceName={sim ? null : interfaceOf(hardware.report, arm)}
          drivenBy={armState(driver, robot?.policy?.driving === 'policy', arm)}
          motors={motors.filter((motor) => motor.arm === arm)}
          saved={saved}
          readings={readings}
          state={state}
          shares={shares}
          travelRad={limits.travelRad}
          tauMaxNm={limits.tauMaxNm}
          protection={robot?.protection}
          shown={shown}
          onJoint={onJoint}
        />
      ))}
    </>
  )
}

function sourceText(source: Exclude<ReadingSource, 'replay'>, sim: boolean, readAt: Date | undefined): string {
  switch (source) {
    case 'live':
      return 'Live, as the loop reads each motor every tick.'
    case 'last':
      return 'The last reading of each motor before the fault.'
    case 'scan':
      return `As a scan of the CAN interfaces read each motor at ${readAt?.toLocaleTimeString() ?? '—'}, with the robot inactive; velocity and torque are read once it is active.`
    case 'none':
      return sim
        ? 'Not read yet: the motors are read once the robot is active.'
        : 'Not read yet: scan the CAN interfaces to read each motor without activating the robot.'
  }
}

/** The readings summed up: how many motors are well, the warmest, the one working hardest and the one nearest the end
 * of its travel, each named. */
function Summary({
  motors,
  saved,
  readings,
  robot,
  state,
  limits,
  source,
}: {
  motors: Motor[]
  saved: WorkcellWire | null | undefined
  readings: Readings | null
  robot: RobotStatus | undefined
  state: StateData | undefined
  limits: ReturnType<typeof actuatorLimitsOf>
  source: Exclude<ReadingSource, 'replay'>
}) {
  const name = (motor: Motor) => `${armLabel(saved, motor.arm)} ${jointLabel(motor.joint)}`
  const read = motors.flatMap((motor) => {
    const reading = readings?.get(motor.actuator)
    return reading === undefined ? [] : [{ motor, reading }]
  })
  const faulted = read.filter(({ reading }) => reading.health === 'fault')
  const silent = read.filter(({ reading }) => reading.health === 'unreachable')
  const sick = [...faulted, ...silent]
  const well = read.filter(({ reading }) => reading.health === 'ok' || reading.health === 'disabled')
  const enabled = read.filter(({ reading }) => reading.health === 'ok')

  const warmest = read
    .flatMap(({ motor, reading }) => [
      { motor, sensor: 'MOS', tempC: reading.tempMosC },
      { motor, sensor: 'rotor', tempC: reading.tempRotorC },
    ])
    .filter((one): one is { motor: Motor; sensor: string; tempC: number } => one.tempC !== undefined)
    .sort((a, b) => b.tempC - a.tempC)[0]
  const hot = robot?.protection?.hot ?? []

  const hardest = read
    .flatMap(({ motor, reading }) => {
      const tauMaxNm = limits.tauMaxNm.get(motor.actuator)
      return reading.tauNm === undefined || tauMaxNm === undefined
        ? []
        : [{ motor, tauNm: reading.tauNm, tauMaxNm, share: Math.abs(reading.tauNm) / tauMaxNm }]
    })
    .sort((a, b) => b.share - a.share)[0]
  const overloaded = robot?.protection?.overloaded ?? []

  // A gripper rests at the end of its travel, closed, so it is no joint near a limit.
  const nearest = read
    .flatMap(({ motor, reading }) => {
      const travelRad = limits.travelRad.get(motor.actuator)
      return reading.qRad === undefined || travelRad === undefined || motor.joint === 'gripper'
        ? []
        : [{ motor, leftRad: Math.min(reading.qRad - travelRad[0], travelRad[1] - reading.qRad) }]
    })
    .sort((a, b) => a.leftRad - b.leftRad)[0]
  const clamped = state?.clamped ?? []

  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      <Stat
        label="Motors"
        value={read.length === 0 ? '—' : `${well.length} of ${motors.length} OK`}
        sub={
          sick.length > 0
            ? [
                ...faulted.map(({ motor }) => `${name(motor)} at fault`),
                ...silent.map(({ motor }) => `${name(motor)} not replying`),
              ].join(', ')
            : read.length === 0
              ? 'not read yet'
              : `${enabled.length} with torque on${source === 'live' && state ? ` · read at ${Math.round(state.achieved_hz)} Hz` : ''}`
        }
        tone={sick.length > 0 ? 'bad' : read.length > 0 && well.length === motors.length ? 'ok' : 'plain'}
      />
      <Stat
        label="Warmest"
        value={warmest === undefined || robot?.sim === true ? '—' : celsius(warmest.tempC)}
        sub={
          robot?.sim === true
            ? "the sim's motors have no temperature"
            : warmest === undefined
              ? 'not read yet'
              : `${name(warmest.motor)} · ${warmest.sensor}`
        }
        tone={hot.length === 0 ? 'plain' : hot.some((motor) => stops(motor.action)) ? 'bad' : 'warn'}
      />
      <Stat
        label="Highest torque"
        value={hardest === undefined ? '—' : `${Math.round(hardest.share * 100)}%`}
        sub={
          hardest === undefined
            ? source === 'scan'
              ? 'read once the robot is active'
              : 'not read yet'
            : `${name(hardest.motor)} · ${fixed(Math.abs(hardest.tauNm), 1)} of ${hardest.tauMaxNm} N·m`
        }
        tone={overloaded.length === 0 ? 'plain' : overloaded.some((motor) => stops(motor.action)) ? 'bad' : 'warn'}
      />
      <Stat
        label={clamped.length > 0 ? 'Held at a limit' : 'Nearest the end of its travel'}
        value={
          clamped.length > 0
            ? clamped.length === 1
              ? '1 joint'
              : `${clamped.length} joints`
            : nearest === undefined
              ? '—'
              : `${fixed(Math.max(0, nearest.leftRad), 1, DEG)}° left`
        }
        sub={
          clamped.length > 0
            ? motors
                .filter((motor) => clamped.includes(motor.actuator))
                .map(name)
                .join(', ')
            : nearest === undefined
              ? 'not read yet'
              : name(nearest.motor)
        }
        tone={clamped.length > 0 ? 'warn' : 'plain'}
      />
    </div>
  )
}

/** How an arm's motors stand together, in a word, and the tone its card takes. */
function standingOf(healths: Health[], alarmed: boolean): { tone: Tone; text: string } {
  const faults = healths.filter((health) => health === 'fault').length
  const silent = healths.filter((health) => health === 'unreachable').length
  if (faults > 0) return { tone: 'bad', text: faults === 1 ? '1 fault' : `${faults} faults` }
  if (silent > 0) return { tone: 'bad', text: silent === healths.length ? 'no reply' : `${silent} not replying` }
  if (alarmed) return { tone: 'warn', text: 'over a protection level' }
  if (healths.every((health) => health === 'off')) return { tone: 'off', text: 'not read' }
  if (healths.every((health) => health === 'ok')) return { tone: 'ok', text: 'all OK' }
  return { tone: 'off', text: 'torque off' }
}

/** One arm: a column a motor, tapped for its details, and a row a reading, named down the left. */
function ArmTable({
  label,
  interfaceName,
  drivenBy,
  motors,
  saved,
  readings,
  state,
  shares,
  travelRad,
  tauMaxNm,
  protection,
  shown,
  onJoint,
}: {
  label: string
  interfaceName: string | null
  drivenBy: string | null
  motors: Motor[]
  saved: WorkcellWire | null | undefined
  readings: Readings | null
  state: StateData | undefined
  shares: Shares
  travelRad: Map<number, [number, number]>
  tauMaxNm: Map<number, number>
  protection: MotorProtection | undefined
  shown: RowsShown
  onJoint: (actuator: number) => void
}) {
  const alarmed = motors.some((motor) => {
    const levels = protectionOf(protection, motor.actuator)
    return levels.driver !== undefined || levels.winding !== undefined || levels.overloaded !== undefined
  })
  const standing = standingOf(
    motors.map((motor) => readings?.get(motor.actuator)?.health ?? 'off'),
    alarmed
  )
  return (
    <section
      aria-label={`${label}: ${standing.text}`}
      className={cn('flex min-w-0 flex-col gap-1.5 rounded-md border px-3 py-2.5', CARD_TONES[standing.tone].frame)}
    >
      <header className="flex items-baseline justify-between gap-2">
        <span className="flex min-w-0 items-baseline gap-2">
          <span className="truncate text-[15px] font-semibold">{label}</span>
          {interfaceName !== null && <span className="font-mono text-xs text-muted">{interfaceName}</span>}
          {drivenBy !== null && (
            <span className={cn('text-xs', drivenBy === 'release the clutch' ? 'text-bad-ink' : 'text-muted')}>
              {drivenBy}
            </span>
          )}
        </span>
        <span className={cn('shrink-0 text-xs font-semibold', CARD_TONES[standing.tone].text)}>{standing.text}</span>
      </header>
      {/* Scrolled sideways in a window too narrow for a column a motor. */}
      <div className="overflow-x-auto">
        <div
          className="grid min-w-160 gap-x-1.5 p-px"
          style={{ gridTemplateColumns: `4.25rem repeat(${motors.length}, minmax(0, 1fr))` }}
        >
          <div className="flex flex-col">
            <span className={ROWS.head} />
            <span className={cn(ROWS.position, LABEL)}>Position</span>
            {shown.motion && <span className={cn(ROWS.velocity, LABEL)}>Velocity</span>}
            {shown.motion && <span className={cn(ROWS.torque, LABEL)}>Torque</span>}
            {shown.temps && <span className={cn(ROWS.mos, LABEL)}>MOS temp</span>}
            {shown.temps && <span className={cn(ROWS.rotor, LABEL)}>Rotor temp</span>}
            {shown.firmware && <span className={cn(ROWS.firmware, LABEL)}>Firmware</span>}
          </div>
          {motors.map((motor) => (
            <MotorColumn
              key={motor.actuator}
              motor={motor}
              name={`${label} ${jointLabel(motor.joint)}`}
              slaveId={slaveIdOf(saved, motor.arm, motor.joint)}
              reading={readings?.get(motor.actuator)}
              state={state}
              shares={shares}
              travelRad={travelRad.get(motor.actuator)}
              tauMaxNm={tauMaxNm.get(motor.actuator)}
              levels={protectionOf(protection, motor.actuator)}
              shown={shown}
              onSelect={() => onJoint(motor.actuator)}
            />
          ))}
        </div>
      </div>
    </section>
  )
}

function MotorColumn({
  motor,
  name,
  slaveId,
  reading,
  state,
  shares,
  travelRad,
  tauMaxNm,
  levels,
  shown,
  onSelect,
}: {
  motor: Motor
  name: string
  slaveId: number | undefined
  reading: MotorReading | undefined
  state: StateData | undefined
  shares: Shares
  travelRad: [number, number] | undefined
  tauMaxNm: number | undefined
  levels: ReturnType<typeof protectionOf>
  shown: RowsShown
  onSelect: () => void
}) {
  const { actuator } = motor
  const health = reading?.health ?? 'off'
  const status = statusLabel(reading?.status)
  // A drive that stopped replying shows the last it sent, which is not where it stands now.
  const stale = health === 'unreachable'
  // With no controller active nothing is commanded, whatever the last command's positions were.
  const targetRad = state?.active ? state.q_commanded[actuator] : undefined
  const clamped = state?.clamped.includes(actuator) === true
  const cutoffC = state?.temp_rotor_cutoff_c[actuator] ?? null
  const canId = slaveId === undefined ? '' : ` · CAN ID 0x${slaveId.toString(16).padStart(2, '0').toUpperCase()}`
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-label={`${name}: ${status}`}
      title={`${name}: ${status}${canId}`}
      className={cn(
        'flex min-w-0 cursor-pointer flex-col rounded-[9px] bg-card px-1.5 pb-0.5 text-left ring-line-strong hover:ring-1',
        stale && 'text-muted'
      )}
    >
      <span className={cn(ROWS.head, 'flex items-center')}>
        <span
          className={cn(
            '-mx-0.5 flex h-[22px] min-w-0 flex-1 items-center justify-between gap-1 rounded-[7px] px-1.5 text-[11px]',
            HEADS[health],
            health === 'fault' && 'animate-pulse'
          )}
        >
          <span className="text-[13px] font-semibold">{jointShort(motor.joint)}</span>
          <span className="truncate font-medium">{status}</span>
        </span>
      </span>

      <Cell
        row={ROWS.position}
        title={
          travelRad === undefined
            ? undefined
            : `${degrees(reading?.qRad)} in a travel of ${degrees(travelRad[0])} to ${degrees(travelRad[1])}${
                targetRad === undefined ? '' : `, commanded to ${degrees(targetRad)}`
              }${clamped ? ': held at a limit by a guard this tick' : ''}`
        }
      >
        <Value tone={clamped ? 'warn' : undefined}>{stale ? '—' : positionText(reading)}</Value>
        {travelRad !== undefined && (
          <TravelMeter
            qRad={stale ? undefined : reading?.qRad}
            targetRad={targetRad}
            travelRad={travelRad}
            // A gripper rests at the end of its travel, closed, which is no limit it is near.
            share={motor.joint === 'gripper' ? undefined : shares.limits?.get(actuator)}
            clamped={clamped}
          />
        )}
      </Cell>

      {shown.motion && (
        <Cell row={ROWS.velocity}>
          <Value quiet>{reading?.qdRadS === undefined ? '—' : `${fixed(reading.qdRadS, 0, DEG)} °/s`}</Value>
        </Cell>
      )}

      {shown.motion && (
        <Cell
          row={ROWS.torque}
          title={
            levels.overloaded
              ? `Over a torque level for ${fixed(levels.overloaded.over_for_s, 0)} s: it trips at ${levels.overloaded.trips_at_nm} N·m`
              : levels.unwatched.includes('torque_full_scale_unknown')
                ? 'Motor protection cannot judge this torque: the motor’s full scale is not known'
                : tauMaxNm === undefined || reading?.tauNm === undefined
                  ? undefined
                  : `${newtonMeters(reading.tauNm)} of a full scale of ${tauMaxNm} N·m either way`
          }
        >
          <Value tone={levels.overloaded ? (stops(levels.overloaded.action) ? 'bad' : 'warn') : undefined}>
            {newtonMeters(reading?.tauNm)}
            {levels.unwatched.includes('torque_full_scale_unknown') && <Unwatched />}
          </Value>
          {tauMaxNm !== undefined && <TorqueMeter tauNm={reading?.tauNm} tauMaxNm={tauMaxNm} />}
        </Cell>
      )}

      {shown.temps && (
        <Cell
          row={ROWS.mos}
          title={
            levels.driver
              ? `Over a protection level: it trips at ${levels.driver.trips_at_c} °C, and the drive lets go at ${levels.driver.cutoff_c} °C`
              : levels.unwatched.includes('driver_cutoff_unknown')
                ? 'Motor protection cannot judge this temperature: the drive has not said where its driver stage cuts out'
                : undefined
          }
        >
          <Value tone={levels.driver ? (stops(levels.driver.action) ? 'bad' : 'warn') : undefined}>
            {stale ? '—' : celsius(reading?.tempMosC)}
            {!stale && levels.unwatched.includes('driver_cutoff_unknown') && <Unwatched />}
          </Value>
        </Cell>
      )}

      {shown.temps && (
        <Cell
          row={ROWS.rotor}
          title={
            levels.winding
              ? `Over a protection level: it trips at ${levels.winding.trips_at_c} °C, and the drive cuts out at ${levels.winding.cutoff_c} °C`
              : levels.unwatched.includes('winding_cutoff_unknown')
                ? 'Motor protection cannot judge this temperature: the drive has not said where its windings cut out'
                : cutoffC === null
                  ? undefined
                  : `The drive cuts out at ${cutoffC} °C`
          }
        >
          <Value tone={levels.winding ? (stops(levels.winding.action) ? 'bad' : 'warn') : undefined}>
            {stale ? '—' : celsius(reading?.tempRotorC)}
            {!stale && levels.unwatched.includes('winding_cutoff_unknown') && <Unwatched />}
          </Value>
          <Meter share={stale ? undefined : shares.temperature?.get(actuator)} />
        </Cell>
      )}

      {shown.firmware && (
        <Cell row={ROWS.firmware}>
          <Value quiet>{reading?.firmware ?? '—'}</Value>
        </Cell>
      )}
    </button>
  )
}

function Cell({ row, title, children }: { row: string; title?: string; children: ReactNode }) {
  return (
    <span className={cn(row, 'flex min-w-0 flex-col justify-center gap-[3px]')} title={title}>
      {children}
    </span>
  )
}

function Value({ tone, quiet, children }: { tone?: 'warn' | 'bad'; quiet?: boolean; children: ReactNode }) {
  return (
    <span
      className={cn(
        'flex items-center gap-1 truncate font-mono text-[13px] leading-4',
        quiet && 'text-ink-2',
        tone === 'warn' && 'font-semibold text-warn',
        tone === 'bad' && 'font-semibold text-bad-ink'
      )}
    >
      {children}
    </span>
  )
}

/** Beside a reading no protection level can be judged for, so it does not read as one that is watched and well. */
function Unwatched() {
  return (
    <span className="rounded-[4px] bg-warn-dot/30 px-1 font-sans text-[10px] font-semibold text-warn">unwatched</span>
  )
}

const TRACK = 'relative h-1.5 w-full shrink-0 rounded-full bg-surface-2'

/** A reading as a bar filled toward its limit, colored by how near it stands; its room left empty with no share to
 * draw, as where the limit is not known. */
function Meter({ share }: { share: number | undefined }) {
  return (
    <span className={cn(TRACK, 'overflow-hidden', share === undefined && 'invisible')}>
      {share !== undefined && (
        <span
          className="absolute inset-y-0 left-0 rounded-full"
          style={{ width: `${Math.max(4, share * 100)}%`, backgroundColor: rampColor(share) }}
        />
      )}
    </span>
  )
}

/** A torque as a bar from the middle toward the full scale of the way it pushes, colored by how much of it. */
function TorqueMeter({ tauNm, tauMaxNm }: { tauNm: number | undefined; tauMaxNm: number }) {
  const share = tauNm === undefined ? undefined : Math.min(1, Math.abs(tauNm) / tauMaxNm)
  return (
    <span className={cn(TRACK, 'overflow-hidden', share === undefined && 'invisible')}>
      {share !== undefined && tauNm !== undefined && (
        <span
          className="absolute inset-y-0"
          style={{ width: `${share * 50}%`, [tauNm < 0 ? 'right' : 'left']: '50%', backgroundColor: rampColor(share) }}
        />
      )}
      <span className="absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-faint" />
    </span>
  )
}

/** Where a joint stands in its travel, end to end, and in blue where it is commanded to: its mark reddening toward
 * either end, and the whole track amber while a guard holds it at a limit. */
function TravelMeter({
  qRad,
  targetRad,
  travelRad: [lowerRad, upperRad],
  share,
  clamped,
}: {
  qRad: number | undefined
  targetRad: number | undefined
  travelRad: [number, number]
  share: number | undefined
  clamped: boolean
}) {
  const at = (rad: number) => `${Math.min(100, Math.max(0, ((rad - lowerRad) / (upperRad - lowerRad)) * 100))}%`
  return (
    <span className={cn(TRACK, clamped && 'bg-warn-dot/40', qRad === undefined && 'invisible')}>
      {targetRad !== undefined && (
        <span
          className="absolute -top-1 h-3.5 w-0.5 -translate-x-1/2 rounded-full"
          style={{ left: at(targetRad), backgroundColor: TARGET }}
        />
      )}
      {qRad !== undefined && (
        <span
          className="absolute -top-0.5 h-2.5 w-1 -translate-x-1/2 rounded-full ring-1 ring-card"
          style={{
            left: at(qRad),
            backgroundColor: share === undefined || share === 0 ? 'var(--color-ink)' : rampColor(0.5 + share / 2),
          }}
        />
      )}
    </span>
  )
}
