import type { RobotStatus, Schemas } from '@/api/client'
import type { Health, Motor } from '@/api/motors'
import type { CameraHistory } from '@/health/cameraHistory'
import type { CanTraffic } from '@/health/canTraffic'
import type { Sessions } from '@/api/sessions'
import type { StateData } from '@/api/stream'
import { episodeOfPath, nextEpisode, type DriverStatus, type StepId } from '@/api/teleop'
import type { Mode, WorkcellWire } from '@/api/workcell'

import type { useHardware } from '../robot-info/data'

/** What the header and both tabs read, read once by the Control Center. */
/** A watch of the headset: what it last said, `undefined` before the first read, and why the last read failed. */
export interface Headset {
  status: Schemas['HeadsetStatus'] | undefined
  error: unknown
}

export interface Glance {
  robot: RobotStatus | undefined
  /** The loop's latest while it is live, or its last before a fault; `undefined` otherwise. */
  state: StateData | undefined
  recording: Schemas['RecordingStatus'] | undefined
  driver: DriverStatus | null
  cameras: Schemas['CameraStatus'][]
  /** How much of the drives' and the cameras' frames got through, over the window the preferences name. */
  shares: Schemas['GoodShares'] | undefined
  sessions: Sessions
  saved: WorkcellWire | null | undefined
  /** The saved workcell's mode, with the driver attached, else the one the operator chose; `null` without one or while
   * it loads. */
  mode: Mode | null
  motors: Motor[]
  health: Map<number, Health>
  hardware: ReturnType<typeof useHardware>
  /** The box's PCIe CAN card, `null` on a box without one, `undefined` before it is read. */
  canCard: Schemas['CanCard'] | null | undefined
  /** The frames the loop sends the drives and has answered, as counts and as rates over the last minute. */
  canTraffic: CanTraffic
  /** Each camera's rate and the frames it dropped, a reading a second over the last minute. */
  cameraHistory: CameraHistory
  /** Whether the robot is in the sim: up, what it came up on; down, what Activate brings it up on; `undefined` before
   * it is read. */
  sim: boolean | undefined
  /** The headset as watched for a workcell it drives before the Quest driver is attached, Activate or not; `null` while
   * the driver is attached, which reads it itself, or the headset does not drive. */
  headset: Headset | null
}

/** A run of Activate or Restart: the step under way, and the one that failed with why. */
export interface Run {
  kind: 'activate' | 'restart'
  step: StepId | null
  failed: { id: StepId; error: unknown } | null
}

/** A joint as a chip has room for: `joint_3` is J3, the gripper G, anything else its name. */
/** A joint as the page names it, `joint_2` as J2 and the gripper as Gripper; the wire keeps `joint_2`. */
export function jointLabel(joint: string): string {
  return joint === 'gripper' ? 'Gripper' : jointShort(joint)
}

export function jointShort(joint: string): string {
  const numbered = joint.match(/^joint_?(\d+)$/)
  if (numbered) return `J${numbered[1]}`
  return joint === 'gripper' ? 'G' : joint
}

// A loop below this share of its rate, or a camera below this share of its fps, is called slow: lenient on purpose.
export const SLOW_SHARE = 0.8

/**
 * The cameras as the page shows them. One the sim renders reads at its full rate with nothing dropped while it
 * delivers: how fast a render comes is this computer's doing, which the backend still reports, and no fault of a
 * camera's for an operator to chase. A device's reads as it is, and so does a render that stopped.
 */
export function shownCameras(cameras: Schemas['CameraStatus'][]): Schemas['CameraStatus'][] {
  return cameras.map((camera) =>
    camera.device === null && camera.error === null && !camera.opening && camera.achieved_fps !== 0
      ? { ...camera, achieved_fps: camera.fps, frames_dropped: 0 }
      : camera
  )
}

/** The camera furthest below its own rate, and every camera's dropped frames added up; `null` with none open. */
export function camerasOf(cameras: Schemas['CameraStatus'][]): {
  worst: Schemas['CameraStatus']
  slow: boolean
  dropped: number
} | null {
  const share = (camera: Schemas['CameraStatus']) => (camera.achieved_fps ?? camera.fps) / camera.fps
  const worst = [...cameras].sort((a, b) => share(a) - share(b))[0]
  if (worst === undefined) return null
  return {
    worst,
    slow: worst.achieved_fps !== null && share(worst) < SLOW_SHARE,
    dropped: cameras.reduce((sum, camera) => sum + camera.frames_dropped, 0),
  }
}

/**
 * What the robot is doing that compressing and exporting step aside for, in the backend's words, or `null` while it is
 * idle: what the page can see of `Compressor.busy`, so the buttons say so before the backend has to refuse.
 */
export function busyFor(glance: Glance): string | null {
  if (glance.recording?.recording === true || glance.recording?.starting === true) return 'an episode is being recorded'
  if (glance.driver !== null) return 'the arms are being controlled'
  const phase = glance.robot?.phase
  if (phase === 'homing' || phase === 'burning_in' || phase === 'stopping')
    return `the robot is ${phase.replace('_', ' ')}`
  return null
}

/** Whether the loop runs below its rate, which is what the CAN links carry. */
export function loopSlow(robot: RobotStatus | undefined): boolean {
  if (!robot?.rate_hz || robot.achieved_hz === null || robot.achieved_hz === undefined) return false
  return robot.phase === 'up' && robot.achieved_hz < SLOW_SHARE * robot.rate_hz
}

/** The episode the pinned session records next, or the one being recorded, and the newest one saved before it. */
export function episodeNow(glance: Glance): { episode: number | null; last: number } {
  const { recording, sessions } = glance
  const pinned = sessions.pinned?.name
  const isRecording = recording?.recording === true
  const episode = isRecording ? episodeOfPath(recording.path) : pinned ? nextEpisode(sessions.episodes, pinned) : null
  // The newest episode finished: the one being recorded is on disk already, and is not saved until it stops.
  const recordingIndex = isRecording ? episodeOfPath(recording.path) : null
  const last = pinned
    ? Math.max(
        0,
        ...sessions.episodes
          .filter((one) => one.session === pinned && one.index !== recordingIndex)
          .map((one) => one.index)
      )
    : 0
  return { episode, last }
}

/** What stops the Quest driver driving, in its own words: `stopped` with its error when the driver itself died, which
 * nothing on the headset mends, else the headset check that failed; `null` when nothing does. */
export function questProblemOf(driver: DriverStatus | null): { stopped: boolean; text: string } | null {
  if (driver?.kind !== 'quest') return null
  const status = driver.status
  if (status.error !== null) return { stopped: true, text: status.error }
  if (status.connected) return null
  const failing = status.headset.find((check) => check.outcome === 'failed')
  return failing === undefined ? null : { stopped: false, text: `${failing.name}: ${failing.message}` }
}

/** Problems Robot info's errors explain: the robot's fault, each drive's, a slow loop, a slow or dropping camera and a
 * headset that is not ready. A camera's drops since it opened are history, which the cameras' health judges by
 * whether they are rising. */
export function problemsOf(glance: Glance): number {
  const camera = camerasOf(glance.cameras)
  return (
    (glance.robot?.phase === 'failed' ? 1 : 0) +
    (glance.robot?.faults.length ?? 0) +
    (loopSlow(glance.robot) ? 1 : 0) +
    (camera?.slow === true ? 1 : 0) +
    (questProblemOf(glance.driver) === null ? 0 : 1) +
    (glance.canCard?.lost ? 1 : 0)
  )
}
