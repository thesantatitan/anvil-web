import { call, client, type Schemas } from './client'

export type Limits = Schemas['MotionLimits']
export type ArmLimits = Schemas['ArmMotionLimits']
export type JointLimits = Schemas['JointMotionLimits']
/** How fast one arm moves, as the page edits it and the backend takes it. */
export type ArmSpeeds = Schemas['ArmSpeedLimits']

export const loadLimits = () => call(client.GET('/api/v1/workcell/limits'))
export const saveSpeeds = (arms: ArmSpeeds[]) => call(client.PUT('/api/v1/workcell/limits', { body: { arms } }))

/** The speeds `limits` holds, an entry per arm: what an edit starts from. */
export function speedsOf(limits: Limits): ArmSpeeds[] {
  return limits.arms.map((arm) => ({
    max_dps: arm.joints.map((joint) => joint.max_dps),
    tcp_max_mps: arm.tcp_max_mps,
  }))
}

/** The speeds every arm of `limits` ships with; an arm that ships none keeps what it holds. */
export function defaultSpeeds(limits: Limits): ArmSpeeds[] {
  return limits.arms.map((arm) => ({
    max_dps: arm.joints.map((joint) => joint.default_max_dps ?? joint.max_dps),
    tcp_max_mps: arm.default_tcp_max_mps ?? arm.tcp_max_mps,
  }))
}

/**
 * The arms of `limits` that share one table, by their place in it: arms of one variant in one role whose limits are the
 * same, joint for joint, as a robot's arms are unless one was set apart. An edit to the table is an edit to each.
 */
export function groupsOf(limits: Limits): number[][] {
  const groups = new Map<string, number[]>()
  limits.arms.forEach((arm, index) => {
    const alike = JSON.stringify([arm.variant, arm.role, arm.joints, arm.tcp_max_mps, arm.default_tcp_max_mps])
    groups.set(alike, [...(groups.get(alike) ?? []), index])
  })
  return [...groups.values()]
}

/** How a speed limit stands against what its arm ships with and the most it may be. */
export type SpeedStanding =
  /** What the arm ships with, or an arm that ships nothing to compare with. */
  | 'default'
  | 'lowered'
  /** Above what the arm ships with: allowed, and worth a second look. */
  | 'raised'
  /** Faster than the joint's own top speed, which the backend refuses. */
  | 'past-top'
  /** Not a speed: nothing, zero or less. */
  | 'invalid'

export function speedStanding(value: number, shipped: number | null, top: number | null): SpeedStanding {
  if (!Number.isFinite(value) || value <= 0) return 'invalid'
  if (top !== null && value > top) return 'past-top'
  if (shipped === null || value === shipped) return 'default'
  return value > shipped ? 'raised' : 'lowered'
}

/** Whether two sets of speeds are the same, arm for arm. */
export function sameSpeeds(one: ArmSpeeds[], other: ArmSpeeds[]): boolean {
  return JSON.stringify(one) === JSON.stringify(other)
}
