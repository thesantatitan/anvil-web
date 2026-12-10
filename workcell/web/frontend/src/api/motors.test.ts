import { describe, expect, it } from 'vitest'

import { armsOf, healthOf, motorsOf, type UrdfJoint } from './motors'
import type { StateData } from './stream'

const joint = (name: string, actuator: number | null, arm: string | null, motor: string | null): UrdfJoint => ({
  name,
  actuator,
  external: null,
  scale: 1,
  offset: 0,
  arm,
  joint: motor,
  tau_max_nm: null,
  travel_rad: null,
})

function state(status_names: string[], status_faults: boolean[]): StateData {
  const zeros = status_names.map(() => 0)
  return {
    q: zeros,
    qd: zeros,
    tau: zeros,
    status_names,
    status_faults,
    temp_mos_c: zeros,
    temp_rotor_c: zeros,
    temp_rotor_cutoff_c: zeros.map(() => null),
    grip_m: zeros.map(() => null),
    q_commanded: zeros,
    clamped: [],
    clamped_since_activation: [],
    gain_ramp: 1,
    active: 'joint',
    achieved_hz: 500,
    late_us: 0,
    external_q: [],
    external_measured: [],
    external_reported_age_s: [],
    external_q_commanded: [],
    external_commanded_by: [],
    external_commanded_age_s: [],
    frames_sent: zeros,
    frames_answered: zeros,
    frames_refused: zeros,
  }
}

describe('motorsOf', () => {
  it('lists each actuator once in actuator order, a gripper of two fingers as one motor', () => {
    const motors = motorsOf([
      joint('right_joint_1', 2, 'right', 'joint_1'),
      joint('left_finger_joint1', 1, 'left', 'gripper'),
      joint('left_finger_joint2', 1, 'left', 'gripper'),
      joint('left_joint_1', 0, 'left', 'joint_1'),
      joint('free', null, null, null),
    ])
    expect(motors).toEqual([
      { actuator: 0, arm: 'left', joint: 'joint_1' },
      { actuator: 1, arm: 'left', joint: 'gripper' },
      { actuator: 2, arm: 'right', joint: 'joint_1' },
    ])
    expect(armsOf(motors)).toEqual(['left', 'right'])
  })
})

describe('healthOf', () => {
  it('tells a drive with no reply from one reporting a fault, and both from one with its torque off', () => {
    const latest = state(
      ['Enabled', 'CommunicationLoss', 'MosOvertemperature', 'Disabled', '0x07'],
      [false, true, true, false, true]
    )
    expect([0, 1, 2, 3, 4].map((actuator) => healthOf(latest, actuator))).toEqual([
      'ok',
      'unreachable',
      'fault',
      'disabled',
      'fault',
    ])
  })

  it('is off with no reading, or for an actuator the reading does not have', () => {
    expect(healthOf(undefined, 0)).toBe('off')
    expect(healthOf(state(['Enabled'], [false]), 3)).toBe('off')
  })
})
