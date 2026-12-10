import { useEffect, useMemo, useRef, useState } from 'react'

import { call, client, type Schemas } from '@/api/client'
import { useSimScenes } from '@/api/scenes'
import {
  presets as fetchPresets,
  presetControl,
  FAMILY_ORDER,
  SHIPPED_END,
  endChoiceOf,
  endKindOf,
  isUploaded,
  urdfOf,
  withEnds,
  savedWorkcell,
  type ArmWire,
  type CameraConfig,
  type Control,
  type Drives,
  type EndChoice,
  type Mode,
  type Preset,
  type WorkcellWire,
} from '@/api/workcell'
import { useAction } from '@/lib/useAction'
import { simCameras } from '@/pages/settings/cameraPicks'

type Report = Schemas['Report']

/** What the fit check of one candidate came to: the readiness report, or why the backend would not run it. */
type CheckResult = { report: Report } | { refused: unknown }

/** The robot and control a choice starts from, and whether a policy drives beside the control; a `null` control is the
 * policy alone. */
export interface Start {
  robot: string | null
  control: Control | null
  policy?: boolean
}

/**
 * What the followers end in: one choice for all of them, or, `perArm`, one each by the arm's name, an arm with none of
 * its own yet taking the one for all.
 */
export interface Ends {
  perArm: boolean
  all: EndChoice
  byArm: Record<string, EndChoice>
}

/** Whether two choices put the same end effector on an arm: the same kind, and for an uploaded one the same URDF. */
export function sameEnd(a: EndChoice, b: EndChoice): boolean {
  const urdf = (choice: EndChoice) => (choice.gripper === null ? null : urdfOf(choice.gripper))
  return a.kind === b.kind && urdf(a) === urdf(b)
}

/** What `saved`'s followers end in: one choice where they all end alike, each its own where they differ. */
export function endsOf(saved: WorkcellWire | null): Ends {
  const followers = saved?.robot.arms.filter((arm) => arm.role === 'follower') ?? []
  const all = followers[0] ? endChoiceOf(followers[0]) : SHIPPED_END
  return {
    perArm: followers.some((arm) => !sameEnd(endChoiceOf(arm), all)),
    all,
    byArm: Object.fromEntries(followers.map((arm) => [arm.name, endChoiceOf(arm)])),
  }
}

/** What the arm named `arm` ends in under `ends`. */
export function endOf(ends: Ends, arm: string): EndChoice {
  return ends.perArm ? (ends.byArm[arm] ?? ends.all) : ends.all
}

/** Who drives, as `start` says it. */
function drivesOf(start: Start | null): Drives {
  return start?.control === null ? 'policy' : start?.policy === true ? 'both' : 'teleop'
}

// The presets, fetched once per page load: they are compiled into the SDK and do not change while it runs.
let presetsOnce: Promise<Preset[]> | null = null

/** Every preset the SDK ships, fetched once per page load; asked again after a failure. */
export function sharedPresets(): Promise<Preset[]> {
  presetsOnce ??= fetchPresets().catch((error: unknown) => {
    presetsOnce = null
    throw error
  })
  return presetsOnce
}

/**
 * A robot and a control, which name a preset, whether Activate brings it up in the sim or on the hardware and the scene
 * the sim stands it in, checked against the hardware while the robot is down, and applied by saving that preset as the
 * workcell with the saved cameras and what of the saved robot still fits it (`keptOver`), the control as the driver
 * offered first, the scene for the next Activate, and switching to the sim or the hardware where `currentSim` is the other. `armsOf` places the preset's arms on this host's links first; without it they keep the preset's buses. No
 * check is asked of a preset `heldFor` holds, whose arms are not placed yet, nor in the sim, which has no motors.
 */
