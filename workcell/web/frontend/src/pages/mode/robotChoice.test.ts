import { describe, expect, it } from 'vitest'

import type { Mode } from '@/api/workcell'

import { pickRobot } from './robotChoice'

function robot(family: string, version: number, followers: number): Mode {
  return {
    robot: `${family}-${version}-${followers}`,
    family,
    version,
    followers,
    robotLabel: '',
    robotDescription: '',
    control: 'quest',
    policy: false,
  }
}

const ROBOTS = [
  robot('openarm', 2, 2),
  robot('openarm', 1, 2),
  robot('openyam', 2, 1),
  robot('openyam', 2, 2),
  robot('openyam', 1, 1),
  robot('openyam', 1, 2),
]
const [openarmV2, , yamV2Single, yamV2Pair, yamV1Single, yamV1Pair] = ROBOTS

describe('pickRobot', () => {
  it('keeps the arrangement across a version and the version across an arrangement', () => {
    expect(pickRobot(ROBOTS, yamV2Single, { version: 1 }, undefined)).toBe(yamV1Single)
    expect(pickRobot(ROBOTS, yamV2Single, { followers: 2 }, undefined)).toBe(yamV2Pair)
  })

  it('lands a family on what the buses detected there, else on what it can keep', () => {
    expect(pickRobot(ROBOTS, openarmV2, { family: 'openyam' }, yamV1Single)).toBe(yamV1Single)
    expect(pickRobot(ROBOTS, openarmV2, { family: 'openyam' }, undefined)).toBe(yamV2Pair)
    expect(pickRobot(ROBOTS, yamV2Single, { family: 'openarm' }, yamV2Single)).toBe(openarmV2)
    // An OpenYAM's version is the way its base plate lies, which is no OpenArm's version.
    expect(pickRobot(ROBOTS, yamV1Pair, { family: 'openarm' }, undefined)).toBe(openarmV2)
  })
})
