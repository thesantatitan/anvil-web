import { useCallback, useEffect, useState } from 'react'

import { useAction } from '@/lib/useAction'

import { call, client, type RobotStatus, type Schemas } from './client'
import { summarize } from './findings'
import type { Motor } from './motors'
import { stream, useEvents, type StreamEvent } from './stream'
import { CONTROLS, drivesOf, modeOf, savedWorkcell, type Drives } from './workcell'

/** One arm as the Quest driver reports it, after `anvil_web.drivers.quest.Quest.status`. */
export interface QuestArm {
  name: string
  state: 'idle' | 'anchoring' | 'driving' | 'reclutch' | null
  hand: 'left' | 'right' | null
}

/** A pose in the headset's stage frame: +y up off the floor, -z forward, meters; the orientation is `[x, y, z, w]`. */
export interface QuestPose {
  position: number[]
  orientation: number[]
}

/** Where the operator's headset and controllers stand, as the Quest driver last read them. */
export interface QuestOperator {
  /** `null` from a streamer older than 1.3.0, which sends no head pose. */
  head: { pose: QuestPose; tracked: boolean } | null
  left: { pose: QuestPose; tracked: boolean }
  right: { pose: QuestPose; tracked: boolean }
}

/** The `driver` topic while the Quest driver is attached. */
export interface QuestStatus {
  headset: Schemas['QuestCheckStatus'][]
  batteries: Schemas['QuestBatteries']
  about: Schemas['QuestAbout']
  /** The streamer's protocol, 1 before 1.3.0; `null` before a frame. */
  protocol: number | null
  /** `null` before a frame. */
  operator: QuestOperator | null
  left_tracked: boolean | null
  right_tracked: boolean | null
  ready: boolean
  connected: boolean
  frame_hz: number | null
  arms: QuestArm[]
  paused: boolean
  error: string | null
}

/** The `driver` topic while the leader-follower driver is attached, after `LeaderFollower.status`. */
export interface LeaderFollowerStatus {
  /** Each follower, and the actuators of its own leader it holds for: their drives silent, or not enabled. */
  followers: { name: string; lag_rad: number | null; holding: { unmeasured: number[]; undriven: number[] } }[]
}

/** Each follower holding for its leader, by its label, with what of its leader is out. */
function holdingFollowers(
  status: LeaderFollowerStatus,
  motors: Motor[],
  armName: (arm: string) => string
): { label: string; findings: Parameters<typeof summarize>[0]; arms: boolean }[] {
  const out = (actuators: number[], detail: string) =>
    actuators.flatMap((actuator) => {
      const motor = motors.find((candidate) => candidate.actuator === actuator)
      return motor === undefined
        ? []
        : [{ subject: `${armName(motor.arm)} ${motor.joint}`, detail, arm: armName(motor.arm), joint: motor.joint }]
    })
  return status.followers.flatMap(({ name, holding }) => {
    const findings = [...out(holding.unmeasured, 'not answering'), ...out(holding.undriven, 'not enabled')]
    if (findings.length === 0) return []
    return [{ label: armName(name), findings, arms: findings.some((finding) => finding.joint !== 'gripper') }]
  })
}

/** "the left follower", or "the left and right followers", from each follower's label. */
function theFollowers(labels: string[]): string {
  if (labels.length === 1) return `the ${labels[0]}`
  const sides = labels.map((label) => label.replace(/ follower$/, ''))
  return `the ${sides.slice(0, -1).join(', ')} and ${sides[sides.length - 1]} followers`
}

const capitalized = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

/**
 * Why followers hold, in a sentence naming them, or `null` while none does. A leader joint out holds only the
 * follower copying that leader; a handle out holds only its follower's gripper, and says so.
 */
