import { defaultArgument, parseBinding } from '@/api/teleop'
import type { TuningProfile } from '@/api/tuning'

import type { AnnotationPreset } from './Annotations'

/** What a way of working a control still has to be told: whose controller, which arms, which profile. */
export type Asks = 'hand' | 'outcome' | 'arms' | 'factor' | 'reach' | 'profile' | 'annotation'

/**
 * One way a button works a control: the action it binds as `GET /quest/config` lists it, with the argument that way
 * always carries, or what it asks for.
 */
export interface Way {
  verb: string
  fixed?: string
  asks?: Asks
  label: string
  /** What one press does, as a sentence. */
  does: string
}

/** One thing a button can work, however many actions the SDK spells its ways with. */
export interface Control {
  id: string
  title: string
  help: string
  ways: Way[]
}

export interface ControlGroup {
  title: string
  controls: Control[]
}

/** What an argument's numbers stand for, by name. */
export interface Named {
  profiles: TuningProfile[]
  presets: AnnotationPreset[]
  /** How many arms follow: with one, a lock's arms go unsaid. */
  followers: number
}

/**
 * The three ways a button works a switch. The SDK spells each two-state setting as on, off and toggle so a button
 * pressed over and over can flip it or keep setting it; here that is one control worked one of three ways.
 */
function switched(toggle: string, on: string, off: string, asks?: Asks): Way[] {
  return [
    { verb: toggle, asks, label: 'Toggle', does: 'Flips it: on when it is off, off when it is on.' },
    { verb: on, asks, label: 'On', does: 'Turns it on. Pressed again, it stays on.' },
    { verb: off, asks, label: 'Off', does: 'Turns it off. Pressed again, it stays off.' },
  ]
}

// Actions the SDK has that the page does not offer: marking an episode a success or a failure after the fact, where a
// button that stops one already says how it went.
const UNOFFERED = new Set(['mark_success', 'mark_failure'])

