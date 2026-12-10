import { USB2_FALLBACK_TEXT } from '@/api/cameras'
import { errorText, type Schemas } from '@/api/client'
import { statusAdvice, statusLabel } from '@/api/motors'
import { PHASE_LABELS } from '@/api/phases'
import { ACTIONS, stops } from '@/api/protection'
import { episodeLabel } from '@/api/teleop'
import type { CameraConfig } from '@/api/workcell'
import { camerasOf, episodeNow, jointLabel, loopSlow, type Glance } from '@/pages/control/glance'
import { armLabel } from '@/pages/robot-info/data'
import { sentence } from '@/lib/utils'

export type CategoryId = 'control' | 'can' | 'motors' | 'quest' | 'cameras' | 'episode'
/** What a details dialog opens on: a category, or the leader arms, which the motors' category covers. */
export type DetailsId = CategoryId | 'leaders'
export type HealthTone = 'good' | 'warn' | 'bad' | 'neutral'

/**
 * The one place a problem is said aloud, so that nothing is shouted from several at once. A `banner` across the command
 * center is for what stopped the robot or leaves it undrivable; a `notice` pops up once and then waits in the bell, for
 * what needs a look while the robot works; a `card` problem only colors its tile and waits in the tile's details, for
 * what can go on for a whole session, a camera short of its rate or a headset asleep.
 */
export type Surface = 'banner' | 'notice' | 'card'

/**
 * One thing off-nominal, as long as it lasts. `key` names its subject, never its wording, so a camera retried or a
 * check reworded is the same problem still; `text` says it in a line, and `detail`, where there is one, what to do
 * about it or the backend's own words.
 */
export interface Problem {
  key: string
  /** `bad` where the robot stopped, its hardware is at risk or a part of the workcell is out; `warn` for the rest. */
  tone: 'warn' | 'bad'
  text: string
  detail?: string
  surface: Surface
}

/** One tile of system health: what it says at a glance, and every problem behind its color. */
export interface Category {
  id: CategoryId
  label: string
  value: string
  tone: HealthTone
  problems: Problem[]
}

/** What the categories are judged from: the page's glance, and what only a run of readings shows. */
export interface HealthInput {
  glance: Glance
  /** Frames the arms' CAN links dropped since the robot came up; `null` without kernel counters, as in the sim. */
  canDrops: number | null
  /** Whether the CAN links dropped frames in the last few seconds. */
  canDropsRising: boolean
  /** The cameras that dropped frames in the last few seconds, by name. */
  camerasDropping: string[]
  /** Whether the page lost the box it was connected to. */
  disconnected: boolean
  /** The share of frames lost over the window past which the CAN and the cameras are called lossy, percent, as the
   * `health_lost_pct` preference has it; `undefined` until that is read, and nothing is called lossy. */
  lostPct: number | undefined
}

// A drive reporting a temperature fault is red whatever these say.
const HOT_C = 90
// Link states the kernel reports for a CAN controller: warning is still sending; the rest have stopped or will.
export const LINK_WARN = new Set(['ERROR-WARNING'])
export const LINK_BAD = new Set(['ERROR-PASSIVE', 'BUS-OFF', 'STOPPED'])

// Up to this many subjects of one problem are named in its detail; past it, the rest are counted.
const NAMED = 6

/** Every one of `count` `things`: both of two. */
function every(count: number, things: string): string {
  return count === 2 ? `Both ${things}` : `All ${count} ${things}`
}

/** `subjects` named, the first `NAMED` of them, the rest counted. */
function named(subjects: string[]): string {
  const rest = subjects.length - NAMED
  return subjects.slice(0, NAMED).join(', ') + (rest > 0 ? ` and ${rest} more` : '')
}

/** One problem said of several alike, as `one` says it of a single subject and `many` of a count of them. */
function together(
  problem: Omit<Problem, 'text' | 'detail'>,
  subjects: string[],
  one: (subject: string) => string,
  many: (count: number) => string,
  detail?: string
): Problem {
  return subjects.length === 1
    ? { ...problem, text: one(subjects[0]!), detail }
    : { ...problem, text: many(subjects.length), detail: detail ?? named(subjects) }
}

