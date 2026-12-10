import { Maximize2 } from 'lucide-react'
import type { ReactNode } from 'react'

import { armsOf, statusLabel, type Health, type Motor } from '@/api/motors'
import type { WorkcellWire } from '@/api/workcell'
import { Dialog } from '@/components/ui/Dialog'
import { cn } from '@/lib/utils'

import { jointLabel, type Glance } from '../control/glance'
import { armLabel, slaveIdOf } from './data'
import { celsius, degrees, fixed, newtonMeters } from './format'
import { HealthPill } from './HealthPill'
import { MotorInfo } from './MotorInfo'
import { positionText, type MotorReading, type ReadingSource, type Readings } from './readings'

const DOTS: Record<Health, string> = {
  ok: 'bg-ok',
  disabled: 'bg-off',
  off: 'bg-off',
  fault: 'bg-bad',
  unreachable: 'bg-bad',
}

/** Where the list's readings came from, in the few words its heading has room for. */
function sourceLabel(source: ReadingSource, sim: boolean, readAt: Date | undefined): string {
  switch (source) {
    case 'live':
      return 'Live'
    case 'last':
      return 'Last reading'
    case 'replay':
      return 'Replay'
    case 'scan':
      return `Scanned ${readAt?.toLocaleTimeString() ?? ''}`
    case 'none':
      return sim ? 'Read once the robot is active' : 'Scan or Activate to read'
  }
}

/**
 * The motors beside the robot view, by arm: each one's health, position and, on the hardware, its rotor's temperature,
 * as the loop reads them, or as a scan of the CAN interfaces did while the robot is down. A tap selects it in the view
 * and opens its details; the heading opens every motor's readings side by side.
 */
export function MotorList({
  glance,
  readings,
  source,
  selected,
  onSelect,
  onOpenAll,
}: {
  glance: Glance
  readings: Readings | null
  source: ReadingSource
  selected: number | null
  onSelect: (actuator: number) => void
  onOpenAll: () => void
}) {
  const { motors, saved, robot, hardware } = glance
  // The sim's motors have no temperature to read.
  const temps = robot?.sim === false
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 rounded-md border border-line px-3.5 py-3">
      <button
        type="button"
        onClick={onOpenAll}
        title="Every motor's position, velocity, torque and temperatures, side by side"
        className="-mx-1.5 -my-1 flex cursor-pointer items-center justify-between gap-2 rounded-sm px-1.5 py-1 text-xs font-semibold text-muted hover:bg-surface hover:text-ink"
      >
        <span className="flex items-center gap-1.5">
          Motors
          <Maximize2 className="size-3.5" />
        </span>
        <span className="font-normal">{sourceLabel(source, robot?.sim === true, hardware.readAt)}</span>
      </button>
      <div className="-mx-1.5 flex min-h-0 flex-col gap-2.5 overflow-y-auto">
        {armsOf(motors).map((arm) => (
          <div key={arm} className="flex flex-col">
            <span className="px-1.5 pb-0.5 text-[13px] font-semibold">{armLabel(saved, arm)}</span>
            {motors
              .filter((motor) => motor.arm === arm)
              .map((motor) => {
                const reading = readings?.get(motor.actuator)
                const silent = reading?.health === 'unreachable'
                return (
                  <button
                    key={motor.actuator}
                    type="button"
                    onClick={() => onSelect(motor.actuator)}
                    className={cn(
                      'flex h-7 cursor-pointer items-center gap-2 rounded-sm px-1.5 text-left text-[13px] hover:bg-surface',
                      motor.actuator === selected && 'bg-surface'
                    )}
                  >
                    <span className={cn('size-2 shrink-0 rounded-full', DOTS[reading?.health ?? 'off'])} />
                    <span className="min-w-0 flex-1 truncate">{jointLabel(motor.joint)}</span>
                    <span className="w-16 text-right font-mono text-xs text-ink-2">
                      {silent ? '—' : positionText(reading)}
                    </span>
                    {temps && (
                      <span className="w-11 text-right font-mono text-xs text-muted">
                        {silent ? '—' : celsius(reading?.tempRotorC)}
                      </span>
                    )}
                  </button>
                )
              })}
          </div>
        ))}
      </div>
    </div>
  )
}

/** One motor's details, opened from the list or the view: what was last read of it, then what its drive holds. */
export function MotorDialog({
  motor,
  reading,
  scannedAt,
  saved,
  down,
  sim,
  onClose,
}: {
  motor: Motor | undefined
  reading: MotorReading | undefined
  /** When the scan of the CAN interfaces that `reading` is off read it; `undefined` for a reading off the loop. */
  scannedAt: Date | undefined
  saved: WorkcellWire | null | undefined
  /** Whether the robot is down, which leaves the CAN interface free to ask the drive on. */
  down: boolean
  sim: boolean
  onClose: () => void
}) {
  return (
    <Dialog open={motor !== undefined} onOpenChange={(open) => !open && onClose()}>
      {motor !== undefined && (
        <MotorInfo
          key={`${motor.arm}/${motor.joint}`}
          arm={motor.arm}
          joint={motor.joint}
          title={`${armLabel(saved, motor.arm)} · ${jointLabel(motor.joint)}`}
          live={<Reading motor={motor} reading={reading} scannedAt={scannedAt} saved={saved} sim={sim} />}
          down={down}
          sim={sim}
        />
      )}
    </Dialog>
  )
}

function Reading({
  motor,
  reading,
  scannedAt,
  saved,
  sim,
}: {
  motor: Motor
  reading: MotorReading | undefined
  scannedAt: Date | undefined
  saved: WorkcellWire | null | undefined
  sim: boolean
}) {
  const slaveId = slaveIdOf(saved, motor.arm, motor.joint)
  // The jaw's opening is the loop's to work out: a scan reads the motor's angle alone.
  const opening = reading !== undefined && reading.gripM !== null
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-base font-semibold">
          {scannedAt === undefined ? 'Now' : `As scanned at ${scannedAt.toLocaleTimeString()}`}
        </h3>
        <HealthPill health={reading?.health ?? 'off'} label={statusLabel(reading?.status)} />
      </div>
      <div className="grid grid-cols-3 gap-x-4 gap-y-2 sm:grid-cols-4">
        <Field label="CAN ID">
          {slaveId === undefined ? '—' : `0x${slaveId.toString(16).padStart(2, '0').toUpperCase()}`}
        </Field>
        <Field label={opening ? 'Opening' : motor.joint === 'gripper' ? 'Motor angle' : 'Position'}>
          {positionText(reading)}
        </Field>
        {opening && <Field label="Motor angle">{degrees(reading.qRad)}</Field>}
        <Field label="Velocity">
          {reading?.qdRadS === undefined ? '—' : `${fixed(reading.qdRadS, 0, 180 / Math.PI)} °/s`}
        </Field>
        <Field label="Torque">{newtonMeters(reading?.tauNm)}</Field>
        {/* The sim's motors have no temperature to read. */}
        <Field label="MOS temp">{sim ? '—' : celsius(reading?.tempMosC)}</Field>
        <Field label="Rotor temp">{sim ? '—' : celsius(reading?.tempRotorC)}</Field>
      </div>
    </section>
  )
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <span className="text-xs text-muted">{label}</span>
      <span className="truncate font-mono text-[15px]">{children}</span>
    </div>
  )
}
