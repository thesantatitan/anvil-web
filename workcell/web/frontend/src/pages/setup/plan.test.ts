import { describe, expect, it } from 'vitest'

import type { UrdfJoint } from '@/api/motors'
import type { WorkcellWire } from '@/api/workcell'

import { planPoses, type ZeroPlan } from './plan'

const joint = (actuator: number, name: string, travel: [number, number]): UrdfJoint => ({
  name: `left_${name}`,
  actuator,
  external: null,
  scale: 1,
  offset: 0,
  arm: 'left',
  joint: name,
  tau_max_nm: 1,
  travel_rad: travel,
})

describe('planPoses', () => {
  it('keeps a held joint where it was and drives a search to its end of travel', () => {
    const wire = {
      robot: {
        arms: [
          {
            name: 'left',
            bus: 'follower_l',
            role: 'follower',
            side: 'left',
            description: {
              family: 'openyam',
              version: 2,
              joints: [
                { name: 'j1', motor: 'J1' },
                { name: 'j2', motor: 'J2' },
              ],
            },
          },
        ],
      },
      cameras: [],
    } as unknown as WorkcellWire
    const joints = [joint(0, 'j1', [-2, 3]), joint(1, 'j2', [0, 3.5])]
    const plan: ZeroPlan = {
      pin_deg: 5,
      parked_deg: [0, 0],
      steps: [
        { step: 'move', deg: [null, 90] },
        { step: 'search', joint: 'j1', end: 'min' },
        { step: 'move', deg: [0, 90] },
      ],
    }
    const deg = (value: number) => (value * Math.PI) / 180
    expect(planPoses(plan, wire, joints)).toEqual([
      [0, 0],
      [0, deg(90)],
      [-2, deg(90)],
      [0, deg(90)],
    ])
  })
})