export function holdingText(
  status: LeaderFollowerStatus,
  motors: Motor[],
  armName: (arm: string) => string
): string | null {
  const holding = holdingFollowers(status, motors, armName)
  if (holding.length === 0) return null
  const arms = holding.filter((follower) => follower.arms)
  const named = arms.length > 0 ? arms : holding
  const who = capitalized(theFollowers(named.map((follower) => follower.label)))
  const one = named.length === 1
  const [what, part] =
    arms.length > 0
      ? [
          `${who} ${one ? 'is' : 'are'} holding still because ${one ? 'its leader joint is' : 'their leader joints are'} out`,
          'leader',
        ]
      : [
          `${who}${one ? "'s gripper is" : "' grippers are"} holding still because ${one ? 'its leader handle is' : 'their leader handles are'} out`,
          'handle',
        ]
  const findings = holding.flatMap((follower) => follower.findings)
  const check = one ? `that ${part}'s power and cable` : `those ${part}s' power and cables`
  return `${what}. ${summarize(findings).join('; ')}. Check ${check}, then Deactivate and Activate.`
}

/**
 * While engaged, which followers hold still for a leader joint and that the rest mirror, or `null` while every one
 * mirrors. A handle out holds no arm, so it is not said here.
 */
export function engagedHoldingText(
  status: LeaderFollowerStatus,
  motors: Motor[],
  armName: (arm: string) => string
): string | null {
  const labels = holdingFollowers(status, motors, armName)
    .filter((follower) => follower.arms)
    .map((follower) => follower.label)
  if (labels.length === 0) return null
  const one = labels.length === 1
  const held = `Engaged, but ${theFollowers(labels)} ${one ? 'holds' : 'hold'} still until ${one ? "its leader's" : "their leaders'"} joints answer`
  const others = status.followers.length - labels.length
  if (others === 0) return `${held}.`
  return `${held}; ${others === 1 ? 'the other mirrors its leader' : 'the others mirror their leaders'}.`
}

/** One arm as the keyboard driver reports it, after `anvil_web.drivers.keyboard.Keyboard.status`. */
export interface KeyboardArm {
  name: string
  /** Where the gripper is aimed, world frame, meters; `null` before the first poll. */
  target_m: number[] | null
  grip_m: number | null
  /** Where a click sent it, until it gets there or gives up. */
  goal_m: number[] | null
  /** The target is waiting for the arm: at the edge of its reach, or against a joint's limit. */
  blocked: boolean
  speed_mps: number
}

/** The `driver` topic while the keyboard driver is attached. */
export interface KeyboardStatus {
  driven: string | null
  arms: KeyboardArm[]
  paused: boolean
  error: string | null
}

/** The `driver` topic while an episode replays on the robot, after `EpisodeReplay.status`. */
export interface EpisodeReplayStatus {
  session: string
  index: number
  mode: Schemas['ReplayMode']
  speed: number
  /** Where along its timeline the replay is: `interrupted` once a motion moved the arms under it. */
  phase: 'approaching' | 'playing' | 'holding' | 'interrupted' | null
  episode_s: number | null
  duration_s: number
  paused: boolean
  error: string | null
}

/** The `driver` topic's data, told apart by the fields each driver reports. */
export type DriverStatus =
  | { kind: 'quest'; status: QuestStatus }
  | { kind: 'leader_follower'; status: LeaderFollowerStatus }
  | { kind: 'episode_replay'; status: EpisodeReplayStatus }
  | { kind: 'keyboard'; status: KeyboardStatus }
  | { kind: 'float'; status: FloatStatus }

/** The float driver's status: whether the arms float now, rather than paused under a motion. */
export interface FloatStatus {
  floating: boolean
  error: string | null
}

export function driverStatusOf(data: Record<string, unknown> | null | undefined): DriverStatus | null {
  if (data === null || data === undefined) return null
  if ('followers' in data) return { kind: 'leader_follower', status: data as unknown as LeaderFollowerStatus }
  if ('duration_s' in data) return { kind: 'episode_replay', status: data as unknown as EpisodeReplayStatus }
  if ('driven' in data) return { kind: 'keyboard', status: data as unknown as KeyboardStatus }
  if ('floating' in data) return { kind: 'float', status: data as unknown as FloatStatus }
  return { kind: 'quest', status: data as unknown as QuestStatus }
}