const GROUPS: ControlGroup[] = [
  {
    title: 'Recording',
    controls: [
      {
        id: 'recording',
        title: 'Recording',
        help: 'Starts and stops an episode: the arms and every camera, from one press to the next.',
        ways: [
          {
            verb: 'toggle_recording',
            asks: 'outcome',
            label: 'Start / stop',
            does: 'Starts an episode when none is recording, else stops the one that is.',
          },
          { verb: 'record_start', label: 'Start', does: 'Starts an episode.' },
          { verb: 'record_stop', asks: 'outcome', label: 'Stop', does: 'Stops the episode being recorded.' },
        ],
      },
      {
        id: 'annotate',
        title: 'Pin an annotation',
        help: 'Pins one of your annotations to this moment of the episode being recorded.',
        ways: [{ verb: 'annotate', asks: 'annotation', label: 'Pin', does: 'Pins the annotation to now.' }],
      },
    ],
  },
  {
    title: 'Motion',
    controls: [
      {
        id: 'recenter',
        title: 'Recenter forward',
        help: "Takes the way a controller points, flattened to the floor, as the robot's forward. Only the world motion frame reads it.",
        ways: [
          { verb: 'recenter', asks: 'hand', label: 'Recenter', does: 'Sets forward to where the controller points.' },
        ],
      },
      {
        id: 'frame',
        title: 'Motion frame',
        help: "Whose axes your hand's motion is read in: the gripper's own, or the world's.",
        ways: [
          { verb: 'toggle_motion_frame', label: 'Swap', does: 'Swaps between the gripper frame and the world frame.' },
          {
            verb: 'set_motion_frame',
            fixed: 'gripper',
            label: 'Gripper',
            does: "Moves follow the gripper's own axes, whichever way it points.",
          },
          {
            verb: 'set_motion_frame',
            fixed: 'world',
            label: 'World',
            does: 'Up is up and forward is forward, whichever way the gripper faces.',
          },
        ],
      },
      {
        id: 'reach',
        title: 'Reach scale',
        help: "How far your hand's motion carries the arm. Rotation is never scaled.",
        ways: [
          {
            verb: 'scale',
            asks: 'factor',
            label: 'Multiply by',
            does: 'Multiplies the reach each press. 1.25 and 0.8 are one step up and one down, and undo each other.',
          },
          {
            verb: 'set_scale',
            asks: 'reach',
            label: 'Set to',
            does: 'Sets the reach to this, wherever the steps have taken it.',
          },
        ],
      },
      {
        id: 'velocity',
        title: 'Velocity feed-forward',
        help: 'Smoother, less sluggish following of fast hand moves.',
        ways: switched('toggle_velocity', 'velocity_on', 'velocity_off'),
      },
    ],
  },
  {
    title: 'Arms',
    controls: [
      {
        id: 'rehome',
        title: 'Return to home pose',
        help: 'Brings the arms back to their home pose.',
        ways: [{ verb: 'rehome', label: 'Home', does: 'Sends the arms to their home pose.' }],
      },
      {
        id: 'controller',
        title: 'Controller drives',
        help: 'Whether a controller may drive its arm at all. Off, the arm stays put however far the grip is squeezed.',
        ways: switched('toggle_controller', 'controller_on', 'controller_off', 'hand'),
      },
      {
        id: 'rigid',
        title: 'Arms rigid',
        help: 'Locks the two arms to each other, so both move as one. Needs two arms.',
        ways: switched('toggle_rigid', 'rigid_on', 'rigid_off'),
      },
      {
        id: 'axis_lock',
        title: 'Axis lock',
        help: 'Holds an arm to the axes chosen for it under Axis lock on this page.',
        ways: switched('toggle_axis_lock', 'axis_lock_on', 'axis_lock_off', 'arms'),
      },
      {
        id: 'profile',
        title: 'Tuning profile',
        help: 'Retunes the arms to a profile saved under Gains: stiffer or gentler.',
        ways: [{ verb: 'switch_profile', asks: 'profile', label: 'Switch', does: 'Switches to the profile.' }],
      },
    ],
  },
  {
    title: 'Policy',
    controls: [
      {
        id: 'take_over',
        title: 'Take over from the policy',
        help: 'Who drives while a policy runs: it, or you with the controllers.',
        ways: [
          {
            verb: 'take_over',
            label: 'Toggle',
            does: 'Takes the arms over from the policy, or hands them back when you have them.',
          },
          { verb: 'take_arms', label: 'Take over', does: 'Takes the arms over. Pressed again, you keep them.' },
          { verb: 'hand_back', label: 'Hand back', does: 'Hands the arms back to the policy.' },
        ],
      },
    ],
  },
]

/**
 * The controls a button can work, of the actions this SDK offers: a way it does not offer is left out, and an action
 * no control here knows is offered under its own name, so a newer SDK's stay bindable, but for those in `UNOFFERED`.
 */
export function controlGroups(actions: string[]): ControlGroup[] {
  const groups = GROUPS.map((group) => ({
    title: group.title,
    controls: group.controls
      .map((control) => ({ ...control, ways: control.ways.filter((way) => actions.includes(way.verb)) }))
      .filter((control) => control.ways.length > 0),
  })).filter((group) => group.controls.length > 0)
  const known = new Set(GROUPS.flatMap((group) => group.controls.flatMap((control) => control.ways.map((w) => w.verb))))
  const other = actions
    .filter((verb) => !known.has(verb) && !UNOFFERED.has(verb))
    .map((verb) => ({ id: verb, title: verb, help: '', ways: [{ verb, label: verb, does: '' }] }))
  return other.length > 0 ? [...groups, { title: 'Other', controls: other }] : groups
}

