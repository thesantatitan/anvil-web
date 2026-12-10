import { describe, expect, it } from 'vitest'

import type { WorkcellWire } from '@/api/workcell'

import type { HardwareReport } from './data'
import { scannedReadings } from './readings'

describe('scannedReadings', () => {
  it('reads each motor off its own arm’s link, where both arms answer at the same CAN IDs', () => {
    const arm = (name: string) => ({
      name,
      description: { joints: [{ name: 'joint1', slave_id: 1 }], gripper: { joint: { name: 'gripper', slave_id: 8 } } },
    })
    const saved = { robot: { arms: [arm('left'), arm('right')] } } as unknown as WorkcellWire
    const drive = (slave: number, status: string, position_deg: number) => ({
      slave,
      master: slave + 16,
      firmware: '5.0.1.3',
      status,
      position_deg,
      temp_mos_c: 30,
      temp_rotor_c: 40,
    })
    const report = {
      source: 'probe',
      report: {
        hardware: [
          { arm: 'left', interface: 'can0', motors: [drive(1, 'Disabled', 90)] },
          { arm: 'right', interface: 'can1', motors: [drive(1, 'Overcurrent', -90), drive(8, 'Disabled', 0)] },
        ],
      },
    } as unknown as HardwareReport
    const motors = [
      { actuator: 0, arm: 'left', joint: 'joint1' },
      { actuator: 1, arm: 'left', joint: 'gripper' },
      { actuator: 2, arm: 'right', joint: 'joint1' },
      { actuator: 3, arm: 'right', joint: 'gripper' },
    ]

    const readings = scannedReadings(report, saved, motors)

    expect([0, 1, 2, 3].map((actuator) => readings?.get(actuator)?.health)).toEqual([
      'disabled',
      'unreachable',
      'fault',
      'disabled',
    ])
    expect(readings?.get(0)?.qRad).toBeCloseTo(Math.PI / 2)
    expect(readings?.get(2)?.qRad).toBeCloseTo(-Math.PI / 2)
    expect(readings?.get(1)?.tempRotorC).toBeUndefined()
  })
})
