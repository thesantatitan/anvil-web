import { call, client, type RobotStatus, type Schemas } from './client'
import type { StateData } from './stream'

export type UrdfJoint = Schemas['UrdfJoint']

/** One actuator of the robot: the motor in it, by its arm and its joint as the description names them. */
export interface Motor {
  actuator: number
  arm: string
  joint: string
}

/** Every actuator the URDF's joints follow, once each and in actuator order: a gripper's two fingers are one motor. */
export function motorsOf(joints: UrdfJoint[]): Motor[] {
  const byActuator = new Map<number, Motor>()
  for (const joint of joints) {
    if (joint.actuator === null || joint.arm === null || joint.joint === null) continue
    byActuator.set(joint.actuator, { actuator: joint.actuator, arm: joint.arm, joint: joint.joint })
  }
  return [...byActuator.values()].sort((a, b) => a.actuator - b.actuator)
}

/** The arms, in actuator order. */
export function armsOf(motors: Motor[]): string[] {
  return [...new Set(motors.map((motor) => motor.arm))]
}

/** The URDF's joints and the motors they follow, for the saved workcell; refused as `no_workcell` before one is. */
export async function urdfJoints(): Promise<UrdfJoint[]> {
  return call(client.GET('/api/v1/workcell/urdf/joints'))
}

/**
 * How a motor is doing, as the page colors it: `fault` red, `unreachable` pink for a drive whose replies stopped,
 * `disabled` with its torque off, `off` with no live reading at all.
 */
export type Health = 'ok' | 'disabled' | 'fault' | 'unreachable' | 'off'

// What the hw interface reports for a drive it has had no reply from, and what a Damiao drive reports itself when
// its own command timeout runs out: either way the link to it is the problem, not the motor.
export const NO_REPLY = 'CommunicationLoss'

/** An actuator's health off the `state` topic's message; `off` without one. */
export function healthOf(state: StateData | undefined, actuator: number): Health {
  if (state === undefined) return 'off'
  const status = state.status_names[actuator]
  if (status === undefined) return 'off'
  if (state.status_faults[actuator]) return status === NO_REPLY ? 'unreachable' : 'fault'
  return status === 'Enabled' ? 'ok' : 'disabled'
}

/**
 * A drive's health off the status it gave a scan of the CAN interfaces, where no loop says which statuses are faults:
 * any but the two a well drive reports is one, as the loop has it. `off` for a drive that answered with no status.
 */
export function healthOfStatus(status: string | null): Health {
  if (status === null) return 'off'
  if (status === 'Enabled') return 'ok'
  if (status === 'Disabled') return 'disabled'
  return status === NO_REPLY ? 'unreachable' : 'fault'
}

/** What the drives' statuses are called on the page; one not named here shows as the hw interface names it. */
const STATUS_LABELS: Record<string, string> = {
  Enabled: 'OK',
  Disabled: 'Torque off',
  CommunicationLoss: 'No reply',
  Overvoltage: 'Overvoltage',
  Undervoltage: 'Undervoltage',
  Overcurrent: 'Overcurrent',
  MosOvertemperature: 'Drive electronics too hot',
  CoilOvertemperature: 'Motor too hot',
  Overload: 'Overload',
}

export function statusLabel(status: string | undefined): string {
  if (status === undefined) return '—'
  return STATUS_LABELS[status] ?? status
}

/** A CAN controller's state as the kernel reports it, in the words a person reads: error-active is the healthy one. */
export function canStateLabel(state: string): string {
  return state === 'ERROR-ACTIVE' ? 'healthy' : state.toLowerCase()
}

/** What a drive's status means for the operator and what to do about it, said beside the joint. */
export function statusAdvice(status: string | undefined, health: Health): string {
  switch (status) {
    case undefined:
      return 'No live reading: the robot is not active.'
    case 'Enabled':
      return 'Healthy: torque on and answering every tick.'
    case 'Disabled':
      return 'Answering, with its torque off. While the robot is active that means its power was cut, or it never enabled: Deactivate and Activate again to enable it.'
    case NO_REPLY:
      return 'No reply from this motor: its position and temperatures are the last it sent. The other motors carry on. Replies lost for a moment clear on their own, but a motor that lost power, or was off when the robot was activated, is driven again only from the next Activate: check its power and cable, then Deactivate and Activate, which names a motor that still does not answer.'
    case 'MosOvertemperature':
    case 'CoilOvertemperature':
      return 'Too hot to drive. Deactivate and let it cool; a joint holding a load for long, or pushing against something, heats up.'
    case 'Overcurrent':
    case 'Overload':
      return 'Pushing harder than it can. Check that the arm is not blocked or carrying too much, then Deactivate and Activate again.'
    case 'Overvoltage':
    case 'Undervoltage':
      return 'The supply to this motor is out of range. Check the power supply and its cable, then Deactivate and Activate again.'
    default:
      return health === 'fault'
        ? 'The drive reports a fault. Deactivate and Activate again; activating names a motor that does not come up.'
        : 'The drive reports this status.'
  }
}

/** Whether the `state` topic's readings are the robot as it is now: while there is a loop, and not after a fault. */
export function isLive(robot: RobotStatus | undefined): boolean {
  return (
    robot?.phase === 'up' ||
    robot?.phase === 'homing' ||
    robot?.phase === 'burning_in' ||
    robot?.phase === 'stopping' ||
    robot?.phase === 'estopped'
  )
}