// What each Quest button is called on the page, by the name the SDK's QUEST_BUTTONS gives it.
const BUTTON_LABELS: Record<string, string> = {
  left_x: 'X',
  left_y: 'Y',
  left_menu: 'Menu',
  left_thumbstick: 'L stick',
  right_a: 'A',
  right_b: 'B',
  right_thumbstick: 'R stick',
}

export function buttonLabel(button: string): string {
  return BUTTON_LABELS[button] ?? button
}

/**
 * A binding table's entry split into its action and, after a colon, the argument it carries: `recenter:left`,
 * `scale:1.25`, `annotate:2`, `axis_lock_on:both`, `record_stop:success`.
 */
export function parseBinding(binding: string): { verb: string; argument: string | null } {
  const colon = binding.indexOf(':')
  return colon < 0
    ? { verb: binding, argument: null }
    : { verb: binding.slice(0, colon), argument: binding.slice(colon + 1) }
}

/**
 * The argument an action is bound with when it is picked for `button`: its own hand, for a recenter or a controller
 * switched on or off, the gripper frame, one step up the reach, twice the hand's reach, and its own hand's arm to lock
 * or unlock. A recording stop carries none: unlabeled.
 */
export function defaultArgument(verb: string, button: string): string | null {
  const hand = button.startsWith('right') ? 'right' : 'left'
  if (verb === 'recenter' || verb === 'controller_on' || verb === 'controller_off' || verb === 'toggle_controller')
    return hand
  if (verb === 'set_motion_frame') return 'gripper'
  if (verb === 'scale') return '1.25'
  if (verb === 'set_scale') return '2'
  if (verb === 'axis_lock_on' || verb === 'axis_lock_off' || verb === 'toggle_axis_lock') return hand
  return null
}

/** The axes a lock may let through, in the order the SDK spells them: translations along, then turns about. */
export const LOCK_AXES = ['x', 'y', 'z', 'rx', 'ry', 'rz'] as const
export type LockAxis = (typeof LOCK_AXES)[number]
export type LockFrame = 'gripper' | 'world'
export type LockedArms = 'left' | 'right' | 'both'

/** The axes an arm may still move along, and the frame they are the axes of. */
export interface AxisLock {
  frame: LockFrame
  axes: LockAxis[]
}

/** An axis lock as the SDK spells it, `gripper:z` or `world:x,y,rz`; the axes in their own order. */
export function axisLockName(lock: AxisLock): string {
  return `${lock.frame}:${LOCK_AXES.filter((axis) => lock.axes.includes(axis)).join(',')}`
}

/** The lock `axisLockName` spells. The SDK refuses a spelling it cannot read, so this one takes what it is given. */
export function parseAxisLock(name: string): AxisLock {
  const [frame = 'gripper', axes = ''] = name.split(':')
  return {
    frame: frame as LockFrame,
    axes: axes.split(',').filter((axis): axis is LockAxis => (LOCK_AXES as readonly string[]).includes(axis)),
  }
}

/** The episode a recording's path is, `.../<session>/0007.mcap` → 7; `null` for none. */
export function episodeOfPath(path: string | null | undefined): number | null {
  const match = path?.match(/(\d+)\.mcap$/)
  return match ? Number(match[1]) : null
}

/** Every episode of `episodes` but the one `recording` is writing, which is not finished. */
export function savedEpisodes(
  episodes: Schemas['Episode'][],
  recording: Schemas['RecordingStatus'] | undefined
): Schemas['Episode'][] {
  if (recording?.recording !== true) return episodes
  const writing = episodeOfPath(recording.path)
  return episodes.filter((episode) => !(episode.session === recording.session && episode.index === writing))
}

/** The episode a session records next: the one after its highest, as the recorder numbers them, from 1. */
export function nextEpisode(episodes: Schemas['Episode'][], session: string): number {
  return Math.max(0, ...episodes.filter((episode) => episode.session === session).map((episode) => episode.index)) + 1
}

