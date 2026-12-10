import type { Schemas } from '@/api/client'
import { drivenGripperOf, type ArmWire, type WorkcellWire } from '@/api/workcell'

type HardwareReport = Schemas['HardwareReport']
/** What put an arm on its link. An interface's name is no more than a `guess` to whoever cabled the arms, so it is one
 * here, for someone to confirm, as is the port an arm was moved to by another taking its own. */
export type PlacedBy = Exclude<Schemas['DetectedArm']['placed_by'], 'link_name'>

/** Where one arm of a preset is on this host, and what put it there: `null` for someone. `couldBeOn` is every link the
 * survey says it could be on, `null` for any. */
export interface ArmLink {
  arm: string
  link: string | null
  placedBy: PlacedBy | null
  couldBeOn: string[] | null
}

/** The link a declared bus names on this host: the link by that name, or the one whose name stands for it. */
function linkFor(bus: string, hardware: HardwareReport): string | null {
  const links = hardware.interfaces ?? []
  return (
    (links.find((link) => link.interface === bus) ?? links.find((link) => link.named_for === bus))?.interface ?? null
  )
}

/** A link per arm, by the arm's name: `null` for an arm taken off its link by another put there. */
export type Edits = Record<string, string | null>

/** What someone matching a preset's arms to this host's links has come to: the link of each arm moved, the arms they
 * said the link of, or that what they said left one link for, and the links they said carry none of the arms. */
export interface Matching {
  edits: Edits
  said: string[]
  ruledOut: string[]
}

export const UNMATCHED: Matching = { edits: {}, said: [], ruledOut: [] }

/**
 * Each arm of the preset `name`, `wire`, on a link: as the survey placed it where it detected this preset, else on the
 * link its declared bus names. Over that, `saved` is where the saved workcell has them, as `savedEdits` reads it, and
 * `matching` where someone has put them since.
 */
export function armLinks(
  name: string,
  wire: WorkcellWire,
  hardware: HardwareReport,
  saved: Edits,
  matching: Matching
): ArmLink[] {
  const detected = hardware.presets?.find((preset) => preset.name === name)
  return wire.robot.arms.map((arm) => {
    const placed = detected?.arms.find((found) => found.arm === arm.name)
    const link = placed?.interface ?? linkFor(arm.bus, hardware)
    const stated = placed?.placed_by ?? (link === null ? null : 'guess')
    const placedBy = stated === 'link_name' ? 'guess' : stated
    const couldBeOn = except(placed?.could_be_on ?? null, matching.ruledOut, hardware)
    const moved = arm.name in matching.edits
    const edit = moved ? matching.edits[arm.name] : saved[arm.name]
    // A guess someone kept is no longer a guess.
    if (edit === undefined || (edit === link && placedBy !== 'guess')) {
      return { arm: arm.name, link, placedBy, couldBeOn }
    }
    // An arm moved to a port by another put on its own is there on nobody's word: a guess, for someone to confirm.
    const unsaid = moved && edit !== null && !matching.said.includes(arm.name)
    return { arm: arm.name, link: edit, placedBy: unsaid ? 'guess' : null, couldBeOn }
  })
}

/** The links of `couldBeOn`, `null` being any with motors, but for those `ruledOut`. */
function except(couldBeOn: string[] | null, ruledOut: string[], hardware: HardwareReport): string[] | null {
  if (ruledOut.length === 0) return couldBeOn
  const withMotors = (hardware.interfaces ?? []).filter((link) => link.motors.length > 0).map((link) => link.interface)
  return (couldBeOn ?? withMotors).filter((link) => !ruledOut.includes(link))
}

/** `matching` with `arm` said to be on `link`, a link ruled out no longer, and whichever arm was on it moved to where
 * `arm` was, off any link where `arm` was on none, and said to be nowhere any more. */
export function assign(links: ArmLink[], matching: Matching, arm: string, link: string): Matching {
  const edits = { ...matching.edits, [arm]: link }
  const from = links.find((found) => found.arm === arm)?.link ?? null
  const other = links.find((found) => found.arm !== arm && found.link === link)
  if (other) edits[other.arm] = from
  const said = [...matching.said.filter((name) => name !== arm && name !== other?.arm), arm]
  return { edits, said, ruledOut: matching.ruledOut.filter((port) => port !== link) }
}

/** `matching` with every arm the survey only guessed kept where it is, said by someone. */
export function confirmGuesses(links: ArmLink[], matching: Matching): Matching {
  const guessed = links.filter((found) => found.placedBy === 'guess')
  const edits = { ...matching.edits, ...Object.fromEntries(guessed.map((found) => [found.arm, found.link])) }
  return { ...matching, edits, said: [...new Set([...matching.said, ...guessed.map((found) => found.arm)])] }
}

/**
 * Where the saved workcell, the preset `name`, has each arm the survey would place elsewhere: an arm someone set on a
 * port by hand, or one saved off where the survey places it. Records and an only port place an arm anyway.
 */
