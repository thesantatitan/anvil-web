import type { Mode } from '@/api/workcell'

/** One level of the robot choice changed: its family, its version or how many arms it stands. */
export type RobotChange = { family: string } | { version: number } | { followers: number }

/**
 * The robot a change lands on, keeping as much of `current` as the presets allow. A family lands on the robot
 * `detected` on the buses where that is the family's, else its first of the same arrangement, else its first: a
 * version is a family's own, an OpenYAM's the way its base plate lies, and says nothing of another family's. A version
 * or an arrangement keeps the other where a robot has both.
 */
export function pickRobot(
  robots: Mode[],
  current: Mode | undefined,
  change: RobotChange,
  detected: Mode | undefined
): Mode | undefined {
  if ('family' in change) {
    if (detected?.family === change.family) return detected
    const family = robots.filter((robot) => robot.family === change.family)
    return family.find((robot) => robot.followers === current?.followers) ?? family[0]
  }
  const family = robots.filter((robot) => robot.family === current?.family)
  if ('version' in change) {
    const version = family.filter((robot) => robot.version === change.version)
    return version.find((robot) => robot.followers === current?.followers) ?? version[0]
  }
  const arrangement = family.filter((robot) => robot.followers === change.followers)
  return arrangement.find((robot) => robot.version === current?.version) ?? arrangement[0]
}

/** The distinct values `of` takes over `robots`, ascending. */
export function levels(robots: Mode[], of: (robot: Mode) => number): number[] {
  return [...new Set(robots.map(of))].sort((a, b) => a - b)
}