/** The control and the way `binding` works it, with the argument it carries; `null` for none of `groups`'. */
export function boundOf(
  binding: string | null,
  groups: ControlGroup[]
): { control: Control; way: Way; argument: string | null } | null {
  if (binding === null) return null
  const { verb, argument } = parseBinding(binding)
  for (const control of groups.flatMap((group) => group.controls)) {
    const ways = control.ways.filter((candidate) => candidate.verb === verb)
    // A way with a fixed argument is told from its siblings by it; a binding that names none is the first of them.
    const way = ways.find((candidate) => candidate.fixed === undefined || candidate.fixed === argument) ?? ways[0]
    if (way !== undefined) return { control, way, argument }
  }
  return null
}

/** The binding that works a control `way` with `argument`, as the binding table spells it. */
export function bindingOf(way: Way, argument: string | null): string {
  const carried = way.fixed ?? argument
  return carried === null ? way.verb : `${way.verb}:${carried}`
}

/**
 * The argument `way` is bound with when it is picked for `button`, keeping `kept`, what the binding before it carried,
 * where that way asked the same: a recording stop's outcome stays through start / stop to stop. `undefined` where the
 * way asks for something that does not exist yet, a profile or an annotation with none saved.
 */
export function firstArgument(way: Way, button: string, named: Named, kept?: { asks?: Asks; argument: string | null }) {
  if (way.asks !== undefined && kept?.asks === way.asks) return kept.argument
  if (way.asks === 'profile') return named.profiles[0] === undefined ? undefined : String(named.profiles[0].id)
  if (way.asks === 'annotation') return named.presets[0] === undefined ? undefined : String(named.presets[0].id)
  return defaultArgument(way.verb, button)
}

const HANDS: Record<string, string> = { left: 'left controller', right: 'right controller' }
const ARMS: Record<string, string> = { left: 'left arm', right: 'right arm', both: 'both arms' }
const OUTCOMES: Record<string, string> = { success: 'as success', failure: 'as failure' }

/** The arms an axis lock action locks: an older app's binding names the lock after them, and only the arms are read. */
export function lockedArms(argument: string | null): string {
  return (argument ?? 'left').split(':')[0]!
}

/** What an argument says, in the page's words; `null` where there is nothing to say. */
function argumentText(asks: Asks | undefined, argument: string | null, named: Named): string | null {
  switch (asks) {
    case 'hand':
      return HANDS[argument ?? 'left'] ?? argument
    case 'arms':
      return named.followers > 1 ? (ARMS[lockedArms(argument)] ?? argument) : null
    case 'outcome':
      return OUTCOMES[argument ?? ''] ?? null
    case 'factor':
      return `× ${argument ?? '—'}`
    case 'reach':
      return `= ${argument ?? '—'}`
    case 'profile':
      return named.profiles.find((profile) => String(profile.id) === argument)?.name ?? `profile ${argument} (deleted)`
    case 'annotation': {
      const preset = named.presets.find((candidate) => String(candidate.id) === argument)
      if (preset === undefined) return `annotation ${argument} (deleted)`
      return preset.value ? `${preset.key}: ${preset.value}` : preset.key
    }
    default:
      return null
  }
}

/**
 * A binding in a few words, for the button it is on: the control, then how it is worked and on what, `Recording` and
 * `start / stop · as success`. A binding no control knows reads as it is spelled.
 */
export function summaryOf(
  binding: string | null,
  groups: ControlGroup[],
  named: Named
): { title: string; detail: string } {
  if (binding === null) return { title: 'Nothing', detail: '' }
  const bound = boundOf(binding, groups)
  if (bound === null) return { title: binding, detail: '' }
  const { control, way, argument } = bound
  // A number says how the reach is worked by itself, and a control worked one way has no way to name.
  const numbered = way.asks === 'factor' || way.asks === 'reach'
  const how = control.ways.length > 1 && !numbered ? way.label.toLowerCase() : null
  const detail = [how, argumentText(way.asks, argument, named)].filter((part) => part !== null).join(' · ')
  return { title: control.title, detail }
}