/** Where the box serves the MCAP of episode `index` of `session`, from the page's own origin. */
export function episodeMcapPath(session: string, index: number): string {
  return `/api/v1/episodes/${encodeURIComponent(session)}/${index}.mcap`
}

export function episodeLabel(index: number): string {
  return `#${String(index).padStart(4, '0')}`
}

/** What every list of sessions says while there is none. */
export const NO_SESSIONS = 'No sessions yet: recording makes one.'

export function episodesText(count: number): string {
  return `${count} ${count === 1 ? 'episode' : 'episodes'}`
}

/** An episode's size on disk as an operator reads it, in decimal units as the backend's events say them. */
export function sizeText(bytes: number): string {
  if (bytes >= 1e9) return `${(bytes / 1e9).toFixed(1)} GB`
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1e3))} KB`
}

/** The states `storedLabel` names. */
export type Stored = 'Saved' | 'Queued' | 'Compressing' | 'Compressed'

/** Where an episode's camera video stands: as recorded, waiting to be compressed, being compressed, or compressed. */
export function storedLabel(episode: Schemas['Episode']): Stored {
  if (episode.compressing) return 'Compressing'
  if (episode.compressed) return 'Compressed'
  return episode.queued ? 'Queued' : 'Saved'
}

/** The steps Activate takes, in order, and the one Restart takes first. */
export type StepId = 'down' | 'up' | 'home' | 'driver'

/** What each step is called while it runs. */
export const STEP_LABELS: Record<StepId, string> = {
  down: 'Deactivating…',
  up: 'Activating…',
  home: 'Homing…',
  driver: 'Getting ready…',
}

export type StepState = 'todo' | 'running' | 'done' | 'failed'

/** A step as it went: what it found when done, and why it was refused when failed. */
export interface Step {
  state: StepState
  detail: string | null
  error?: unknown
}

// A step waiting on the robot asks after it at each phase event, and this often without one, in case the stream is
// away; and how long it waits: a homing run has the backend's 30 s.
const POLL_MS = 1000
const SETTLE_TIMEOUT_MS = 60_000

/**
 * Resolves at the robot's next phase change, or after `ms` without one. Asked for before reading the robot, so a change
 * while the read is under way is not missed.
 */
function nextPhase(ms: number): Promise<void> {
  return new Promise((done) => {
    const finish = () => {
      clearTimeout(timer)
      stop()
      done()
    }
    const timer = setTimeout(finish, ms)
    const stop = stream.onEvent((event) => {
      if (event.kind === 'phase') finish()
    })
  })
}

/** The robot once `done` says it is, failing on a fault or once it has waited too long. */
export async function robotWhen(done: (robot: RobotStatus) => boolean, what: string): Promise<RobotStatus> {
  const deadline = Date.now() + SETTLE_TIMEOUT_MS
  for (;;) {
    const changed = nextPhase(POLL_MS)
    const robot = await call(client.GET('/api/v1/robot'))
    if (done(robot)) return robot
    if (robot.phase === 'failed' || robot.phase === 'estopped') throw new Error(robot.error ?? 'the robot stopped')
    if (Date.now() > deadline)
      throw new Error(`the robot is still ${robot.phase} after ${SETTLE_TIMEOUT_MS / 1000} s ${what}`)
    await changed
  }
}

const settled = (robot: RobotStatus) =>
  robot.phase === 'up' || robot.phase === 'down' || robot.phase === 'estopped' || robot.phase === 'failed'

/** A control as the page names it, e.g. Quest teleop of `quest`; the backend's own name for one the page has no word for. */
function controlName(name: string): string {
  return CONTROLS.find((control) => control.id === name)?.label ?? name
}

/** The mode's driver as the attached one makes it, so the page follows what drives the arms rather than what was
 * chosen for next time; `null` for a driver that is no mode's, a replay or float, or none. */
export function attachedPreference(
  driver: DriverStatus | null
): { driver: string; options: Record<string, unknown> } | null {
  if (driver?.kind === 'quest' || driver?.kind === 'keyboard') return { driver: driver.kind, options: {} }
  return null
}

/** A driver by name, with the options it is attached with. */
interface DriverChoice {
  name: string
  options: Record<string, unknown>
}

/** Who drives in the mode, and its teleop driver: the one the operator chose in Change mode, else the one the saved
 *  workcell's arms mean; `null` where the policy alone drives. */
async function modeDrivers(): Promise<{ drives: Drives; teleop: DriverChoice | null }> {
  const preferences = await call(client.GET('/api/v1/preferences'))
  const drives = drivesOf(preferences)
  if (drives === 'policy') return { drives, teleop: null }
  if (preferences.driver) return { drives, teleop: { name: preferences.driver, options: preferences.options ?? {} } }
  const saved = await savedWorkcell()
  if (saved === null) throw new Error('no workcell is saved; choose one first, in Robot & control')
  // A workcell's own mode, with no preference, is teleop's.
  return { drives, teleop: { name: modeOf(saved).control ?? 'quest', options: {} } }
}

/** The attached driver's name, `null` with none. */
async function attachedDriver(): Promise<string | null> {
  return (await call(client.GET('/api/v1/driver'))).name ?? null
}

type OnStep = (id: StepId, step: Step) => void

async function runSteps(steps: [StepId, () => Promise<string>][], onStep: OnStep): Promise<boolean> {
  for (const [id, run] of steps) {
    onStep(id, { state: 'running', detail: null })
    try {
      const detail = await run()
      // Done once the stream says so too, else the page shows the step's state from before it between the two.
      await stream.flush()
      onStep(id, { state: 'done', detail })
    } catch (error) {
      onStep(id, { state: 'failed', detail: null, error })
      return false
    }
  }
  return true
}

/**
 * Activate: the robot up, at the home pose and the driver attached, stopping at the first step refused. A step done
 * already is skipped, but the home: an active robot goes back to its home pose. Nothing moves before the home. A refusal
 * after this run brought the robot up brings it back down the safe way, so it is as it was; one brought up by another
 * page is left to it, and a fault stays, since going down from one turns the torque off where the arms stand.
 */
export async function activate(onStep: OnStep): Promise<boolean> {
  let broughtUp = false
  const watched: OnStep = (id, step) => {
    if (id === 'up' && step.state === 'done' && step.detail !== ALREADY_ACTIVE) broughtUp = true
    onStep(id, step)
  }
  if (await runSteps(ACTIVATE_STEPS, watched)) return true
  if (broughtUp) await runSteps([['down', bringBackDown]], onStep)
  return false
}

async function bringBackDown(): Promise<string> {
  const robot = await call(client.GET('/api/v1/robot'))
  if (robot.phase !== 'up') return `left ${robot.phase}`
  return bringDown()
}

/**
 * Restart: the robot brought down the safe way, back to rest and the torque off, then activated again. After a fault
 * the backend turns the torque off where the arms stand, with no dehome.
 */
export function restart(onStep: OnStep): Promise<boolean> {
  return runSteps([['down', bringDown], ...ACTIVATE_STEPS], onStep)
}

// A dehome before the drives go off takes seconds at the loop's pace; a ceiling, polled.
const DOWN_TIMEOUT_MS = 120_000

async function bringDown(): Promise<string> {
  const robot = await call(client.GET('/api/v1/robot'))
  if (robot.phase === 'down') return 'already inactive'
  await call(client.DELETE('/api/v1/robot', { body: { dehome: true } }))
  const deadline = Date.now() + DOWN_TIMEOUT_MS
  for (;;) {
    const changed = nextPhase(POLL_MS)
    const status = await call(client.GET('/api/v1/robot'))
    if (status.phase === 'down') return robot.homed ? 'back at rest, torque off' : 'torque off'
    // A stop a lost interface cut short fails, and stays failed until the next Deactivate.
    if (status.phase === 'failed') throw new Error(status.error ?? 'the robot failed going down')
    if (Date.now() > deadline) {
      throw new Error(
        `the robot is still ${status.phase} after ${DOWN_TIMEOUT_MS / 1000} s; it was not brought up again`
      )
    }
    await changed
  }
}

// What the up step says of a robot up already, by this page or another.
const ALREADY_ACTIVE = 'already active'

const ACTIVATE_STEPS: [StepId, () => Promise<string>][] = [
  [
    'up',
    async () => {
      let robot = await robotWhen(settled, 'to settle')
      if (robot.phase === 'failed') {
        throw new Error('the robot is stopped on a fault: Deactivate it, then Activate again')
      }
      if (robot.phase === 'estopped') throw new Error('the robot is e-stopped: Release it, then Activate again')
      if (robot.phase === 'up') return ALREADY_ACTIVE
      robot = await call(client.POST('/api/v1/robot'))
      if (robot.sim) return 'active, in the sim'
      // With strict start off it comes up without what did not answer, which is not torque on.
      return robot.started_despite.length === 0
        ? 'active · torque on'
        : `active without: ${robot.started_despite.join('; ')}`
    },
  ],
  [
    'home',
    async () => {
      const robot = await robotWhen(settled, 'to settle')
      // A driver that is not the mode's, a replay or the float left on, lets go first, or it takes the arms back after.
      const [{ teleop }, attached] = await Promise.all([modeDrivers(), attachedDriver()])
      if (attached !== null && attached !== teleop?.name) await call(client.DELETE('/api/v1/driver'))
      // Homed already, the arms go straight back to the home pose rather than through the homing run.
      await call(robot.homed ? client.POST('/api/v1/robot/rehome') : client.POST('/api/v1/robot/home'))
      // Settled rather than homed: a run the collision stop held short leaves the robot up and not homed.
      const homed = await robotWhen(settled, 'homing')
      if (homed.phase !== 'up') {
        throw new Error(
          homed.error ??
            (homed.phase === 'estopped'
              ? 'the e-stop stopped the homing run; Release, then Activate again'
              : `the robot is ${homed.phase}`)
        )
      }
      if (!homed.homed) {
        throw new Error(
          'the homing run stopped short of the home pose on a collision hold (Robot › Error log says where); move the arms clear, then Activate again'
        )
      }
      return robot.homed ? 'back at the home pose' : 'homed'
    },
  ],
  [
    'driver',
    async () => {
      // The policy drives once homed, alone or with teleop attached to take over from it.
      const { drives, teleop } = await modeDrivers()
      const attached = teleop === null ? null : await attachTeleop(teleop)
      if (drives === 'teleop') return attached ?? ''
      await call(client.PUT('/api/v1/driving', { body: { by: 'policy' } }))
      return attached === null ? 'the policy drives' : `${attached}; the policy drives`
    },
  ],
]

/** The mode's teleop driver attached, unless it is already or the policy alone drives, saying which; `null` with no
 * teleop to attach. */
export async function attachModeTeleop(): Promise<string | null> {
  const { teleop } = await modeDrivers()
  return teleop === null ? null : attachTeleop(teleop)
}

/** The mode's teleop driver attached, unless it is already, saying which. */
async function attachTeleop(teleop: DriverChoice): Promise<string> {
  if ((await attachedDriver()) === teleop.name) return `${controlName(teleop.name)} already on`
  await call(client.PUT('/api/v1/driver', { body: teleop }))
  return `${controlName(teleop.name)} on`
}

/** Which Quest controllers may drive, and a way to set them. Read again whenever anything switches one, a glove or a
 *  headset button say. `enabled` is `null` until read. */
export function useQuestEnabled() {
  const [enabled, setEnabled] = useState<Schemas['QuestEnabled'] | null>(null)
  const action = useAction()
  const reload = useCallback(() => {
    call(client.GET('/api/v1/quest/enabled')).then(setEnabled, () => setEnabled(null))
  }, [])
  useEffect(reload, [reload])
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings' || event.kind === 'headset') reload()
      },
      [reload]
    )
  )
  const put = (next: Schemas['QuestEnabled']) =>
    void action.run('enabled', async () => setEnabled(await call(client.PUT('/api/v1/quest/enabled', { body: next }))))
  return { enabled, put, action }
}
