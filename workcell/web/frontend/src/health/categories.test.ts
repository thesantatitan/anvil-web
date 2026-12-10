import { describe, expect, it } from 'vitest'

import type { RobotStatus, Schemas } from '@/api/client'
import type { StateData } from '@/api/stream'
import { modeOf, type WorkcellWire } from '@/api/workcell'
import { episodeNow, type Glance } from '@/pages/control/glance'

import { NO_HISTORY } from './cameraHistory'
import { NO_TRAFFIC } from './canTraffic'
import { CARD_LOST_DETAIL, categoriesOf, type CategoryId, type HealthInput } from './categories'
import { tilesOf } from './tiles'

const episode = (index: number) => ({
  session: 'cups',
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
const camera = (
  achieved_fps: number | null,
  frames_dropped = 0,
  error: string | null = null
): Schemas['CameraStatus'] => ({
  name: 'chest_cam',
  role: 'scene',
  link: null,
  device: null,
  serial: null,
  width_px: 320,
  height_px: 240,
  fps: 30,
  lens: 'standard',
  achieved_fps,
  frames: 9000,
  frames_dropped,
  opening: false,
  error,
  usb_link: 'unknown',
  dead_usb_controller: null,
})

function glance(changes: Partial<Glance>): Glance {
  return {
    robot: undefined,
    state: undefined,
    recording: undefined,
    driver: null,
    cameras: [],
    shares: undefined,
    sessions: {
      sessions: [],
      episodes: [episode(1), episode(2)],
      pinned: { name: 'cups', task: null, operator: null, episodes: 2, modified_at: '', pinned: true },
      error: null,
      reload: () => undefined,
    },
    saved: null,
    motors: [],
    health: new Map(),
    hardware: {
      report: undefined,
      readAt: undefined,
      error: null,
      scanning: false,
      scan: async () => undefined,
      live: false,
    },
    canCard: undefined,
    canTraffic: NO_TRAFFIC,
    cameraHistory: NO_HISTORY,
    sim: undefined,
    headset: null,
    mode: changes.saved ? modeOf(changes.saved) : null,
    ...changes,
  }
}

const up = {
  phase: 'up',
  homed: true,
  sim: false,
  rate_hz: 500,
  achieved_hz: 499,
  faults: [],
} as unknown as RobotStatus

function arm(name: string, role: 'follower' | 'leader') {
  return { name, bus: 'follower_l', role, side: null, description: { family: 'openyam', version: 1, joints: [] } }
}

// As much of a workcell as the categories read.
const workcell = (cameras: unknown[], leaders = false) =>
  ({
    robot: { arms: [arm('arm', 'follower'), ...(leaders ? [arm('leader', 'leader')] : [])] },
    cameras,
  }) as unknown as WorkcellWire

function judged(changes: Partial<Glance>, input: Partial<HealthInput> = {}) {
  const all = categoriesOf({
    glance: glance(changes),
    canDrops: null,
    canDropsRising: false,
    camerasDropping: [],
    disconnected: false,
    lostPct: 5,
    ...input,
  })
  return (id: CategoryId) => all.find((category) => category.id === id)
}

describe('the health categories', () => {
  it('never call the episode being recorded saved', () => {
    const recording = {
      recording: true,
      starting: false,
      path: '/data/cups/0002.mcap',
      session: 'cups',
      started_at: '2026-10-02T10:00:00Z',
      elapsed_s: 1,
      error: null,
      can_good_pct: null,
      frames_good_pct: null,
    }
    expect(episodeNow(glance({ recording }))).toEqual({ episode: 2, last: 1 })
  })

  it('warn of a slow camera, one that stopped or one dropping frames now, and call none open closed and one opening neither', () => {
    const cameraConfig = { name: 'chest_cam', device: '/dev/video0', mode: { width_px: 320, height_px: 240, fps: 30 } }
    const saved = workcell([cameraConfig])
    expect(judged({ robot: up, saved, cameras: [camera(29)] })('cameras')?.tone).toBe('good')
    // Lenient: a quarter under its rate is still not slow.
    expect(judged({ robot: up, saved, cameras: [camera(25)] })('cameras')?.tone).toBe('good')
    expect(judged({ robot: up, saved, cameras: [camera(20)] })('cameras')?.tone).toBe('warn')
    const dropping = judged(
      { robot: up, saved, cameras: [camera(29, 4)] },
      { camerasDropping: ['chest_cam'] }
    )('cameras')
    expect([dropping?.tone, dropping?.problems[0]?.text]).toEqual(['warn', 'chest_cam is dropping frames'])
    expect(judged({ robot: up, saved, cameras: [] })('cameras')?.tone).toBe('neutral')
    const stopped = judged({ robot: up, saved, cameras: [camera(0, 0, 'chest_cam: stopped delivering')] })('cameras')
    expect([stopped?.tone, stopped?.value]).toEqual(['bad', '0/1'])
    // The backend retries one that is out, closing and opening it: still the one problem, not one for each way.
    const waist = { ...cameraConfig, name: 'waist_cam' }
    const closed = judged({ robot: up, saved: workcell([cameraConfig, waist]), cameras: [camera(29)] })('cameras')
    expect(closed?.problems.map((problem) => problem.text)).toEqual(['waist_cam: no video'])
    expect(stopped?.problems.map((problem) => problem.key)).toEqual(['cameras:out'])
    // One short of its rate for a whole session is said by its tile alone: no notice, no banner.
    const slow = judged({ robot: up, saved, cameras: [camera(20)] })('cameras')
    expect(slow?.problems.map((problem) => problem.surface)).toEqual(['card'])
    const none = judged({ robot: up, saved: workcell([cameraConfig, waist]), cameras: [] })('cameras')
    expect(none?.value).toBe('Closed')
    const bothOut = judged({ robot: up, saved: workcell([cameraConfig, waist]), cameras: [camera(0, 0, 'gone')] })(
      'cameras'
    )
    expect(bothOut?.problems.map((problem) => problem.text)).toEqual(['Both cameras: no video'])
    // One the backend is opening again, as the sim's world it watches is replaced, is not out.
    const opening = judged({ robot: up, saved, cameras: [{ ...camera(null), opening: true }] })('cameras')
    expect([opening?.tone, opening?.value, opening?.problems]).toEqual(['neutral', 'Opening…', []])
    // One streaming at USB 2 that links at USB 3 is said once, in the bell; one out says it in its own error.
    const usb2 = { ...camera(15), usb_link: 'usb2_fallback' as const }
    const atUsb2 = judged({ robot: up, saved, cameras: [usb2] })('cameras')
    expect(atUsb2?.problems.map(({ text, surface }) => [text, surface])).toContainEqual([
      'chest_cam came up at USB 2, not USB 3',
      'notice',
    ])
    const usb2Out = judged({ robot: up, saved, cameras: [{ ...usb2, error: 'refused 30 fps' }] })('cameras')
    expect(usb2Out?.problems.map((problem) => problem.key)).toEqual(['cameras:out'])
  })

  it('turn CAN red on a PCIe CAN card off the bus, robot up or down, said in the page’s words', () => {
    const lost =
      'The CAN card at 0000:03:00.0 has dropped off the PCIe bus: its config space reads all ones. Nothing restores CAN but a reboot of the robot’s computer.'
    const down = judged({ canCard: { address: '0000:03:00.0', lost } })('can')
    expect([down?.tone, down?.value]).toEqual(['bad', 'Lost'])
    expect(down?.problems.map((problem) => problem.detail)).toEqual([CARD_LOST_DETAIL])
    const answering = judged({ robot: up, canCard: { address: '0000:03:00.0', lost: null } })('can')
    expect([answering?.tone, answering?.problems]).toEqual(['good', []])
  })

  it('warn on Control of each check the robot started despite with strict start off', () => {
    const despite = { ...up, started_despite: ['left gripper: J8 (slave 0x08) did not answer'] } as RobotStatus
    const control = judged({ robot: despite })('control')
    expect(control?.tone).toBe('warn')
    expect(control?.problems.map((problem) => problem.detail)).toEqual(['left gripper: J8 (slave 0x08) did not answer'])
  })

  it('raise a notice while motor protection cannot judge a motor, but not for one that does not answer', () => {
    const why = 'left joint_2: its drive has not said the temperature its windings cut out at'
    const unwatched = [{ actuator: 1, arm: 'left', joint: 'joint_2', why: 'winding_cutoff_unknown' }]
    const blind = { ...up, protection: { unwatched, unwatched_why: why } } as RobotStatus
    const control = judged({ robot: blind })('control')
    expect(control?.tone).toBe('bad')
    expect(control?.problems.map((problem) => [problem.key, problem.surface])).toEqual([
      ['control:protection-unwatched', 'notice'],
    ])
    expect(control?.problems[0]?.detail).toContain(why)
    // Its silence is the motors' fault, which a banner says: not being watched follows from it, and is not said again.
    const faults = [{ actuator: 1, arm: 'left', joint: 'joint_2', status: 'CommunicationLoss' }]
    expect(judged({ robot: { ...blind, faults } })('control')?.problems).toEqual([])
  })

  it('turn motors red on a drive fault or a hot one, saying motors alike in one line', () => {
    const state = {
      status_names: ['Enabled', 'Overcurrent', 'Overcurrent'],
      status_faults: [false, true, true],
      temp_mos_c: [95, 40, 40],
      temp_rotor_c: [40, 40, 40],
    } as unknown as StateData
    const motors = [
      { actuator: 0, arm: 'arm', joint: 'joint_1' },
      { actuator: 1, arm: 'arm', joint: 'joint_2' },
      { actuator: 2, arm: 'arm', joint: 'joint_3' },
    ]
    const health = new Map([
      [0, 'ok' as const],
      [1, 'fault' as const],
      [2, 'fault' as const],
    ])
    const category = judged({ robot: up, saved: workcell([]), state, motors, health })('motors')
    expect(category?.tone).toBe('bad')
    expect(category?.problems.map((problem) => [problem.surface, problem.text])).toEqual([
      ['banner', '2 motors: Overcurrent'],
      ['notice', 'Arm J1 is hot: 95 °C'],
    ])
    expect(category?.problems[0]?.detail).toMatch(/^Arm J2, Arm J3\. Pushing harder than it can\./)
    const allOut = new Map(motors.map((motor) => [motor.actuator, 'fault' as const]))
    const everyOne = { ...state, status_names: ['Overcurrent', 'Overcurrent', 'Overcurrent'] } as StateData
    expect(
      judged({ robot: up, saved: workcell([]), state: everyOne, motors, health: allOut })('motors')?.problems.map(
        (problem) => problem.text
      )
    ).toEqual(['All 3 motors: Overcurrent'])
  })

  it('turn a drive with its torque off red while the robot is up, but not as it goes down', () => {
    const state = {
      status_names: ['Disabled'],
      status_faults: [false],
      temp_mos_c: [40],
      temp_rotor_c: [40],
    } as unknown as StateData
    const motors = [{ actuator: 0, arm: 'arm', joint: 'joint_1' }]
    const health = new Map([[0, 'disabled' as const]])
    const inputs = { saved: workcell([]), state, motors, health }
    expect(judged({ robot: up, ...inputs })('motors')?.problems.map((problem) => problem.text)).toEqual([
      'Arm J1: Torque off',
    ])
    const stopping = { ...up, phase: 'stopping' } as RobotStatus
    expect(judged({ robot: stopping, ...inputs })('motors')?.tone).toBe('good')
  })
})

describe('the header tiles', () => {
  const tilesWith = (changes: Partial<Glance>) => {
    const input = { glance: glance(changes), canDrops: null, canDropsRising: false, camerasDropping: [] }
    const tiles = tilesOf(input.glance, categoriesOf({ ...input, disconnected: false, lostPct: 5 }))
    return (id: string) => tiles.find((tile) => tile.id === id)
  }
  const shares = (window: 'episode' | '10s', can_good_pct: number | null) => ({
    window,
    can_good_pct,
    frames_good_pct: 99.6,
  })

  it('show the rates, red on frames lost past the bar over the window, or on a slow loop', () => {
    // The first motor was sent 500 frames over the last second and answered them all, the second 440 of its 500.
    const motors = [
      { actuator: 0, arm: 'arm', joint: 'joint_1' },
      { actuator: 1, arm: 'arm', joint: 'joint_2' },
    ]
    const canTraffic = { ...NO_TRAFFIC, rates: [{ sent: [499.6, 499.6], answered: [499.6, 440.2] }] }
    expect(tilesWith({ robot: up })('can')).toMatchObject({ value: '—', tone: 'good' })
    expect(tilesWith({ robot: up, motors, canTraffic })('can')).toMatchObject({ value: '500 440', tone: 'good' })
    expect(tilesWith({ robot: up, shares: shares('episode', 99.2) })('can')).toMatchObject({ tone: 'good' })
    expect(tilesWith({ robot: up, shares: shares('10s', 93.6) })('can')).toMatchObject({ tone: 'bad' })
    expect(judged({ robot: up, shares: shares('10s', 93.6) })('can')?.problems.map((problem) => problem.text)).toEqual([
      "Only 93.6% of the drives' CAN frames got through over the last 10 s",
    ])
    // The bar is the operator's: the same loss is within one set looser.
    expect(judged({ robot: up, shares: shares('10s', 93.6) }, { lostPct: 10 })('can')?.problems).toEqual([])
    const slow = { ...up, achieved_hz: 300 } as RobotStatus
    expect(tilesWith({ robot: slow })('can')).toMatchObject({ tone: 'bad' })
  })

  it('say what is off with the Quest in a word or two, red where it is slow to mend, and its batteries otherwise', () => {
    const quest = (left_pct: number | null, checks: [string, string, string][], connected = true) =>
      ({
        kind: 'quest',
        status: {
          batteries: { headset_pct: 81, left_pct, right_pct: 64 },
          headset: checks.map(([name, stage, outcome]) => ({ name, stage, outcome, message: '' })),
          connected,
          error: null,
        },
      }) as unknown as Glance['driver']
    const tile = (driver: Glance['driver']) => tilesWith({ saved: workcell([]), driver })('quest')
    expect(tilesWith({ saved: workcell([]) })('quest')).toMatchObject({ label: 'Quest', tone: 'neutral' })
    expect(tile(quest(null, []))).toMatchObject({ value: '81 – 64', tone: 'good' })
    expect(tile(quest(12, [['Controller batteries', 'Batteries', 'warned']]))).toMatchObject({
      value: 'Battery low',
      tone: 'bad',
    })
    expect(tile(quest(90, [['Quest awake', 'Running', 'failed']], false))).toMatchObject({
      value: 'Asleep',
      tone: 'warn',
    })
    // A check the page has no word for still says the headset is not ready.
    expect(tile(quest(90, [['Something new', 'Running', 'failed']], false))).toMatchObject({ value: 'Not ready' })
    // Before Activate attaches the driver, the headset is judged all the same.
    const unplugged = { name: 'Quest USB connected', stage: 'Connection', outcome: 'failed', message: '' }
    const headset = { status: { ready: false, checks: [unplugged], batteries: null }, error: null }
    expect(tilesWith({ saved: workcell([]), headset } as unknown as Partial<Glance>)('quest')).toMatchObject({
      value: 'Off or unplugged',
      tone: 'warn',
    })
    // The float in teleop's place says so, rather than that the Quest is not attached.
    const float = { kind: 'float', status: { floating: true, error: null } } as Glance['driver']
    expect(tile(float)).toMatchObject({ value: 'Floating', tone: 'warn' })
  })

  it('end on the Quest, the leader arms or the remote program, whichever drives the workcell', () => {
    expect(tilesWith({ saved: workcell([]) })('quest')).toBeDefined()
    expect(tilesWith({ saved: workcell([], true) })('quest')).toBeUndefined()
    expect(tilesWith({ saved: workcell([], true) })('leaders')).toMatchObject({ opens: 'leaders' })
    const remote = modeOf(workcell([]), { driver: 'remote', options: { controller: 'joint' } })
    expect(remote).toMatchObject({ control: null, policy: true })
    expect(tilesWith({ saved: workcell([]), mode: remote })('quest')).toBeUndefined()
    expect(tilesWith({ saved: workcell([]), mode: remote })('remote')).toBeDefined()
  })
})