/** Each run of `items` alike under `kindOf`, in the order each kind first appears. */
function grouped<T>(items: T[], kindOf: (item: T) => string): [string, T[]][] {
  const kinds = new Map<string, T[]>()
  for (const item of items) kinds.set(kindOf(item), [...(kinds.get(kindOf(item)) ?? []), item])
  return [...kinds]
}

function worst(problems: Problem[], otherwise: HealthTone): HealthTone {
  if (problems.some((problem) => problem.tone === 'bad')) return 'bad'
  if (problems.length > 0) return 'warn'
  return otherwise
}

function live(glance: Glance): boolean {
  const phase = glance.robot?.phase
  return phase === 'up' || phase === 'homing' || phase === 'burning_in'
}

// What each action that stops the arms did, as its banner says it.
const PROTECTED: Record<string, string> = {
  hold: 'The arms were frozen where they were, as by the e-stop.',
  park: 'The arms were taken from what drove them and went back to their park pose.',
  disable: 'The arms went back to their park pose and the robot was deactivated.',
}

function control({ glance, disconnected }: HealthInput): Category {
  const { robot } = glance
  const problems: Problem[] = []
  if (disconnected) {
    problems.push({
      key: 'control:disconnected',
      tone: 'bad',
      text: 'Lost the connection to the robot’s computer',
      detail: 'Nothing on this page is live until it is back: the page keeps trying.',
      surface: 'banner',
    })
  }
  if (robot?.phase === 'estopped') {
    problems.push({
      key: 'control:fault',
      tone: 'bad',
      text: 'E-stop: the arms are frozen where they were, torque on',
      detail: 'Release hands the robot back holding there; then Return to home pose or Deactivate as usual.',
      surface: 'banner',
    })
  } else if (robot?.phase === 'failed') {
    problems.push({
      key: 'control:fault',
      tone: 'bad',
      text: 'The robot stopped on a fault: the drives hold their last command',
      detail: sentence(robot.error ?? 'the robot failed; Deactivate, then Activate again to recover'),
      surface: 'banner',
    })
  }
  const protection = robot?.protection
  const action = protection?.action ?? null
  if (action !== null) {
    const stopped = stops(action)
    problems.push({
      key: 'control:protection',
      tone: stopped ? 'bad' : 'warn',
      text: `Motor protection, ${ACTIONS.find((offered) => offered.value === action)?.label.toLowerCase()}: ${
        protection?.why ?? 'a motor is over one of its levels'
      }`,
      detail: stopped
        ? `${PROTECTED[action]} Nothing new can drive the arms until the motor is back under the level; the levels are under Settings › Safety.`
        : 'Take the load off it or let it rest: past its limit a drive lets go of its joint.',
      surface: stopped ? 'banner' : 'notice',
    })
  }
  // A motor that does not answer cannot be watched either: that is its fault, said once as the motors' own. Judged off
  // the robot's own faults, which come with its protection, so the two never disagree for a moment.
  const faulted = new Set((robot?.faults ?? []).map((fault) => fault.actuator))
  const unwatched = (protection?.unwatched ?? []).filter(
    (motor) => motor.why !== 'silent' && !faulted.has(motor.actuator)
  )
  if (unwatched.length > 0) {
    problems.push({
      key: 'control:protection-unwatched',
      tone: 'bad',
      text:
        unwatched.length === 1
          ? 'Motor protection is not watching a motor'
          : `Motor protection is not watching ${unwatched.length} motors`,
      detail: `No level protects ${protection?.unwatched_why ?? 'them'}. Until then nothing stops one overheating: its drive lets go of the joint at its limit and the arm drops.`,
      surface: 'notice',
    })
  }
  const despite = robot?.started_despite ?? []
  if (despite.length > 0) {
    problems.push({
      key: 'control:despite',
      tone: 'warn',
      text: despite.length === 1 ? 'Started despite a failed check' : `Started despite ${despite.length} failed checks`,
      detail: despite.join(' · '),
      surface: 'notice',
    })
  }
  const warned = robot?.started_with ?? []
  if (warned.length > 0) {
    problems.push({
      key: 'control:warned',
      tone: 'warn',
      text: warned.length === 1 ? 'Started with a warning' : `Started with ${warned.length} warnings`,
      detail: warned.join(' · '),
      surface: 'notice',
    })
  }
  const value = robot === undefined ? '—' : PHASE_LABELS[robot.phase]
  return {
    id: 'control',
    label: 'Control',
    value: disconnected ? 'No connection' : value,
    tone: worst(problems, robot?.phase === 'up' ? 'good' : 'neutral'),
    problems,
  }
}

