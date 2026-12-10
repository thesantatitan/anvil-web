import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/client'
import type { ArmWire, WorkcellWire } from '@/api/workcell'

import {
  armLinks,
  assign,
  assignAndInfer,
  confirmGuesses,
  missingMotors,
  placedArms,
  ruleOut,
  savedEdits,
  UNMATCHED,
  type ArmLink,
  type Edits,
} from './armLinks'

type PlacedBy = Schemas['DetectedArm']['placed_by']

// As much of an arm as the links read.
function arm(name: string, bus: string): ArmWire {
  return {
    name,
    bus,
    role: 'follower',
    side: name === 'left' ? 'left' : 'right',
    bus_overridden: false,
    description: { family: 'openarm', version: 2, joints: [] },
  } as unknown as ArmWire
}

function link(name: string, namedFor: string | null): Schemas['SurveyedInterface'] {
  return {
    interface: name,
    named_for: namedFor,
    error: null,
    can_state: null,
    bit_rate_bps: null,
    rx_errors: 0,
    tx_errors: 0,
    motors: [],
    identified: null,
  }
}

const WIRE = {
  robot: { arms: [arm('left', 'follower_l'), arm('right', 'follower_r')] },
  cameras: [],
} as unknown as WorkcellWire

function hardware(placedBy: PlacedBy): Schemas['HardwareReport'] {
  return {
    source: 'probe',
    interfaces: [link('can0', 'follower_l'), link('can1', 'follower_r')],
    presets: [
      {
        name: 'BIMANUAL',
        records_ignored: false,
        undriven: [],
        arms: [
          { arm: 'left', interface: 'can0', placed_by: placedBy, could_be_on: ['can0', 'can1'] },
          { arm: 'right', interface: 'can1', placed_by: placedBy, could_be_on: ['can0', 'can1'] },
        ],
      },
    ],
  }
}

describe('armLinks', () => {
  it("reads an arm its port's name placed as a guess, for someone to confirm", () => {
    const links = armLinks('BIMANUAL', WIRE, hardware('link_name'), {}, UNMATCHED)
    expect(links.map((placed) => placed.placedBy)).toEqual(['guess', 'guess'])
  })

  it('moves an arm placed for certain, naming the link its declared bus does not', () => {
    const found = hardware('only')
    const links = armLinks('BIMANUAL', WIRE, found, { left: 'can1', right: 'can0' }, UNMATCHED)
    expect(placedArms(WIRE, links, found).map((placed) => placed.bus)).toEqual(['can1', 'can0'])
    // Unmoved, each keeps the bus it is declared on.
    const unmoved = armLinks('BIMANUAL', WIRE, found, {}, UNMATCHED)
    expect(placedArms(WIRE, unmoved, found).map((placed) => placed.bus)).toEqual(['follower_l', 'follower_r'])
  })

  it('names the link of an arm its records placed off its declared bus, which a robot coming up may not read', () => {
    const found = hardware('records')
    const [left, right] = found.presets![0]!.arms
    left!.interface = 'can1'
    right!.interface = 'can0'
    const links = armLinks('BIMANUAL', WIRE, found, {}, UNMATCHED)
    const placed = placedArms(WIRE, links, found)
    expect(placed.map((arm) => [arm.bus, arm.bus_overridden])).toEqual([
      ['can1', false],
      ['can0', false],
    ])
  })

  it('saves arms someone put on ports as set by hand, and reads them back the same', () => {
    const found = hardware('guess')
    // Left as guessed, the guess shown is saved as set by hand too, so what runs is what was shown.
    for (const edits of [{}, { left: 'can1', right: 'can0' }] as Edits[]) {
      const links = armLinks('BIMANUAL', WIRE, found, edits, UNMATCHED)
      const saved = { ...WIRE, robot: { ...WIRE.robot, arms: placedArms(WIRE, links, found) } }
      expect(saved.robot.arms.map((placed) => placed.bus_overridden)).toEqual([true, true])
      const reread = armLinks('BIMANUAL', WIRE, found, savedEdits('BIMANUAL', saved, found), UNMATCHED)
      expect(reread.map((placed) => placed.link)).toEqual(links.map((placed) => placed.link))
      expect(placedArms(WIRE, reread, found)).toEqual(saved.robot.arms)
    }
  })
})

describe('assign', () => {
  it('takes the arm that was on a port off it where the arm put there came from none', () => {
    // No link stands for either arm's bus, so nothing detected places neither.
    const found = { ...hardware('guess'), interfaces: [link('can0', null)], presets: [] }
    const first = assign(armLinks('BIMANUAL', WIRE, found, {}, UNMATCHED), UNMATCHED, 'left', 'can0')
    const second = assign(armLinks('BIMANUAL', WIRE, found, {}, first), first, 'right', 'can0')
    const links = armLinks('BIMANUAL', WIRE, found, {}, second)
    expect(links.map((placed) => placed.link)).toEqual([null, 'can0'])
  })
})

describe('confirmGuesses', () => {
  it("keeps each guessed arm where it is as someone's choice, a guess no longer", () => {
    const found = hardware('guess')
    const guessed = armLinks('BIMANUAL', WIRE, found, {}, UNMATCHED)
    const links = armLinks('BIMANUAL', WIRE, found, {}, confirmGuesses(guessed, UNMATCHED))
    expect(links).toEqual([
      { arm: 'left', link: 'can0', placedBy: null, couldBeOn: ['can0', 'can1'] },
      { arm: 'right', link: 'can1', placedBy: null, couldBeOn: ['can0', 'can1'] },
    ])
  })
})