export function savedEdits(name: string, saved: WorkcellWire, hardware: HardwareReport): Edits {
  const detected = hardware.presets?.find((preset) => preset.name === name)
  const edits: Edits = {}
  for (const arm of saved.robot.arms) {
    const link = linkFor(arm.bus, hardware)
    const placed = detected?.arms.find((found) => found.arm === arm.name)
    const certain = placed?.placed_by === 'records' || placed?.placed_by === 'only'
    // A port set by hand outranks the records, as it does when the robot comes up.
    const kept = arm.bus_overridden === true || (!certain && placed?.interface !== link)
    if (link !== null && kept) edits[arm.name] = link
  }
  return edits
}

/** The interface `arm` is on: the one the robot drives it on while up, else the one its declared bus names. */
export function portOf(arm: ArmWire, hardware: HardwareReport | undefined): string | null {
  if (hardware === undefined) return null
  return hardware.links?.find((link) => link.arm === arm.name)?.interface ?? linkFor(arm.bus, hardware)
}

/**
 * The preset's arms as saving them states them, as the matching shows them. An arm someone put on a port, or one the
 * survey only guessed, is set there by hand, which outranks what its drives are flashed as, so what was shown is what
 * runs. Any other keeps its declared bus where that names its link on this host, and names the link where it does not:
 * one placed by its records too, since the survey reads a role where bringing up a robot with no leaders reads none.
 */
export function placedArms(wire: WorkcellWire, links: ArmLink[], hardware: HardwareReport): ArmWire[] {
  return wire.robot.arms.map((arm) => {
    const placed = links.find((found) => found.arm === arm.name)
    if (placed?.link && (placed.placedBy === null || placed.placedBy === 'guess')) {
      return { ...arm, bus: placed.link, bus_overridden: true }
    }
    if (!placed?.link) return arm
    const bus = linkFor(arm.bus, hardware) === placed.link ? arm.bus : placed.link
    return { ...arm, bus }
  })
}

/**
 * `arm` put on `link`, as `assign` does, and then what follows from it, as `infer` says: told the left follower, the
 * right one is on the other follower's port.
 */
export function assignAndInfer(
  links: ArmLink[],
  matching: Matching,
  ports: string[],
  arm: string,
  link: string
): { matching: Matching; next: string | null } {
  return infer(links, assign(links, matching, arm, link), ports)
}

/**
 * `link` said to carry none of the arms, as a leader's does under the Quest: the arm shown there, said or not, is moved
 * to the first port of `ports` left that it could be on and no arm is on, a guess again, or off any where none is left,
 * and then what follows from that, as `infer` says.
 */
export function ruleOut(
  links: ArmLink[],
  matching: Matching,
  ports: string[],
  link: string
): { matching: Matching; next: string | null } {
  const ruledOut = [...matching.ruledOut.filter((port) => port !== link), link]
  const shown = links.find((found) => found.link === link)
  if (shown === undefined) return infer(links, { ...matching, ruledOut }, ports)
  const free = ports.find(
    (port) =>
      !ruledOut.includes(port) &&
      !links.some((found) => found.link === port) &&
      (shown.couldBeOn?.includes(port) ?? true)
  )
  const edits = { ...matching.edits, [shown.arm]: free ?? null }
  return infer(links, { edits, said: matching.said.filter((name) => name !== shown.arm), ruledOut }, ports)
}

/**
 * `matching` with each arm nobody has said put on the one port of `ports`, those with motors, left that it could be on
 * and no other arm left could, which counts as said. `next` is the port to ask about after: the one an arm still to say
 * is on, where it could be, else the first one any of them could be on; `null` once every arm is said.
 */
function infer(links: ArmLink[], matching: Matching, ports: string[]): { matching: Matching; next: string | null } {
  let now = matching
  for (;;) {
    const { edits, said, ruledOut } = now
    const placed = links.map((found) => ({ ...found, link: found.arm in edits ? edits[found.arm]! : found.link }))
    const taken = placed.filter((found) => said.includes(found.arm)).map((found) => found.link)
    const open = ports.filter((port) => !taken.includes(port) && !ruledOut.includes(port))
    const unsaid = placed.filter((found) => !said.includes(found.arm))
    const openFor = (found: ArmLink) => open.filter((port) => found.couldBeOn?.includes(port) ?? true)
    const forced = unsaid.find((found) => {
      const only = openFor(found)
      return only.length === 1 && unsaid.filter((other) => openFor(other).includes(only[0]!)).length === 1
    })
    if (forced === undefined) {
      const shown = unsaid.find((found) => found.link !== null && openFor(found).includes(found.link))
      const anyOpen = open.find((port) => unsaid.some((found) => openFor(found).includes(port)))
      return { matching: now, next: shown?.link ?? anyOpen ?? null }
    }
    now = assign(placed, now, forced.arm, openFor(forced)[0]!)
  }
}

/**
 * How many motors of the arm a surveyed interface's motors make did not answer, counted against `arm`, the workcell's
 * arm on that interface, where there is one: a motor the workcell's arm does not have, the gripper's under an external
 * gripper, is not one it is short of.
 */
export function missingMotors(port: Schemas['SurveyedInterface'], arm: ArmWire | undefined): number {
  const missing = port.identified?.candidates[0]?.missing ?? []
  if (arm === undefined) return missing.length
  const own = [...arm.description.joints.map((joint) => joint.motor), drivenGripperOf(arm)?.joint.motor]
  return missing.filter((motor) => own.includes(motor)).length
}
