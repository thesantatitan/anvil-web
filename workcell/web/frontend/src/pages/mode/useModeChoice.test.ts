import { describe, expect, it } from 'vitest'

import { withEnds, type ArmWire, type CameraConfig, type WorkcellWire } from '@/api/workcell'

import { camerasFor, endOf, endsOf, keptOver } from './useModeChoice'

const MODE = { width_px: 640, height_px: 480, fps: 30 }
const camera = (name: string, device: string, link: string | null): CameraConfig => ({
  name,
  device,
  mode: MODE,
  role: 'scene',
  link,
  lens: 'standard',
  controls: {},
})

describe('camerasFor', () => {
  it('keeps a camera on a link the new robot lacks on its device alone, and drops a sim one rendered from it', () => {
    const kept = camerasFor(
      [
        camera('wrist', '', 'left_wrist_cam'),
        camera('chest', '', 'chest_cam'),
        camera('front', '/dev/video0', 'chest_cam'),
        camera('stand', '/dev/video2', null),
      ],
      ['left_wrist_cam', 'right_wrist_cam']
    )
    expect(kept.map((one) => [one.name, one.link])).toEqual([
      ['wrist', 'left_wrist_cam'],
      ['front', null],
      ['stand', null],
    ])
  })
})

// As much of an arm as the merge reads.
const arm = (name: string, role: ArmWire['role'], version: number, kp: number, gripper: unknown) =>
  ({
    name,
    bus: `${role}_${name}`,
    role,
    side: null,
    description: { family: 'openarm', version, joints: [{ kp }], gripper },
  }) as unknown as ArmWire
const mount = (prefix: string, x: number) => ({ prefix, xyz_m: [x, 0, 0], yaw_rad: 0, roll_rad: 0, pitch_rad: 0 })
const BOX = { name: 'bin', center_m: [0.4, 0, 0.1], size_m: [0.1, 0.1, 0.1] }
const EXTERNAL = {
  external: { can_ids: [] },
}

describe('keptOver', () => {
  const saved: WorkcellWire = {
    robot: {
      urdf: null,
      mounts: [mount('', 0.12)],
      stand: 'lift',
      lift_raised_m: 0.1,
      arms: [
        arm('left', 'follower', 2, 48, { urdf_joint: 'custom_joint' }),
        arm('right', 'follower', 2, 48, { urdf_joint: 'custom_joint' }),
      ],
    },
    cameras: [],
    keep_out: [BOX],
  }

  it('keeps everything about the robot through a change of control, but for a gripper made external', () => {
    const placed: WorkcellWire = {
      robot: {
        urdf: null,
        mounts: [mount('', 0), mount('leader_', 1)],
        stand: 'lift',
        lift_raised_m: 0,
        arms: [
          arm('left', 'follower', 2, 40, EXTERNAL),
          arm('right', 'follower', 2, 40, { urdf_joint: 'finger_joint1' }),
          arm('leader_left', 'leader', 2, 40, null),
        ],
      },
      cameras: [],
      keep_out: [],
    }
    const kept = keptOver(placed, saved)
    expect(kept.keep_out).toEqual([BOX])
    expect(kept.robot.mounts).toEqual([mount('', 0.12), mount('leader_', 1)])
    expect(kept.robot.lift_raised_m).toBe(0.1)
    expect(kept.robot.arms.map((one) => one.description)).toEqual([
      { family: 'openarm', version: 2, joints: [{ kp: 48 }], gripper: EXTERNAL },
      { family: 'openarm', version: 2, joints: [{ kp: 48 }], gripper: { urdf_joint: 'custom_joint' } },
      { family: 'openarm', version: 2, joints: [{ kp: 40 }], gripper: null },
    ])
  })

  it('puts the custom gripper chosen on the arms, not an older one saved', () => {
    const older = { urdf_joint: 'jaw', urdf: '<robot name="older"/>' }
    const chosen = { urdf_joint: 'jaw', urdf: '<robot name="chosen"/>' }
    const withCustom = (gripper: unknown): WorkcellWire => ({
      ...saved,
      robot: { ...saved.robot, arms: [arm('left', 'follower', 2, 48, gripper)] },
    })
    const kept = keptOver(withCustom(chosen), withCustom(older))
    expect(kept.robot.arms[0]?.description.gripper).toEqual(chosen)
  })

  it('stands another build as it ships, and the same build on another stand, keeping only the keep-out boxes', () => {
    const placed: WorkcellWire = {
      robot: {
        urdf: null,
        mounts: [mount('', 0)],
        stand: 'lift',
        lift_raised_m: 0,
        arms: [arm('left', 'follower', 1, 40, null)],
      },
      cameras: [],
      keep_out: [],
    }
    expect(keptOver(placed, saved)).toEqual({ ...placed, keep_out: [BOX] })
    const benched = { ...saved, robot: { ...saved.robot, mounts: [mount('', 0)], stand: null, lift_raised_m: null } }
    expect(keptOver(benched, saved).robot.mounts).toEqual([mount('', 0)])
  })
})

describe('endsOf', () => {
  // A left hand's URDF is no right hand's: one choice put on every follower is the wrong hand on one of them.
  it('gives each follower the end effector saved for it, a hand on one arm and the shipped gripper on the other', () => {
    const inertial = { mass_kg: 0, com_m: [0, 0, 0], inertia_kgm2: [0, 0, 0, 0, 0, 0] }
    const hand = { external: { can_ids: [0x30], inertial, urdf: '<robot name="left_hand"/>' } }
    const shipped = { family: 'anvil-gripper', version: 1, urdf: null }
    const saved = {
      robot: { arms: [arm('left', 'follower', 2, 48, hand), arm('right', 'follower', 2, 48, shipped)] },
    } as unknown as WorkcellWire
    const ends = endsOf(saved)
    expect(ends.perArm).toBe(true)
    expect([endOf(ends, 'left').kind, endOf(ends, 'right').kind]).toEqual(['code', 'shipped'])

    // On the preset's arms again: the hand on the left alone, keeping the CAN IDs saved for it.
    const preset = [arm('left', 'follower', 2, 40, shipped), arm('right', 'follower', 2, 40, shipped)]
    const uploaded = {
      ...endOf(ends, 'left'),
      gripper: { external: { can_ids: [], inertial, urdf: hand.external.urdf } },
    }
    const arms = withEnds(preset, saved, (one) => (one.name === 'left' ? uploaded : endOf(ends, one.name)))
    expect(arms.map((one) => one.description.gripper)).toEqual([hand, shipped])
  })
})
