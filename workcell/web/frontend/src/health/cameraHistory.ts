import type { Schemas } from '@/api/client'

import { SPANS_KEPT } from './canTraffic'

/** One reading of one camera, a second or so after the one before: the frames a second it delivered, `null` while it
 * delivers none, whether it was out, and the frames its driver dropped since the reading before. */
export interface CameraSecond {
  fps: number | null
  out: boolean
  dropped: number
}

/** The last minute of each camera's readings as the `cameras` topic brings them, oldest first, by name; `last` is the
 * newest status of each, which the next reading's drops are counted from. */
export interface CameraHistory {
  last: Record<string, Schemas['CameraStatus']>
  seconds: Record<string, CameraSecond[]>
}

export const NO_HISTORY: CameraHistory = { last: {}, seconds: {} }

/**
 * `history` with `cameras` read after it, a second more of each camera listed and none of one no longer listed. A
 * camera opened again counts its frames from nothing, so its drops count from nothing too, and the time it was out
 * stays to be seen.
 */
export function recordCameras(history: CameraHistory, cameras: Schemas['CameraStatus'][]): CameraHistory {
  const last: CameraHistory['last'] = {}
  const seconds: CameraHistory['seconds'] = {}
  for (const camera of cameras) {
    const before = history.last[camera.name]
    // The first reading's count is of a time before the page watched; one opened again counts from nothing.
    const since =
      before === undefined ? camera.frames_dropped : camera.frames < before.frames ? 0 : before.frames_dropped
    const dropped = camera.frames_dropped - since
    const out = camera.error !== null
    const fps = out || camera.opening ? null : camera.achieved_fps
    last[camera.name] = camera
    seconds[camera.name] = [...(history.seconds[camera.name] ?? []), { fps, out, dropped: Math.max(0, dropped) }].slice(
      -SPANS_KEPT
    )
  }
  return { last, seconds }
}
