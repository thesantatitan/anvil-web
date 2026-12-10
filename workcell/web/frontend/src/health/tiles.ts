import type { Schemas } from '@/api/client'
import { sizeText } from '@/api/teleop'
import { controllerLabel } from '@/api/tuning'
import type { CameraConfig } from '@/api/workcell'
import { camerasOf, type Glance } from '@/pages/control/glance'

import { worstOf } from './canTraffic'
import type { Category, CategoryId, DetailsId, HealthTone } from './categories'

/**
 * The tiles an operator chooses among, as the header's picker lists them; none shows until chosen. The health tiles,
 * the motors, the CAN, the cameras and what drives the workcell, are not among them: each is the one place its problems
 * are said, so each always shows.
 */
export const EXTRA_TILES: { kind: TileKind; label: string }[] = [
  { kind: 'temperature', label: 'Hottest motor' },
  { kind: 'episodes', label: 'Episodes in the session' },
  { kind: 'session', label: 'Session recording to' },
  { kind: 'disk', label: 'Disk space for episodes' },
  { kind: 'uptime', label: 'Time active' },
  { kind: 'controller', label: 'Active controller' },
  { kind: 'timing', label: 'Loop timing' },
  { kind: 'clamped', label: 'Joints held at a limit' },
  { kind: 'network', label: 'Network' },
]

/** Whether `kind` is a tile the operator chooses, where a health tile always shows. */
export function isExtra(kind: TileKind): boolean {
  return EXTRA_TILES.some((extra) => extra.kind === kind)
}

export type TileKind =
  | 'motors'
  | 'can'
  | 'cameras'
  | 'driver'
  | 'temperature'
  | 'episodes'
  | 'session'
  | 'disk'
  | 'uptime'
  | 'controller'
  | 'timing'
  | 'clamped'
  | 'network'

/** What some tiles show that the glance does not carry, read only while one of them is shown. */
export interface TileExtras {
  disk?: Schemas['Disk']
  network?: Schemas['NetworkStatus']
}

// How near a drive's own cut-out the hottest motor may run before its tile turns amber, degrees Celsius.
const HOT_MARGIN_C = 15

/** One tile of the header: what it says at a glance, and the category whose details it opens. */
export interface Tile {
  id: string
  kind: TileKind
  label: string
  value: string
  tone: HealthTone
  opens: DetailsId
}

/** Whether a camera the workcell states is open and delivers nothing, or is not open while the others are. */
function cameraOut(glance: Glance): boolean {
  if (glance.cameras.length === 0) return false
  const wanted = (glance.saved?.cameras ?? []) as CameraConfig[]
  return wanted.some((camera) => !glance.cameras.some((open) => open.name === camera.name && open.error === null))
}

/**
 * The Quest's batteries, headset then left and right controller, as the attached Quest driver or the page's watch of
 * the headset last read them; `null` until one has.
 */
function questBatteries(glance: Glance): string | null {
  const batteries = glance.driver?.kind === 'quest' ? glance.driver.status.batteries : glance.headset?.status?.batteries
  if (batteries === null || batteries === undefined) return null
  const read = [batteries.headset_pct, batteries.left_pct, batteries.right_pct]
  if (read.every((pct) => pct === null)) return null
  // The tile is narrow: the label names the order, headset, left, right.
  return read.map((pct) => pct ?? '–').join(' ')
}

/**
 * The header's tiles, left to right: the motors, the CAN link's health at the frames a second a motor is sent and
 * answers, the cameras' at the slowest one's rate, each red on a rate too low or on more than its share of frames lost
 * over the window the preferences name, and the Quest, or the leader arms, or the remote program, whichever drives the
 * workcell. The Quest's says what is off with the headset in a word or two, and its batteries while nothing is.
 */
export function tilesOf(glance: Glance, categories: Category[], extras: TileExtras = {}): Tile[] {
  const of = (id: CategoryId) => categories.find((category) => category.id === id)
  const { robot } = glance
  const motors = of('motors')
  const can = of('can')
  const cameras = of('cameras')
  const quest = of('quest')
  const bad = [...glance.health.values()].filter((health) => health === 'fault' || health === 'unreachable').length
  const live = robot?.phase === 'up' || robot?.phase === 'homing' || robot?.phase === 'burning_in'
  const worst = camerasOf(glance.cameras)?.worst

  const tiles: Tile[] = [
    {
      id: 'motors',
      kind: 'motors',
      label: 'Motors',
      value: motors?.value === '—' ? '—' : `${glance.motors.length - bad}/${glance.motors.length}`,
      tone: motors?.tone ?? 'neutral',
      opens: 'motors',
    },
    {
      id: 'can',
      kind: 'can',
      label: 'CAN · TX RX /s',
      value: (live && canRates(glance)) || '—',
      tone: can?.tone ?? 'neutral',
      opens: 'can',
    },
    {
      id: 'cameras',
      kind: 'cameras',
      label: 'Camera health',
      // How many deliver while one is out, which the slowest open one's rate would not say.
      value:
        worst === undefined || worst.achieved_fps === null || cameraOut(glance)
          ? (cameras?.value ?? '—')
          : `${Math.round(worst.achieved_fps)} fps`,
      tone: cameras?.tone ?? 'neutral',
      opens: 'cameras',
    },
  ]
  if (quest) {
    const batteries = quest.problems.length === 0 ? questBatteries(glance) : null
    tiles.push({
      id: 'quest',
      kind: 'driver',
      label: batteries === null ? 'Quest' : 'Quest · H L R',
      value: batteries ?? quest.value,
      tone: quest.tone,
      opens: 'quest',
    })
  } else if (glance.mode?.control === null) {
    const remote = robot?.policy ?? null
    tiles.push({
      id: 'remote',
      kind: 'driver',
      label: 'Policy',
      value: remote === null ? '—' : `${remote.commands} cmds`,
      tone: remote !== null && remote.commands > 0 ? 'good' : 'neutral',
      opens: 'control',
    })
  } else if (glance.mode?.control === 'leader_follower') {
    const following = glance.driver?.kind === 'leader_follower'
    const floating = glance.driver?.kind === 'float'
    tiles.push({
      id: 'leaders',
      kind: 'driver',
      label: 'Leaders',
      value: following ? 'Connected' : floating ? 'Floating' : live ? 'Not attached' : '—',
      tone: following ? 'good' : floating ? 'warn' : 'neutral',
      opens: 'leaders',
    })
  }
  tiles.push(hottestTile(glance), episodesTile(glance), ...moreTiles(glance, extras))
  return tiles
}