/** What each window the shares are counted over is called in a sentence. */
export const WINDOW_TEXT: Record<Schemas['HealthWindow'], string> = {
  episode: 'in this episode',
  '10s': 'over the last 10 s',
  '60s': 'over the last 60 s',
}

/** How many frames got through, as a share over the window it is counted in, or why there is none yet: counted per
 * episode only while one records. */
export function pctText(shares: Glance['shares'], pct: number | null | undefined): string {
  const window = shares?.window ?? 'episode'
  if (pct !== null && pct !== undefined) return `${pct.toFixed(1)}% ${WINDOW_TEXT[window].replace(/^in /, '')}`
  return window === 'episode' ? 'Shown while recording' : 'Not measured yet'
}

/** More than `lostPct` of frames lost over the window the shares are counted over, as the `key` names it. */
function lossy(
  { glance, lostPct }: HealthInput,
  key: string,
  tone: Problem['tone'],
  pct: number | null | undefined,
  what: string
): Problem[] {
  const { shares } = glance
  if (shares === undefined || lostPct === undefined || pct === null || pct === undefined) return []
  if (pct >= 100 - lostPct) return []
  return [
    {
      key,
      tone,
      text: `Only ${pct.toFixed(1)}% of ${what} got through ${WINDOW_TEXT[shares.window]}`,
      surface: 'card',
    },
  ]
}

/** The key of the CAN card off the PCIe bus, whose banner offers Recover. */
export const CARD_LOST = 'can:card'
/** What the page tells an operator of the card off the bus; the backend's own account, the card's address and how it
 * was found lost, stays in the API and the diagnostics for support. */
export const CARD_LOST_TEXT = 'CAN communication lost'
export const CARD_LOST_DETAIL =
  'This is normal and can occasionally happen due to interactions between the system’s electronic components. The arms can’t be reached until it’s back. Recover fixes it: it stops any recording, and briefly puts the computer to sleep and wakes it.'

