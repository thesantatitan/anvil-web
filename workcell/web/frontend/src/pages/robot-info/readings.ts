import type { Schemas } from '@/api/client'
import { healthOf, healthOfStatus, NO_REPLY, type Health, type Motor } from '@/api/motors'
import type { StateData } from '@/api/stream'
import type { WorkcellWire } from '@/api/workcell'

import { slaveIdOf, type HardwareReport } from './data'
import { degrees, millimeters } from './format'

/**
 * What one motor last said of itself: off the loop's `state`, or off a scan of the CAN interfaces while the robot is
 * down, which reads where a drive stands and how warm it is, and no velocity or torque.
 */
export interface MotorReading {
  health: Health
  /** The drive's status as the hw interface names it. */
  status: string | undefined
  /** The joint's angle. Off a scan, the drive's own shaft angle, which the loop may take as whole turns away. */
  qRad: number | undefined
  /** A gripper's jaw opening, which only the loop works out: `null` for any other actuator, and off a scan. */
  gripM: number | null
  qdRadS: number | undefined
  tauNm: number | undefined
  tempMosC: number | undefined
  tempRotorC: number | undefined
  /** The drive's firmware version, which a scan asks for and the loop does not. */
  firmware: string | undefined
}

export type Readings = Map<number, MotorReading>

/** Where the readings shown came from: the loop now, its last before a fault, a replay of that fault, a scan of the CAN
 * interfaces, or nowhere yet. */
export type ReadingSource = 'live' | 'last' | 'replay' | 'scan' | 'none'

/** Every motor as the loop's `state` has it, by actuator. */
export function loopReadings(state: StateData, motors: Motor[]): Readings {
  return new Map(
    motors.map(({ actuator }) => [
      actuator,
      {
        health: healthOf(state, actuator),
        status: state.status_names[actuator],
        qRad: state.q[actuator],
        gripM: state.grip_m[actuator] ?? null,
        qdRadS: state.qd[actuator],
        tauNm: state.tau[actuator],
        tempMosC: state.temp_mos_c[actuator],
        tempRotorC: state.temp_rotor_c[actuator],
        firmware: undefined,
      },
    ])
  )
}

/**
 * Every motor of the saved workcell as a scan of the CAN interfaces found it, by actuator: on the link the scan's
 * readiness check placed its arm on, the drive that answered at its joint's CAN ID, and no reply where none did. `null`
 * for a report that is no scan, or a scan the saved workcell was not checked against, which places no arm.
 */
export function scannedReadings(
  report: HardwareReport | undefined,
  saved: WorkcellWire | null | undefined,
  motors: Motor[]
): Readings | null {
  if (report?.source !== 'probe' || !report.report) return null
  const placed = report.report.hardware as { arm: string; motors: Schemas['SurveyedMotor'][] }[]
  return new Map(
    motors.map((motor) => {
      const slaveId = slaveIdOf(saved, motor.arm, motor.joint)
      const answered = placed.find((arm) => arm.arm === motor.arm)?.motors.find((drive) => drive.slave === slaveId)
      return [
        motor.actuator,
        {
          health: answered ? healthOfStatus(answered.status) : 'unreachable',
          status: answered ? (answered.status ?? undefined) : NO_REPLY,
          qRad: answered?.position_deg == null ? undefined : (answered.position_deg * Math.PI) / 180,
          gripM: null,
          qdRadS: undefined,
          tauNm: undefined,
          tempMosC: answered?.temp_mos_c ?? undefined,
          tempRotorC: answered?.temp_rotor_c ?? undefined,
          firmware: answered?.firmware ?? undefined,
        },
      ]
    })
  )
}

/** A motor's position as an operator reads it: a gripper's jaw opening where the loop gave it, else the angle. */
export function positionText(reading: MotorReading | undefined): string {
  if (reading === undefined) return '—'
  return reading.gripM === null ? degrees(reading.qRad) : millimeters(reading.gripM)
}