/** The tiles beyond health, for whoever wants more of the machine at a glance. */
function moreTiles(glance: Glance, { disk, network }: TileExtras): Tile[] {
  const { robot, state } = glance
  const live = robot?.phase === 'up' || robot?.phase === 'homing' || robot?.phase === 'burning_in'
  const active = robot?.active ?? state?.active ?? null
  const clamped = state?.clamped_since_activation.length
  const wifi = network?.interfaces.find((link) => link.name === network.default_route)
  return [
    {
      id: 'session',
      kind: 'session',
      label: 'Session',
      value: glance.sessions.pinned?.name ?? '—',
      tone: 'neutral',
      opens: 'episode',
    },
    {
      id: 'disk',
      kind: 'disk',
      label: 'Disk free',
      value: disk === undefined ? '—' : sizeText(disk.free_bytes),
      tone: disk === undefined ? 'neutral' : disk.low ? 'warn' : 'good',
      opens: 'episode',
    },
    {
      id: 'uptime',
      kind: 'uptime',
      label: 'Active for',
      value: live && robot.up_since ? durationText(Date.now() - Date.parse(robot.up_since)) : '—',
      tone: 'neutral',
      opens: 'control',
    },
    {
      id: 'controller',
      kind: 'controller',
      label: 'Controller',
      value: live && active !== null ? controllerLabel(active) : '—',
      tone: 'neutral',
      opens: 'control',
    },
    {
      id: 'timing',
      kind: 'timing',
      label: 'Loop, latest tick',
      value: live && robot.late_us != null ? `${robot.late_us} µs late` : '—',
      tone: 'neutral',
      opens: 'control',
    },
    {
      id: 'clamped',
      kind: 'clamped',
      label: 'Held at a limit',
      value: live && clamped !== undefined ? `${clamped} ${clamped === 1 ? 'joint' : 'joints'}` : '—',
      tone: live && clamped !== undefined ? (clamped > 0 ? 'warn' : 'good') : 'neutral',
      opens: 'motors',
    },
    {
      id: 'network',
      kind: 'network',
      label: 'Network',
      value:
        network === undefined
          ? '—'
          : !network.internet
            ? 'Offline'
            : wifi?.kind === 'wifi'
              ? (wifi.ssid ?? 'Wi-Fi')
              : 'Ethernet',
      tone: network === undefined ? 'neutral' : network.internet ? 'good' : 'warn',
      opens: 'control',
    },
  ]
}

/** A span of time as a tile says it: minutes under an hour, then hours and minutes. */
function durationText(ms: number): string {
  const minutes = Math.max(0, Math.floor(ms / 60_000))
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`
}

/** The hottest motor's winding while the loop reads one on the hardware: amber within a margin of its drive's own
 * cut-out. */
function hottestTile(glance: Glance): Tile {
  const tile = { id: 'temperature', kind: 'temperature' as const, label: 'Hottest motor', opens: 'motors' as const }
  const state = glance.state
  // The sim's motors have no temperature to read.
  if (state === undefined || state.temp_rotor_c.length === 0 || glance.robot?.sim === true) {
    return { ...tile, value: '—', tone: 'neutral' }
  }
  const hottest = state.temp_rotor_c.reduce(
    (at, temp, index) => (temp > (state.temp_rotor_c[at] ?? -Infinity) ? index : at),
    0
  )
  const temp = state.temp_rotor_c[hottest] ?? 0
  const cutoff = state.temp_rotor_cutoff_c[hottest]
  const near = cutoff !== null && cutoff !== undefined && temp >= cutoff - HOT_MARGIN_C
  return { ...tile, value: `${Math.round(temp)} °C`, tone: near ? 'warn' : 'good' }
}

/** How many episodes the session recording goes into holds. */
function episodesTile(glance: Glance): Tile {
  const pinned = glance.sessions.pinned?.name
  const count = glance.sessions.episodes.filter((episode) => episode.session === pinned).length
  return {
    id: 'episodes',
    kind: 'episodes',
    label: 'Episodes',
    value: pinned === undefined ? '—' : String(count),
    tone: 'neutral',
    opens: 'episode',
  }
}

/**
 * The frames a second the loop sent a motor and the motor answered over the last second, as the CAN tile says them:
 * the loop's rate twice over while every motor answers every frame, and the motor that answers least where one does
 * not. `null` before a second is counted, and in the sim, which has no CAN.
 */
function canRates(glance: Glance): string | null {
  const latest = glance.canTraffic.rates.at(-1)
  const worst =
    latest &&
    worstOf(
      latest,
      glance.motors.map((motor) => motor.actuator)
    )
  return worst ? `${Math.round(worst.sent)} ${Math.round(worst.answered)}` : null
}