function can(input: HealthInput): Category {
  const { glance, canDrops, canDropsRising } = input
  // The sim has no CAN: no interfaces, and what a busy host does to the sim's answers is no robot's to show.
  const sim = glance.robot?.sim === true
  const links = sim ? [] : (glance.hardware.report?.links ?? [])
  const cardLost: Problem[] = glance.canCard?.lost
    ? [
        {
          key: CARD_LOST,
          tone: 'bad',
          text: CARD_LOST_TEXT,
          detail: CARD_LOST_DETAIL,
          surface: 'banner',
        },
      ]
    : []
  const lost = [
    ...cardLost,
    ...(sim ? [] : lossy(input, 'can:lossy', 'bad', glance.shares?.can_good_pct, "the drives' CAN frames")),
  ]
  if (!live(glance)) {
    const value = cardLost.length > 0 ? 'Lost' : '—'
    return { id: 'can', label: 'CAN', value, tone: worst(lost, 'neutral'), problems: lost }
  }
  const problems: Problem[] = [...lost]
  const off = links.flatMap((link) => {
    const kind =
      link.present === false
        ? 'unplugged'
        : link.replugged === true
          ? 'replugged'
          : link.state !== null && (LINK_BAD.has(link.state) || LINK_WARN.has(link.state))
            ? link.state
            : null
    if (kind === null) return []
    return [{ kind, where: `${link.arm ? armLabel(glance.saved, link.arm) : 'An arm'} (${link.interface})` }]
  })
  for (const [kind, alike] of grouped(off, (link) => link.kind)) {
    const where = alike.map((link) => link.where)
    const interfaces = (count: number) =>
      count === links.length ? every(count, 'CAN interfaces') : `${count} CAN interfaces`
    const key = `can:${kind}`
    if (kind === 'unplugged') {
      const plug = 'Plug it back in, then Deactivate and Activate.'
      problems.push(
        together(
          { key, tone: 'bad', surface: 'banner' },
          where,
          (one) => `${one}: CAN interface unplugged`,
          (count) => `${interfaces(count)} unplugged`,
          where.length === 1 ? plug : `${named(where)}. ${plug.replace('it', 'them')}`
        )
      )
    } else if (kind === 'replugged') {
      problems.push(
        together(
          { key, tone: 'bad', surface: 'banner' },
          where,
          (one) => `${one}: CAN interface replugged`,
          (count) => `${interfaces(count)} replugged`,
          `${where.length === 1 ? '' : `${named(where)}. `}Unplugged and plugged back in; Deactivate and Activate to drive again.`
        )
      )
    } else if (LINK_BAD.has(kind)) {
      problems.push(
        together(
          { key, tone: 'bad', surface: 'banner' },
          where,
          (one) => `${one}: CAN interface ${kind}`,
          (count) => `${count} CAN interfaces ${kind}`
        )
      )
    } else {
      problems.push(
        together(
          { key, tone: 'warn', surface: 'card' },
          where,
          (one) => `${one}: CAN interface erroring`,
          (count) => `${count} CAN interfaces erroring`
        )
      )
    }
  }
  const { robot } = glance
  if (robot && !sim && loopSlow(robot)) {
    problems.push({
      key: 'can:slow',
      tone: 'bad',
      text: `The control loop runs at ${Math.round(robot.achieved_hz ?? 0)} Hz of its ${robot.rate_hz} Hz`,
      surface: 'card',
    })
  }
  if (canDropsRising && !sim) {
    problems.push({
      key: 'can:drops',
      tone: 'warn',
      text: `CAN frames are being dropped: ${canDrops ?? 0} since Activate`,
      surface: 'card',
    })
  }
  // The worst link's state where one is off, else the drops since Activate.
  const offLink = links.find((link) => link.state !== null && (LINK_BAD.has(link.state) || LINK_WARN.has(link.state)))
  const lostLink = links.some((link) => link.present === false || link.replugged === true)
  return {
    id: 'can',
    label: 'CAN',
    value:
      cardLost.length > 0
        ? 'Lost'
        : lostLink
          ? 'Adapter lost'
          : (offLink?.state ?? (canDrops ? `${canDrops} drops` : 'OK')),
    tone: worst(problems, 'good'),
    problems,
  }
}

// What to do about drives that stopped replying, as their banner says it of one or of several.
const NO_REPLY_ADVICE =
  'The robot stays active and the other motors carry on; a reply coming back clears it. Otherwise Deactivate, check the power and the cable to the joint, and Activate again.'

function motors({ glance }: HealthInput): Category {
  const { state, saved } = glance
  if (state === undefined || glance.motors.length === 0) {
    return { id: 'motors', label: 'Motors', value: '—', tone: 'neutral', problems: [] }
  }
  // An arm whose CAN adapter or link is gone: its motors' silence is that, which the CAN tile says once.
  const cut = new Set(
    glance.robot?.sim === true
      ? []
      : (glance.hardware.report?.links ?? [])
          .filter((link) => link.present === false || link.replugged === true || LINK_BAD.has(link.state ?? ''))
          .map((link) => link.arm)
  )
  const faulted: { arm: string; name: string; status: string; advice: string }[] = []
  const hot: { arm: string; name: string; temp_c: number }[] = []
  for (const motor of glance.motors) {
    const name = `${armLabel(saved, motor.arm)} ${jointLabel(motor.joint)}`
    const health = glance.health.get(motor.actuator)
    const status = state.status_names[motor.actuator]
    // Up, every drive is enabled; one with its torque off lost power, or never enabled, under an arm that should hold.
    const torqueOff = health === 'disabled' && glance.robot?.phase !== 'stopping'
    if (health === 'unreachable' && cut.has(motor.arm)) continue
    if (health === 'fault' || health === 'unreachable' || torqueOff) {
      const advice = health === 'unreachable' ? NO_REPLY_ADVICE : statusAdvice(status, health)
      faulted.push({ arm: motor.arm, name, status: statusLabel(status), advice })
      continue
    }
    const temp_c = Math.max(state.temp_mos_c[motor.actuator] ?? 0, state.temp_rotor_c[motor.actuator] ?? 0)
    if (temp_c >= HOT_C) hot.push({ arm: motor.arm, name, temp_c })
  }
  const total = glance.motors.length
  const perArm = (arm: string) => glance.motors.filter((motor) => motor.arm === arm).length
  /** Who `alike` are, in the fewest words: every motor, every one of an arm's, or a count. */
  const whom = (alike: { arm: string }[]) => {
    const arms = new Set(alike.map((motor) => motor.arm))
    if (alike.length === total && total > 1) return every(total, 'motors')
    if (arms.size === 1 && alike.length === perArm(alike[0]!.arm) && alike.length > 1) {
      return `${armLabel(saved, alike[0]!.arm)}, ${every(alike.length, 'motors').toLowerCase()}`
    }
    return `${alike.length} motors`
  }
  const problems: Problem[] = grouped(faulted, (motor) => motor.status).map(([status, alike]) =>
    together(
      { key: `motors:${status}`, tone: 'bad', surface: 'banner' },
      alike.map((motor) => motor.name),
      (one) => `${one}: ${status}`,
      () => `${whom(alike)}: ${status}`,
      `${alike.length === 1 ? '' : `${named(alike.map((motor) => motor.name))}. `}${alike[0]!.advice}`
    )
  )
  if (hot.length > 0) {
    const hottest_c = Math.round(Math.max(...hot.map((motor) => motor.temp_c)))
    problems.push(
      together(
        { key: 'motors:hot', tone: 'bad', surface: 'notice' },
        hot.map((motor) => motor.name),
        (one) => `${one} is hot: ${hottest_c} °C`,
        () => `${whom(hot)} are hot, up to ${hottest_c} °C`
      )
    )
  }
  const value =
    faulted.length > 0
      ? `${faulted.length} ${faulted.length === 1 ? 'fault' : 'faults'}`
      : hot.length > 0
        ? `${hot.length} hot`
        : `${total}/${total}`
  return { id: 'motors', label: 'Motors', value, tone: worst(problems, 'good'), problems }
}

