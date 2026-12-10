import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/client'

import { NO_HISTORY, recordCameras } from './cameraHistory'

const camera = (changes: Partial<Schemas['CameraStatus']>): Schemas['CameraStatus'] => ({
  name: 'head',
  role: 'scene',
  link: null,
  device: '/dev/video0',
  serial: null,
  width_px: 640,
  height_px: 480,
  fps: 30,
  lens: 'standard',
  achieved_fps: 30,
  frames: 0,
  frames_dropped: 0,
  opening: false,
  error: null,
  usb_link: 'unknown',
  dead_usb_controller: null,
  ...changes,
})

describe('the cameras’ history', () => {
  it('counts each reading’s drops from the one before, from nothing once the camera opens again', () => {
    let history = NO_HISTORY
    for (const changes of [
      { frames: 300, frames_dropped: 4 },
      { frames: 330, frames_dropped: 6 },
      { frames: 0, error: 'unplugged' },
      { frames: 20, frames_dropped: 1 },
    ])
      history = recordCameras(history, [camera(changes)])
    expect(history.seconds.head).toEqual([
      { fps: 30, out: false, dropped: 0 },
      { fps: 30, out: false, dropped: 2 },
      { fps: null, out: true, dropped: 0 },
      { fps: 30, out: false, dropped: 1 },
    ])
    expect(recordCameras(history, []).seconds).toEqual({})
  })
})
