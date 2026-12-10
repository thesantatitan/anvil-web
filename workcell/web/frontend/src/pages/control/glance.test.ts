import { describe, expect, it } from 'vitest'

import type { Schemas } from '@/api/client'

import { shownCameras } from './glance'

const camera = (changes: Partial<Schemas['CameraStatus']>): Schemas['CameraStatus'] => ({
  name: 'chest_cam',
  role: 'scene',
  link: 'chest_cam',
  device: null,
  serial: null,
  width_px: 640,
  height_px: 480,
  fps: 30,
  lens: 'standard',
  achieved_fps: 12,
  frames: 9000,
  frames_dropped: 340,
  opening: false,
  error: null,
  usb_link: 'unknown',
  dead_usb_controller: null,
  ...changes,
})

describe('shownCameras', () => {
  it("shows a sim's render at its full rate, and a device's or a stopped render as it reads", () => {
    const device = camera({ device: '/dev/v4l/by-id/usb-camera-video-index0' })
    const stopped = camera({ error: 'the sim went without closing the camera' })
    expect(shownCameras([camera({}), device, stopped])).toEqual([
      camera({ achieved_fps: 30, frames_dropped: 0 }),
      device,
      stopped,
    ])
  })
})
