import { describe, expect, it } from 'vitest'

import type { CameraConfig } from '@/api/workcell'

import { cameraLocations, camerasOf, initialPicks, namesProblem } from './cameraPicks'

const MODE = { width_px: 640, height_px: 480, fps: 30 }
const PORT = '/dev/v4l/by-path/pci-0000:00:14.0-usb-0:'
const devices = [
  {
    device: `${PORT}1:1.0-video-index0`,
    name: 'Integrated Camera',
    aliases: ['/dev/video0'],
    serial: null,
    usb_link: 'unknown' as const,
  },
  {
    device: `${PORT}2:1.0-video-index0`,
    name: 'USB Camera',
    aliases: ['/dev/video2', '/dev/v4l/by-id/usb-Cam-index0'],
    serial: null,
    usb_link: 'unknown' as const,
  },
  {
    device: `${PORT}3:1.0-video-index0`,
    name: 'USB Camera',
    aliases: ['/dev/video4'],
    serial: '260323071542',
    usb_link: 'unknown' as const,
  },
]

describe('initialPicks', () => {
  it('lists every device out of a workcell with no cameras, named cam0, cam1…, then the robot’s links in the sim', () => {
    const picks = initialPicks(devices, [])
    expect(picks.map((pick) => [pick.name, pick.included])).toEqual([
      ['cam0', false],
      ['cam1', false],
      ['cam2', false],
    ])
    const inSim = initialPicks(devices, [], ['chest_cam', 'wrist_cam'])
    expect(inSim.map((pick) => [pick.name, pick.device, pick.link, pick.role])).toEqual([
      ['cam0', devices[0]!.device, null, 'scene'],
      ['cam1', devices[1]!.device, null, 'scene'],
      ['cam2', devices[2]!.device, null, 'scene'],
      ['chest_cam', '', 'chest_cam', 'scene'],
      ['wrist_cam', '', 'wrist_cam', 'wrist'],
    ])
    const saved: CameraConfig[] = [
      { name: 'front', device: '', mode: MODE, role: 'scene', link: 'chest_cam', lens: 'standard', controls: {} },
    ]
    expect(initialPicks([], saved, ['chest_cam', 'wrist_cam']).map((pick) => pick.name)).toEqual(['front', 'wrist_cam'])
  })

  it('keeps the workcell’s cameras, found by any path to them, unplugged ones too, and offers a new device without taking it', () => {
    const saved: CameraConfig[] = [
      {
        name: 'cam_wrist_l',
        device: '/dev/video2',
        mode: { ...MODE, fps: 60 },
        role: 'wrist',
        link: 'left_wrist_cam',
        lens: 'fisheye',
        controls: { gain: 7 },
      },
      { name: 'cam0', device: '/dev/video9', mode: MODE, role: 'scene', link: null, lens: 'standard', controls: {} },
    ]
    const picks = initialPicks(devices, saved)
    expect(picks.map((pick) => [pick.name, pick.included, pick.plugged])).toEqual([
      ['cam_wrist_l', true, true],
      ['cam0', true, false],
      ['cam1', false, true],
      ['cam2', false, true],
    ])
    // Saved again unchanged, a kept camera keeps its own mode, lens and settings, and moves onto its port.
    const cameras = camerasOf(picks, () => MODE)
    expect(cameras).toEqual([{ ...saved[0], device: devices[1]!.device }, saved[1]])
  })
})

describe('namesProblem', () => {
  it('refuses a name used twice among the cameras taken, and none among those left out', () => {
    const picks = initialPicks(devices, []).map((pick) => ({ ...pick, included: true }))
    expect(namesProblem(picks.map((pick) => ({ ...pick, name: 'cam' })))).toBe('Two cameras are called cam.')
    expect(namesProblem(picks.map((pick, index) => ({ ...pick, name: 'cam', included: index === 0 })))).toBeNull()
  })
})

describe('cameraLocations', () => {
  const said = (links: string[]) => cameraLocations(links).map(({ label, link, role }) => [label, link, role])

  it('offers an OpenARM its wrists, chest and waist, and an OpenYAM its wrists and a scene camera on no link', () => {
    expect(said(['waist_cam', 'chest_cam', 'left_wrist_cam', 'right_wrist_cam'])).toEqual([
      ['Left wrist', 'left_wrist_cam', 'wrist'],
      ['Right wrist', 'right_wrist_cam', 'wrist'],
      ['Waist', 'waist_cam', 'scene'],
      ['Chest', 'chest_cam', 'scene'],
    ])
    expect(said(['wrist_cam'])).toEqual([
      ['Wrist', 'wrist_cam', 'wrist'],
      ['Scene', null, 'scene'],
    ])
  })
})