// What the Quest's card says, in a word or two, of each headset check that failed, by the check's name as the SDK
// reports it; one not named here reads `Not ready`, and its details say the rest.
const QUEST_SHORT: Record<string, string> = {
  'Quest USB connected': 'Off or unplugged',
  'ADB connected': 'Not authorized',
  'Quest device type': 'Not a Quest',
  'Teleop app installed': 'App missing',
  'Quest awake': 'Asleep',
  'Teleop app launched': 'App closed',
  'Teleop app focused': 'App closed',
}

/**
 * The Quest's tile, for a workcell the headset drives; `null` for one leader arms, a remote program or the keyboard
 * drive. Everything about the headset is said here and nowhere else: its value names what is off in a word or two, and
 * its details say the rest. The headset is judged as soon as it drives, attached or not: unlike the drives, it answers
 * with the robot down. Amber for what a hand on the headset mends at once, asleep, off or unplugged; red for what takes
 * longer, a battery run low or a driver that stopped.
 */
function quest({ glance }: HealthInput): Category | null {
  const { driver, mode } = glance
  // With nothing attached, or a replay or float in the driver's place for now, the mode says whether the headset
  // drives.
  const standIn = driver === null || driver.kind === 'episode_replay' || driver.kind === 'float'
  const headsetDrives = standIn ? mode?.control === 'quest' : driver.kind === 'quest'
  if (!headsetDrives) return null
  // Floating, the arms are let go of while the headset is still watched: said over what the headset says, which can wait.
  if (driver?.kind === 'float') {
    const problem: Problem = {
      key: 'quest:float',
      tone: 'warn',
      text: 'The arms float, so the Quest does not drive them',
      surface: 'card',
    }
    return { id: 'quest', label: 'Quest', value: 'Floating', tone: 'warn', problems: [problem] }
  }
  const attached = driver?.kind === 'quest' ? driver.status : null
  const watched = glance.headset
  const checks = attached?.headset ?? watched?.status?.checks ?? []
  // Each thing off with the word or two the card says it in; the worst of them names the card.
  const said: { short: string; problem: Problem }[] = []
  const failing = checks.find((check) => check.outcome === 'failed')
  if (attached !== null && attached.error !== null) {
    said.push({
      short: 'Stopped',
      problem: {
        key: 'quest:stopped',
        tone: 'bad',
        text: 'Quest teleop stopped: the arms hold where they were',
        detail: `To drive again, Deactivate, then Activate again. ${sentence(attached.error)}`,
        surface: 'card',
      },
    })
  } else if (attached === null && watched?.status === undefined && watched?.error) {
    said.push({
      short: 'Not checked',
      problem: {
        key: 'quest:unchecked',
        tone: 'warn',
        text: 'Quest not checked: the headset could not be read',
        detail: errorText(watched.error),
        surface: 'card',
      },
    })
  } else if (attached?.connected !== true && failing !== undefined) {
    const short = QUEST_SHORT[failing.name] ?? 'Not ready'
    said.push({
      short,
      problem: {
        key: 'quest:not-ready',
        tone: 'warn',
        text: `Quest ${short.toLowerCase()}: teleop starts once the headset is ready`,
        detail: `${failing.name}: ${failing.message}`,
        surface: 'card',
      },
    })
  }
  // A battery takes an hour to charge, where the rest is mended with a hand on the headset.
  const low = checks.filter((check) => check.outcome === 'warned' && check.stage === 'Batteries')
  if (low.length > 0) {
    said.push({
      short: 'Battery low',
      problem: {
        key: 'quest:battery',
        tone: 'bad',
        text: 'Quest battery low',
        detail: low.map((check) => `${check.name}: ${check.message}`).join(' · '),
        surface: 'card',
      },
    })
  }
  const warned = checks.filter((check) => check.outcome === 'warned' && check.stage !== 'Batteries')
  if (warned.length > 0) {
    said.push({
      short: warned[0]!.name,
      problem: together(
        { key: 'quest:checks', tone: 'warn', surface: 'card' },
        warned.map((check) => check.name),
        (one) => `Quest: ${one}`,
        (count) => `Quest: ${count} checks to look at`,
        warned.map((check) => check.message).join(' · ')
      ),
    })
  }
  const lost = [
    ...(attached?.left_tracked === false ? ['left'] : []),
    ...(attached?.right_tracked === false ? ['right'] : []),
  ]
  if (attached?.connected === true && lost.length > 0) {
    said.push({
      short: lost.length === 2 ? 'Controllers lost' : 'Controller lost',
      problem: {
        key: 'quest:untracked',
        tone: 'warn',
        text: lost.length === 2 ? 'Both controllers are not tracked' : `The ${lost[0]} controller is not tracked`,
        detail: 'Hold it where the headset can see it.',
        surface: 'card',
      },
    })
  }
  said.sort((a, b) => Number(b.problem.tone === 'bad') - Number(a.problem.tone === 'bad'))
  const problems = said.map((one) => one.problem)
  const installing = checks.some((check) => check.outcome === 'in_progress')
  const ready = attached?.ready ?? watched?.status?.ready ?? false
  // Ready with no driver attached is all there is to be before Activate; with one, it is waiting on the first pose.
  const waiting = installing ? 'Updating' : checks.length > 0 ? 'Checking…' : '—'
  const unconnected = ready ? (attached === null ? 'Ready' : 'No poses') : waiting
  const value = said[0]?.short ?? (attached?.connected === true ? 'Tracking' : unconnected)
  const tone = worst(problems, attached?.connected === true ? 'good' : 'neutral')
  return { id: 'quest', label: 'Quest', value, tone, problems }
}

