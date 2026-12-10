import { describe, expect, it } from 'vitest'

import { groupsOf, speedStanding, type ArmLimits, type JointLimits } from './limits'

const joint = (max_dps: number): JointLimits => ({
  name: 'joint1',
  min_deg: 0,
  max_deg: 90,
  max_dps,
  default_max_dps: 216,
  top_dps: 216,
})

const arm = (name: string, variant: string, max_dps: number): ArmLimits => ({
  arm: name,
  variant,
  role: 'follower',
  joints: [joint(max_dps)],
  tcp_max_mps: 1.5,
  default_tcp_max_mps: 1.5,
})

describe('speedStanding', () => {
  it('marks a speed above what ships, and refuses one past the top speed or not a speed', () => {
    expect(speedStanding(1.5, 1.5, null)).toBe('default')
    expect(speedStanding(1, 1.5, null)).toBe('lowered')
    expect(speedStanding(2, 1.5, null)).toBe('raised')
    expect(speedStanding(217, 216, 216)).toBe('past-top')
    expect(speedStanding(0, 216, 216)).toBe('invalid')
    expect(speedStanding(Number.NaN, 216, 216)).toBe('invalid')
  })
})

describe('groupsOf', () => {
  it('shares a table between arms alike, and sets apart one whose limits differ', () => {
    const alike = { arms: [arm('left', 'openyam', 216), arm('right', 'openyam', 216)] }
    expect(groupsOf(alike)).toEqual([[0, 1]])
    const apart = { arms: [arm('left', 'openyam', 216), arm('right', 'openyam', 100)] }
    expect(groupsOf(apart)).toEqual([[0], [1]])
  })
})
