import { describe, expect, it } from 'vitest'

import { driverStatusOf, engagedHoldingText, holdingText, episodeOfPath, nextEpisode, parseBinding } from './teleop'

const episode = (session: string, index: number) => ({
  session,
  index,
  size_bytes: 1,
  modified_at: '',
  recorded_at: null,
  duration_s: null,
  can_good_pct: null,
  frames_good_pct: null,
  compressed: false,
  compressing: false,
  finished: true,
  queued: false,
  message_count: null,
  topic_count: null,
  cameras: [],
  outcome: null,
  note: null,
  annotations: [],
  relabeled: false,
})

describe('episodes', () => {
  it('reads the episode a recording is from its path', () => {
    expect(episodeOfPath('/home/op/anvil-episodes/cup-stacking/0007.mcap')).toBe(7)
    expect(episodeOfPath(null)).toBeNull()
  })

  it('numbers the next episode after the highest, not the count, as the recorder does', () => {
    const onDisk = [episode('a', 1), episode('a', 4), episode('b', 9)]
    expect(nextEpisode(onDisk, 'a')).toBe(5)
    expect(nextEpisode(onDisk, 'new')).toBe(1)
  })
})

describe('the Quest', () => {
  it('splits a binding into its action and the argument the action carries', () => {
    expect(parseBinding('switch_profile:3')).toEqual({ verb: 'switch_profile', argument: '3' })
    expect(parseBinding('rehome')).toEqual({ verb: 'rehome', argument: null })
  })

  it('tells the drivers apart by what their status reports', () => {
    expect(driverStatusOf({ followers: [] })?.kind).toBe('leader_follower')
    expect(driverStatusOf({ headset: [], arms: [] })?.kind).toBe('quest')
    expect(driverStatusOf({ session: 'picks', index: 1, duration_s: 4 })?.kind).toBe('episode_replay')
    expect(driverStatusOf(null)).toBeNull()
  })
})

describe('who holds', () => {
  const armName = (arm: string) => arm.replace('_', ' ')
  // Each leader's three joints and its handle, the left leader's at 0 to 3 and the right's at 4 to 7.
  const motors = ['leader_left', 'leader_right'].flatMap((arm, side) =>
    [0, 1, 2, 3].map((joint) => ({
      actuator: side * 4 + joint,
      arm,
      joint: joint === 3 ? 'gripper' : `joint_${joint + 1}`,
    }))
  )
  const status = (left: { unmeasured?: number[]; undriven?: number[] }, right = {}) => ({
    followers: [
      { name: 'left follower', lag_rad: 0, holding: { unmeasured: [], undriven: [], ...left } },
      { name: 'right follower', lag_rad: 0, holding: { unmeasured: [], undriven: [], ...right } },
    ],
  })

  it('says nothing while no leader is out', () => {
    expect(holdingText(status({}), motors, armName)).toBeNull()
    expect(engagedHoldingText(status({}), motors, armName)).toBeNull()
  })

  it('names the one follower that holds, and says the other mirrors', () => {
    expect(holdingText(status({ undriven: [1] }), motors, armName)).toBe(
      "The left follower is holding still because its leader joint is out. leader left joint_2: not enabled. Check that leader's power and cable, then Deactivate and Activate."
    )
    expect(engagedHoldingText(status({ undriven: [1] }), motors, armName)).toBe(
      "Engaged, but the left follower holds still until its leader's joints answer; the other mirrors its leader."
    )
    expect(holdingText(status({ unmeasured: [0, 1] }), motors, armName)).toContain(
      '2 motors on the leader left arm: not answering'
    )
  })

  it('names both followers when both hold', () => {
    expect(holdingText(status({ undriven: [1] }, { unmeasured: [5] }), motors, armName)).toMatch(
      /^The left and right followers are holding still because their leader joints are out\..*Check those leaders' power and cables, then/
    )
    expect(engagedHoldingText(status({ undriven: [1] }, { unmeasured: [5] }), motors, armName)).toBe(
      "Engaged, but the left and right followers hold still until their leaders' joints answer."
    )
  })

  it('says it is only the gripper when only a handle is out, and holds no arm', () => {
    expect(holdingText(status({}, { undriven: [7] }), motors, armName)).toMatch(
      /^The right follower's gripper is holding still because its leader handle is out\..*Check that handle's/
    )
    expect(engagedHoldingText(status({}, { undriven: [7] }), motors, armName)).toBeNull()
  })
})