describe('assignAndInfer', () => {
  it('puts the last arm on the last port once every other is said', () => {
    const quad = {
      robot: { arms: ['a', 'b', 'c'].map((name, index) => arm(name, `can${index}`)) },
      cameras: [],
    } as unknown as WorkcellWire
    const found = { ...hardware('guess'), interfaces: ['can0', 'can1', 'can2'].map((name) => link(name, null)) }
    const ports = ['can0', 'can1', 'can2']
    // One of three said: two left, nothing to infer.
    const one = assignAndInfer(armLinks('BIMANUAL', quad, found, {}, UNMATCHED), UNMATCHED, ports, 'a', 'can2')
    expect(one).toMatchObject({ matching: { edits: { a: 'can2', c: 'can0' }, said: ['a'] }, next: 'can1' })
    // The arm whose port it took is where it was only as a guess: nobody said so.
    const moved = armLinks('BIMANUAL', quad, found, {}, one.matching)
    expect(moved.map((placed) => [placed.link, placed.placedBy])).toEqual([
      ['can2', null],
      ['can1', 'guess'],
      ['can0', 'guess'],
    ])
    // Two of three said: the third is on the port left.
    const two = assignAndInfer(moved, one.matching, ports, 'b', 'can0')
    const all = { edits: { a: 'can2', b: 'can0', c: 'can1' }, said: ['a', 'b', 'c'] }
    expect(two).toMatchObject({ matching: all, next: null })
  })

  it('needs only which side one arm of each role is on', () => {
    const ports = ['can0', 'can1', 'can2', 'can3']
    const [followers, leaders] = [
      ['can0', 'can2'],
      ['can1', 'can3'],
    ]
    const links: ArmLink[] = [
      { arm: 'left', link: 'can0', placedBy: 'guess', couldBeOn: followers },
      { arm: 'right', link: 'can2', placedBy: 'guess', couldBeOn: followers },
      { arm: 'leader_left', link: 'can1', placedBy: 'guess', couldBeOn: leaders },
      { arm: 'leader_right', link: 'can3', placedBy: 'guess', couldBeOn: leaders },
    ]
    // Told the left follower, the right one is on the other follower port, and the leaders are still to say.
    const first = assignAndInfer(links, UNMATCHED, ports, 'left', 'can2')
    expect(first).toMatchObject({ matching: { edits: { left: 'can2', right: 'can0' } }, next: 'can1' })
    const second = assignAndInfer(links, first.matching, ports, 'leader_right', 'can1')
    expect(second).toMatchObject({ matching: { edits: { leader_right: 'can1', leader_left: 'can3' } }, next: null })
  })

  it('asks next about the port the arm still to say is on, not the first with motors', () => {
    // The Quest's two followers among a pair's four arms, nothing telling a leader's port from a follower's.
    const ports = ['can0', 'can1', 'can2', 'can3']
    const links: ArmLink[] = [
      { arm: 'left', link: 'can0', placedBy: 'guess', couldBeOn: ports },
      { arm: 'right', link: 'can2', placedBy: 'guess', couldBeOn: ports },
    ]
    expect(assignAndInfer(links, UNMATCHED, ports, 'left', 'can0').next).toBe('can2')
  })
})

describe('ruleOut', () => {
  it('moves the arm shown on a port that carries none of them to the next it could be on, a guess to ask about', () => {
    // The Quest's right follower guessed onto a leader's port, the left one said.
    const ports = ['can0', 'can1', 'can2', 'can3']
    const said = { edits: { left: 'can0' }, said: ['left'], ruledOut: [] }
    const links: ArmLink[] = [
      { arm: 'left', link: 'can0', placedBy: null, couldBeOn: ports },
      { arm: 'right', link: 'can1', placedBy: 'guess', couldBeOn: ports },
    ]
    const first = ruleOut(links, said, ports, 'can1')
    expect(first).toEqual({
      matching: { edits: { left: 'can0', right: 'can2' }, said: ['left'], ruledOut: ['can1'] },
      next: 'can2',
    })
    // The next one ruled out too leaves the arm one port, which it is then on.
    const moved = [links[0]!, { ...links[1]!, link: 'can2', couldBeOn: ['can0', 'can2', 'can3'] }]
    expect(ruleOut(moved, first.matching, ports, 'can2')).toEqual({
      matching: { edits: { left: 'can0', right: 'can3' }, said: ['left', 'right'], ruledOut: ['can1', 'can2'] },
      next: null,
    })
  })
})

describe('the motors an interface is short of', () => {
  it('counts only motors the workcell’s arm on it has, so not a gripper that is external', () => {
    const port = {
      identified: { candidates: [{ variant: 'openyam/v2', family: 'openyam', missing: ['J3', 'J7'] }] },
    } as unknown as Schemas['SurveyedInterface']
    const joints = [{ motor: 'J1' }, { motor: 'J3' }]
    const driven = { description: { joints, gripper: { joint: { motor: 'J7' } } } } as unknown as ArmWire
    const external = { description: { joints, gripper: { external: {} } } } as unknown as ArmWire
    expect([missingMotors(port, driven), missingMotors(port, external), missingMotors(port, undefined)]).toEqual([
      2, 1, 2,
    ])
  })
})