function cameras(input: HealthInput): Category {
  const { glance, camerasDropping } = input
  const wanted = (glance.saved?.cameras ?? []) as CameraConfig[]
  if (wanted.length === 0) return { id: 'cameras', label: 'Cameras', value: '—', tone: 'neutral', problems: [] }
  // The cameras open with the robot down as well as up, whenever a page shows them, so they are judged either way.
  const open = glance.cameras
  // Closed while no page watches them and no episode records them, which is nothing wrong: watching one opens them.
  if (open.length === 0) return { id: 'cameras', label: 'Cameras', value: 'Closed', tone: 'neutral', problems: [] }
  // A camera out records nothing, said in red; one short of its rate or dropping frames still records, said in amber.
  // The backend retries one that is out, which closes and opens it, so it is one problem whichever way it is out.
  // One being opened, new, changed or following the sim into another world, has neither delivered nor failed yet.
  const out: { name: string; error: string }[] = []
  const slow: { name: string; text: string }[] = []
  // One out says why itself, the link among it where that is why.
  const usb2: string[] = []
  let opening = 0
  for (const camera of wanted) {
    const status = open.find((candidate) => candidate.name === camera.name)
    if (status?.opening === true) {
      opening += 1
    } else if (status === undefined || status.error !== null) {
      out.push({ name: camera.name, error: status?.error ?? 'Not open' })
    } else if (camerasOf([status])?.slow) {
      slow.push({ name: camera.name, text: `${Math.round(status.achieved_fps ?? 0)} of ${status.fps} fps` })
    }
    if (status !== undefined && !status.opening && status.error === null && status.usb_link === 'usb2_fallback') {
      usb2.push(camera.name)
    }
  }
  const cameraCount = (count: number) => (count === wanted.length ? every(count, 'cameras') : `${count} cameras`)
  const problems: Problem[] = []
  if (out.length > 0) {
    problems.push(
      together(
        { key: 'cameras:out', tone: 'bad', surface: 'notice' },
        out.map((camera) => camera.name),
        (one) => `${one}: no video`,
        (count) => `${cameraCount(count)}: no video`,
        out.length === 1 ? out[0]!.error : named(out.map((camera) => camera.name))
      )
    )
  }
  if (slow.length > 0) {
    problems.push(
      together(
        { key: 'cameras:slow', tone: 'warn', surface: 'card' },
        slow.map((camera) => camera.name),
        (one) => `${one}: ${slow[0]!.text}`,
        (count) => `${cameraCount(count)} running slow`,
        slow.map((camera) => `${camera.name} ${camera.text}`).join(' · ')
      )
    )
  }
  if (usb2.length > 0) {
    problems.push(
      together(
        { key: 'cameras:usb2', tone: 'warn', surface: 'notice' },
        usb2,
        (one) => `${one} came up at USB 2, not USB 3`,
        (count) => `${cameraCount(count)} came up at USB 2, not USB 3`,
        usb2.length === 1 ? USB2_FALLBACK_TEXT : `${named(usb2)}. ${USB2_FALLBACK_TEXT}`
      )
    )
  }
  // One short of its rate is dropping them too, and said already.
  const dropping = camerasDropping.filter(
    (name) => ![...out, ...slow].some((camera) => camera.name === name) && wanted.some((camera) => camera.name === name)
  )
  if (dropping.length > 0) {
    problems.push(
      together(
        { key: 'cameras:drops', tone: 'warn', surface: 'card' },
        dropping,
        (one) => `${one} is dropping frames`,
        (count) => `${cameraCount(count)} are dropping frames`
      )
    )
  }
  problems.push(...lossy(input, 'cameras:lossy', 'warn', glance.shares?.frames_good_pct, "a camera's frames"))
  const delivering = wanted.filter((camera) =>
    open.some((status) => status.name === camera.name && status.error === null && !status.opening)
  ).length
  return {
    id: 'cameras',
    label: 'Cameras',
    value: opening > 0 && out.length === 0 ? 'Opening…' : `${delivering}/${wanted.length}`,
    tone: worst(problems, opening > 0 ? 'neutral' : 'good'),
    problems,
  }
}

function episode({ glance }: HealthInput): Category {
  const { episode: now } = episodeNow(glance)
  const failed = glance.recording?.error
  const problems: Problem[] = failed
    ? [
        {
          key: 'episode:failed',
          tone: 'bad',
          text: 'The episode did not record',
          detail: sentence(failed),
          surface: 'notice',
        },
      ]
    : []
  return {
    id: 'episode',
    label: 'Episode',
    value: now === null ? '—' : episodeLabel(now),
    tone: worst(problems, 'neutral'),
    problems,
  }
}

/** The health tiles, left to right; the Quest's only for a workcell the headset drives. */
export function categoriesOf(input: HealthInput): Category[] {
  const questTile = quest(input)
  return [control(input), can(input), motors(input), ...(questTile ? [questTile] : []), cameras(input), episode(input)]
}

/** A problem with the category it belongs to, whose details explain it. */
export interface Raised {
  category: CategoryId
  problem: Problem
}

/** Every problem said on `surface`, worst first: the categories in their order, each one's problems in its own. */
export function raisedOn(categories: Category[], surface: Surface): Raised[] {
  return categories.flatMap((category) =>
    category.problems
      .filter((problem) => problem.surface === surface)
      .map((problem) => ({ category: category.id, problem }))
  )
}