export function useModeChoice({
  current,
  initial,
  currentSim,
  initialSim,
  saved,
  robotDown,
  armsOf,
  heldFor,
}: {
  current: Mode | null
  initial: Start | null
  currentSim: boolean
  initialSim: boolean
  saved: WorkcellWire | null
  robotDown: boolean
  armsOf?: (preset: Preset) => ArmWire[]
  heldFor?: (preset: Preset) => boolean
}) {
  const [presets, setPresets] = useState<Preset[] | null>(null)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [robot, setRobot] = useState<string | null>(initial?.robot ?? null)
  // The teleop control, kept while the policy alone drives so choosing teleop again comes back to it.
  const [control, setControl] = useState<Control>(initial?.control ?? 'quest')
  const [drives, setDrives] = useState<Drives>(drivesOf(initial))
  const teleop = drives === 'policy' ? null : control
  // Whether a deployed policy runs with DAgger, kept while teleop drives, so choosing the policy picks it up again.
  const [keptDagger, setKeptDagger] = useState(false)
  const dagger = drives === 'teleop' ? keptDagger : drives === 'both'
  const [sim, setSim] = useState(initialSim)
  // What each follower ends in once it is changed here; until then, what the saved workcell says, whenever that is read.
  const [changedEnds, setEnds] = useState<Ends | null>(null)
  const ends = changedEnds ?? endsOf(saved)
  // The scene chosen: `null` is the robot's stand's; `undefined` until read.
  const [currentScene, setCurrentScene] = useState<string | null | undefined>(undefined)
  const [scene, setScene] = useState<string | null>(null)
  const [checks, setChecks] = useState<Record<string, CheckResult>>({})
  // The preset whose check is under way: one at a time, since the backend holds the robot down for each.
  const inFlight = useRef<string | null>(null)
  const apply = useAction()

  useEffect(() => {
    sharedPresets().then(setPresets, setLoadError)
    call(client.GET('/api/v1/preferences')).then(
      (preferences) => {
        setCurrentScene(preferences.sim_scene ?? null)
        setScene(preferences.sim_scene ?? null)
        setKeptDagger(preferences.dagger)
      },
      () => setCurrentScene(null)
    )
  }, [])

  // By family, then the newest version first, so with nothing detected the first robot is the newest of the first family.
  const robots = useMemo(() => {
    const byRobot = new Map<string, Mode>()
    for (const preset of presets ?? []) byRobot.set(preset.mode.robot, preset.mode)
    const rank = (family: string) =>
      FAMILY_ORDER.includes(family) ? FAMILY_ORDER.indexOf(family) : FAMILY_ORDER.length
    return [...byRobot.values()].sort(
      (a, b) => rank(a.family) - rank(b.family) || b.version - a.version || a.followers - b.followers
    )
  }, [presets])

  const chosenRobot = robot ?? robots[0]?.robot ?? null
  const presetOf = (robotKey: string | null, controlId: Control | null) =>
    presets?.find((preset) => preset.mode.robot === robotKey && preset.mode.control === presetControl(controlId))
  const preset = presetOf(chosenRobot, teleop)
  // The scenes the sim offers the robot being chosen, not the one saved, which a fresh install has none of.
  const scenes = useSimScenes(preset?.wire.robot.stand)
  const placedArms = preset && armsOf ? armsOf(preset) : preset?.wire.robot.arms
  const arms = placedArms && withEnds(placedArms, saved, (arm) => endOf(ends, arm.name))
  const followers = (placedArms ?? []).filter((arm) => arm.role === 'follower')
  const placed = preset && arms ? { ...preset.wire, robot: { ...preset.wire.robot, arms } } : null
  // The saved cameras stay: a mode is the arms and how they are driven, not what looks at them.
  const candidate = placed ? { ...keptOver(placed, saved), cameras: saved?.cameras ?? placed.cameras } : null
  // A check is of the preset with its arms where they were placed, so moving one asks again.
  const key = preset && arms ? `${preset.name} ${JSON.stringify(arms.map(busOf))}` : null
  const unchanged =
    current !== null &&
    sim === currentSim &&
    (!sim || scene === currentScene) &&
    current.robot === chosenRobot &&
    current.control === teleop &&
    current.policy === (drives !== 'teleop') &&
    JSON.stringify(followerGrippers(saved?.robot.arms ?? [])) === JSON.stringify(followerGrippers(arms ?? [])) &&
    (armsOf === undefined || JSON.stringify(saved?.robot.arms.map(busOf)) === JSON.stringify(arms?.map(busOf)))
  const result = key === null ? undefined : checks[key]
  const held = !sim && preset !== undefined && heldFor !== undefined && heldFor(preset)

  useEffect(() => {
    if (key === null || !candidate || !robotDown || sim || held || key in checks || inFlight.current !== null) return
    const name = key
    inFlight.current = name
    const done = (checked: CheckResult) => {
      inFlight.current = null
      setChecks((results) => ({ ...results, [name]: checked }))
    }
    call(client.POST('/api/v1/workcell/check', { body: candidate })).then(
      (report) => done({ report }),
      (refused: unknown) => done({ refused })
    )
    // `candidate` is rebuilt every render; `key` says when it is a different one.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, robotDown, sim, held, checks])

  function recheck() {
    if (key === null) return
    setChecks((results) => {
      const rest = { ...results }
      delete rest[key]
      return rest
    })
  }

  /** Saves the chosen mode; whether it was saved, else `apply.error` says why not. */
  async function applyMode(): Promise<boolean> {
    if (!placed || !preset) return false
    return apply.run('apply', async () => {
      // First, so a robot brought up meanwhile refuses the whole mode rather than half of it.
      if (sim !== currentSim) await call(client.PUT('/api/v1/robot/sim', { body: { sim } }))
      // Read again rather than taken from when the page loaded, so what was set up since is what is kept.
      const now = await savedWorkcell()
      const kept = (now?.cameras ?? placed.cameras) as CameraConfig[]
      const workcell = keptOver(placed, now)
      const links = await call(client.POST('/api/v1/workcell/camera-links', { body: workcell.robot }))
      // In the sim, a robot with no camera yet gets every one it carries, so it shows what a real one would.
      const cameras = sim && kept.length === 0 ? simCameras(links) : camerasFor(kept, links)
      await call(client.PUT('/api/v1/workcell', { body: { ...workcell, cameras } }))
      // A driver's options are its own: switching drivers starts the new one on its defaults.
      const patch =
        current?.control === control
          ? { driver: control, drives, dagger }
          : { driver: control, drives, dagger, options: null }
      // Only in the sim, and then as chosen, so the hardware chosen keeps the scene the sim last stood the robot in.
      const sceneChange = sim && scene !== currentScene ? { sim_scene: scene } : {}
      await call(client.PATCH('/api/v1/preferences', { body: { ...patch, ...sceneChange } }))
      if (sim) setCurrentScene(scene)
    })
  }

  /** Starts the robot, control and drives over from `start`, as `initial` does: what a survey found, once it answers. */
  function preselect(start: Start) {
    setRobot(start.robot)
    setControl(start.control ?? 'quest')
    setDrives(drivesOf(start))
  }

  /** Sets what the follower named `arm` ends in, or every follower while they all end alike. */
  function setEnd(arm: string, end: EndChoice) {
    setEnds(ends.perArm ? { ...ends, byArm: { ...ends.byArm, [arm]: end } } : { ...ends, all: end })
  }

  /** Lets each follower end in its own, starting each from what they all ended in; or brings them back to the first's. */
  function setPerArm(perArm: boolean) {
    const first = followers[0]
    setEnds(
      perArm
        ? { ...ends, perArm, byArm: Object.fromEntries(followers.map((arm) => [arm.name, ends.all])) }
        : { ...ends, perArm, all: first ? endOf(ends, first.name) : ends.all }
    )
  }

  // An uploaded kind chosen for a follower before anything is uploaded for it: nothing to put on that arm yet.
  const endMissing = followers.some((arm) => {
    const end = endOf(ends, arm.name)
    return isUploaded(end.kind) && end.gripper === null
  })
  const checking = robotDown && !sim && !held && key !== null && result === undefined
  const failed = !sim && result !== undefined && 'report' in result && !result.report.ok

  return {
    presets,
    loadError,
    robots,
    chosenRobot,
    setRobot,
    preselect,
    control,
    setControl,
    drives,
    setDrives,
    dagger,
    sim,
    setSim,
    followers,
    arms,
    ends,
    setEnd,
    setPerArm,
    endMissing,
    scenes,
    scene,
    setScene,
    presetOf,
    preset,
    unchanged,
    result,
    held,
    checking,
    failed,
    recheck,
    apply,
    applyMode,
  }
}

export type ModeChoice = ReturnType<typeof useModeChoice>

/**
 * The cameras kept across a change of robot to one whose camera links are `links`: one on a link the new robot lacks
 * stays on its device, on no link, and one the sim rendered from that link, on no device, goes with it.
 */
export function camerasFor(cameras: CameraConfig[], links: string[]): CameraConfig[] {
  return cameras.flatMap((camera) => {
    if (camera.link === null || links.includes(camera.link)) return [camera]
    return camera.device === '' ? [] : [{ ...camera, link: null }]
  })
}

/**
 * `placed`, a preset with its arms placed, keeping what of `saved` still fits it, so a mode on the same robot changes
 * nothing about it: each arm of the same name, role and build keeps its description, but for its gripper where it is
 * another kind or an uploaded one; on arms of the same build on the same stand, each unit keeps its mount, the lift its
 * height, and the robot its URDF; the keep-out boxes stay, as the table did.
 */
export function keptOver(placed: WorkcellWire, saved: WorkcellWire | null): WorkcellWire {
  if (saved === null) return placed
  const build = (arm: ArmWire) => `${arm.description.family}/v${arm.description.version}`
  const arms = placed.robot.arms.map((arm) => {
    const kept = saved.robot.arms.find(
      (candidate) => candidate.name === arm.name && candidate.role === arm.role && build(candidate) === build(arm)
    )
    if (kept === undefined) return arm
    // An uploaded end effector is the one chosen, not the one saved, which may be an older upload.
    const kind = endKindOf(arm)
    const gripper = !isUploaded(kind) && endKindOf(kept) === kind ? kept.description.gripper : arm.description.gripper
    return { ...arm, description: { ...kept.description, gripper } }
  })
  const keepOut = saved.keep_out ?? placed.keep_out
  const [placedArm, savedArm] = [placed.robot.arms[0], saved.robot.arms[0]]
  // A mount is stated in its stand's frame, so another stand's are its own, not these carried over.
  if (!placedArm || !savedArm || build(placedArm) !== build(savedArm) || saved.robot.stand !== placed.robot.stand) {
    return { ...placed, keep_out: keepOut, robot: { ...placed.robot, arms } }
  }
  // A mount is the robot's unit standing somewhere, told apart by the prefix its links take.
  const mounts = placed.robot.mounts.map(
    (mount) => saved.robot.mounts.find((one) => one.prefix === mount.prefix) ?? mount
  )
  const robot = { ...placed.robot, urdf: saved.robot.urdf, mounts, lift_raised_m: saved.robot.lift_raised_m, arms }
  return { ...placed, keep_out: keepOut, robot }
}

/** What of an arm saving it changes, and checking it asks again for: its name, the bus it is declared on, whether
 * someone put it there, and the gripper it ends in. */
function busOf(arm: ArmWire) {
  return [arm.name, arm.bus, arm.bus_overridden ?? false, gripperOf(arm)]
}

/** The gripper `arm` ends in as choosing a mode tells them apart: its kind, and a custom one whole, so uploading it
 * again changed is a change. */
function gripperOf(arm: ArmWire) {
  const kind = endKindOf(arm)
  return isUploaded(kind) ? JSON.stringify(arm.description.gripper) : kind
}

/** The gripper each follower among `arms` ends in, as `gripperOf` tells them apart. */
function followerGrippers(arms: ArmWire[]) {
  return arms.filter((arm) => arm.role === 'follower').map(gripperOf)
}
