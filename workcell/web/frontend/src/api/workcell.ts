import { ApiError, call, client, type Schemas } from './client'

/** One arm of a workcell's wire JSON (`ArmConfigWire`). */
export type ArmWire = Schemas['ArmConfigWire']

/**
 * A gripper the stack does not drive, as the wire states one in place of a description's: the customer's own, which
 * their code drives on the arm's bus on `can_ids`.
 */
export type ExternalGripper = Schemas['ExternalGripperWire']

/** A gripper the stack drives, as an arm's description states it. */
export type GripperWire = Schemas['GripperWire']

/** What an arm's description says it ends in: a gripper the stack drives, or `{external}` one the customer's code does. */
export type ArmGripper = ArmWire['description']['gripper']

/**
 * What a follower ends in: `shipped`, the gripper its arm ships with; `motor`, the customer's own end effector built on
 * our gripper motor; `code`, their own driven by their code; or `none`, nothing the stack drives or draws, at most CAN
 * IDs their code drives something on. The two the customer uploads, `motor` and `code`, carry their own URDF.
 */
export type EndKind = 'shipped' | 'motor' | 'code' | 'none'

/** What one follower is chosen to end in: its kind, and for an uploaded kind the end effector, `null` until one is. */
export interface EndChoice {
  kind: EndKind
  gripper: ArmGripper | null
}

/** The gripper every arm ships with, which nothing has to be chosen for. */
export const SHIPPED_END: EndChoice = { kind: 'shipped', gripper: null }

/** The external gripper `arm` carries; `null` for one the stack drives. */
export function externalGripperOf(arm: ArmWire): ExternalGripper | null {
  const gripper = arm.description.gripper
  return 'external' in gripper ? gripper.external : null
}

/** The gripper the stack drives on `arm`, as its description states it; `null` for an external one. */
export function drivenGripperOf(arm: ArmWire): GripperWire | null {
  const gripper = arm.description.gripper
  return 'external' in gripper ? null : gripper
}

/** The URDF `gripper` is read from, of either kind; none for a shipped one or one stated by its CAN IDs alone. */
export function urdfOf(gripper: ArmGripper): string | null | undefined {
  return 'external' in gripper ? gripper.external.urdf : gripper.urdf
}

/** Which kind of end effector `gripper` is: one carrying its own URDF is one the customer uploaded. */
export function endKindOfGripper(gripper: ArmGripper): EndKind {
  const uploaded = typeof urdfOf(gripper) === 'string'
  if ('external' in gripper) return uploaded ? 'code' : 'none'
  return uploaded ? 'motor' : 'shipped'
}

/** Which kind of end effector `arm` ends in. */
export function endKindOf(arm: ArmWire): EndKind {
  return endKindOfGripper(arm.description.gripper)
}

/** Whether `kind` is one the customer uploads, which carries its own URDF. */
export function isUploaded(kind: EndKind): boolean {
  return kind === 'motor' || kind === 'code'
}

/** What `arm` ends in, as a choice: its kind, and the end effector itself where the customer uploaded it. */
export function endChoiceOf(arm: ArmWire): EndChoice {
  const kind = endKindOf(arm)
  return { kind, gripper: isUploaded(kind) ? arm.description.gripper : null }
}

/**
 * `arms` as the preset ships them, each follower ending in what `choiceOf` says. An end effector the customer's code
 * drives, uploaded or none, keeps the CAN IDs the `saved` arm of the same name and model gives its own, which the page
 * never changes. An uploaded kind with nothing uploaded yet leaves the arm as it ships.
 */
export function withEnds(
  arms: ArmWire[],
  saved: WorkcellWire | null,
  choiceOf: (arm: ArmWire) => EndChoice
): ArmWire[] {
  return arms.map((arm) => {
    if (arm.role !== 'follower') return arm
    const { kind, gripper } = choiceOf(arm)
    if (kind === 'shipped' || (isUploaded(kind) && gripper === null)) return arm
    if (gripper !== null && !('external' in gripper)) {
      return { ...arm, description: { ...arm.description, gripper } }
    }
    const kept = saved?.robot.arms.find(
      (candidate) =>
        candidate.name === arm.name &&
        candidate.description.family === arm.description.family &&
        candidate.description.version === arm.description.version
    )
    const keptExternal = kept ? externalGripperOf(kept) : null
    const can_ids = keptExternal?.can_ids ?? []
    // One uploaded carries its mass in its URDF; one stated by its CAN IDs alone keeps the mass saved for it.
    const external: ExternalGripper =
      gripper !== null && 'external' in gripper
        ? { ...gripper.external, can_ids }
        : {
            can_ids,
            inertial: keptExternal?.inertial ?? { mass_kg: 0, com_m: [0, 0, 0], inertia_kgm2: [0, 0, 0, 0, 0, 0] },
          }
    return { ...arm, description: { ...arm.description, gripper: { external } } }
  })
}

/** A camera of a workcell, as `PUT /workcell` takes it (`CameraConfigWire`). */
export type CameraConfig = Schemas['CameraConfigWire']

// The mode a camera is set up in, where its device offers it: small enough for every camera on a box.
const PREFERRED_MODE = { width_px: 640, height_px: 480 }

/** The mode a camera starts in among those its device `offered`: the preferred size, else the first offered. */
export function defaultMode(offered: Schemas['Mode'][]): Schemas['Mode'] {
  const preferred = offered.find(
    (mode) => mode.width_px === PREFERRED_MODE.width_px && mode.height_px === PREFERRED_MODE.height_px
  )
  return preferred ?? offered[0] ?? { ...PREFERRED_MODE, fps: 30 }
}

/** A workcell's wire JSON, as `GET /workcell` gives it and `PUT /workcell` takes it (`WorkcellConfigWire`). */
export type WorkcellWire = Schemas['WorkcellConfigWire']

/** The ways teleop drives the arms, by the driver that does it. */
export type Control = 'quest' | 'leader_follower' | 'keyboard'

/** Who drives the arms once the robot is up: teleop, the policy, or both, DAgger: the policy first and teleop
 * intervening, taking over to correct it. */
export type Drives = Schemas['Drives']

/** The card Change mode offers for a deployed policy, beside the teleop controls; DAgger is a switch under it. */
export const POLICY = {
  id: 'policy',
  label: 'Deploy a policy',
  description: 'Your model, or an LLM agent, drives the arms, from the robot’s computer or another',
} as const

/** Each teleop control as Change mode offers it. */
export const CONTROLS: { id: Control; label: string; description: string }[] = [
  { id: 'quest', label: 'Quest teleop', description: 'Meta Quest headset and controllers' },
  {
    id: 'leader_follower',
    label: 'Leader–Follower',
    description: 'Move the leader arms by hand, and the followers mirror them',
  },
  { id: 'keyboard', label: 'Keyboard & Mouse', description: 'Drive the arms right in the web app' },
]

/** What Activate brings the robot up on, as Change mode offers it: the drives on the CAN ports, or the sim. */
export const SOURCES: { sim: boolean; label: string; description: string }[] = [
  { sim: false, label: 'Hardware', description: 'The arms on the CAN interfaces of the robot’s computer' },
  { sim: true, label: 'Sim', description: 'The robot in a simulated world; nothing real moves' },
]

/** The controller a policy's command names. */
export type RemoteController = 'ee_pose' | 'joint' | 'joint_trajectory'

export const REMOTE_CONTROLLERS: { id: RemoteController; label: string; description: string }[] = [
  {
    id: 'ee_pose',
    label: 'End-effector pose',
    description: 'Where each gripper should be: IK finds the joints, and the move there is paced',
  },
  {
    id: 'joint',
    label: 'Joint',
    description: 'A stream of joint positions, followed as each arrives: send small steps, often',
  },
  {
    id: 'joint_trajectory',
    label: 'Joint trajectory',
    description: 'A whole path of timed joint waypoints, sent once and played through for you',
  },
]

/** The control whose preset a control runs on: the keyboard, or the policy alone, drives the followers, as the
 * headset does. */
export function presetControl(control: Control | null): Control {
  return control === null || control === 'keyboard' ? 'quest' : control
}

/** The driver the operator chose and its options, as `GET /preferences` keeps them. */
export interface DriverPreference {
  driver?: string | null
  options?: Record<string, unknown> | null
  drives?: Drives | null
}

/** Who drives as `preference` says, a saved remote driver, which an older release offered for a policy, as the
 * policy. */
export function drivesOf(preference: DriverPreference): Drives {
  return preference.driver === 'remote' ? 'policy' : (preference.drives ?? 'teleop')
}

/** What the page calls each family of arms, in the order Change mode offers them, and how it writes a version of one:
 * `null` where its versions are not what a customer knows it by, as the OpenYAM's, which are its base plate's two
 * orientations. `arrangements` where the family stands as a single arm or a pair, so a robot's name says which. */
const FAMILIES: Record<
  string,
  { label: string; version: ((version: number) => string) | null; arrangements: boolean }
> = {
  openarm: { label: 'OpenARM', version: (version) => `${version}.0`, arrangements: false },
  openyam: { label: 'OpenYAM', version: null, arrangements: true },
}

/** The families in the order Change mode offers them; one not named here comes last. */
export const FAMILY_ORDER = Object.keys(FAMILIES)

/** A family as the page writes it, e.g. `OpenYAM`. */
export function familyLabel(family: string): string {
  return FAMILIES[family]?.label ?? family
}

/** A version of a family as the page writes it, e.g. `2.0` of the OpenARM; `null` for a family not known by its
 * versions, as the OpenYAM. */
export function versionLabel(family: string, version: number): string | null {
  const known = FAMILIES[family]
  if (known === undefined) return `v${version}`
  return known.version === null ? null : known.version(version)
}

/** A family and version as a customer knows it, e.g. `OpenARM 2.0` or `OpenYAM`. */
export function robotName(family: string, version: number): string {
  return [familyLabel(family), versionLabel(family, version)].filter((part) => part !== null).join(' ')
}

/** An arm's variant, `openyam/v2`, as a customer knows it, `OpenYAM`; one that is not `family/vN` as it is. */
export function variantLabel(variant: string): string {
  const parts = /^([^/]+)\/v(\d+)$/.exec(variant)
  return parts === null ? variant : robotName(parts[1]!, Number(parts[2]))
}

// What the page calls each gripper, by its family: there is one of each, so none is named by its version.
const GRIPPERS: Record<string, string> = {
  'anvil-gripper': 'Anvil Gripper',
  'yam-linear-gripper': 'Linear gripper',
  'leader-handle': 'Leader handle',
}

/** A gripper, `anvil-gripper/v1`, as a customer knows it, `Anvil Gripper`: its family's name, never its version. */
export function gripperLabel(gripper: string): string {
  const family = gripper.split('/')[0]!
  return GRIPPERS[family] ?? family.replaceAll('-', ' ').replace(/^./, (first) => first.toUpperCase())
}

// TODO: confirm the parallel/perpendicular naming against a v1 and a v2 unit on the bench; read off the URDFs only.
/**
 * How an OpenYAM's base plate sits on the table, by the version its motors are flashed as: v2's plate runs across the
 * arm's reach at zero, so with the arm reaching in from the table's edge the plate's long side lies along that edge;
 * v1's runs along the reach, pointing into the table. Along the edge is the mount we recommend. `short` is its chip.
 */
export const OPENYAM_MOUNTS: { version: number; id: 'parallel' | 'perpendicular'; label: string; short: string }[] = [
  { version: 2, id: 'parallel', label: "Along the table's edge", short: "Along table's edge" },
  { version: 1, id: 'perpendicular', label: 'Pointing into the table', short: 'Into table' },
]

/** How many followers a robot stands, as the page writes it. */
export function arrangementLabel(followers: number): string {
  return followers === 1 ? 'Single' : followers === 2 ? 'Bimanual' : `${followers} arms`
}

/** A workcell as the command center shows it: the robot its followers are, the control teleop drives it with, `null`
 * when the policy alone drives, and whether a policy drives it. `robot` names the family, version and follower count
 * as one key. */
export interface Mode {
  robot: string
  family: string
  version: number
  followers: number
  robotLabel: string
  robotDescription: string
  control: Control | null
  policy: boolean
}

/**
 * The mode a workcell is: teleop by the leader arms on a workcell with them, else by the headset, or by the keyboard
 * where `preference` chose it; and a policy beside it, or in its place, where `preference` says so.
 */
export function modeOf(wire: WorkcellWire, preference: DriverPreference = {}): Mode {
  const followers = wire.robot.arms.filter((arm) => arm.role === 'follower')
  const first = followers[0] ?? wire.robot.arms[0]
  const family = first?.description.family ?? 'unknown'
  const version = first?.description.version ?? 0
  // A pair of a family that also stands alone is named a bimanual one; one arm, or a family always a pair, by its name.
  const bimanual = FAMILIES[family]?.arrangements === true && followers.length === 2
  return {
    robot: `${family}-${version}-${followers.length}`,
    family,
    version,
    followers: followers.length,
    robotLabel: `${bimanual ? 'Bimanual ' : ''}${robotName(family, version)}`,
    robotDescription: armsDescription(wire),
    ...controlOf(wire, preference),
  }
}

/** `mode`'s control, by name: its teleop control, or the policy, with DAgger and the teleop intervening with it. */
export function controlLabel(mode: Mode): string {
  const teleop = CONTROLS.find((candidate) => candidate.id === mode.control)?.label
  if (teleop === undefined) return 'Policy'
  return mode.policy ? `Policy · DAgger with ${teleop}` : teleop
}

const COUNTS = ['No', 'One', 'Two', 'Three', 'Four']

/** Every arm a workcell stands, leaders too, so two arms on the box never read as one. */
function armsDescription(wire: WorkcellWire): string {
  const arms = wire.robot.arms
  const leaders = arms.filter((arm) => arm.role === 'leader').length
  const followers = arms.length - leaders
  const dof = arms[0]?.description.joints.length ?? 0
  const all = `${COUNTS[arms.length] ?? arms.length} ${dof}-DoF arm${arms.length === 1 ? '' : 's'}`
  if (leaders === 0) return followers === 2 ? `${all}, left and right` : all
  return leaders === 1 ? `${all}: a leader and a follower` : `${all}: a leader for each of ${followers} followers`
}

function controlOf(wire: WorkcellWire, preference: DriverPreference): Pick<Mode, 'control' | 'policy'> {
  const drives = drivesOf(preference)
  if (drives === 'policy') return { control: null, policy: true }
  const policy = drives === 'both'
  if (wire.robot.arms.some((arm) => arm.role === 'leader')) return { control: 'leader_follower', policy }
  return { control: preference.driver === 'keyboard' ? 'keyboard' : 'quest', policy }
}

/** The saved workcell, `null` while none has been saved. */
export async function savedWorkcell(): Promise<WorkcellWire | null> {
  try {
    return await call(client.GET('/api/v1/workcell'))
  } catch (error) {
    if (error instanceof ApiError && error.code === 'no_workcell') return null
    throw error
  }
}

/**
 * Saves what `change` makes of the workcell saved now, read again rather than taken from a copy read earlier, so a save
 * from one page keeps what another saved since.
 */
export async function updateWorkcell(change: (saved: WorkcellWire) => WorkcellWire): Promise<void> {
  const saved = await call(client.GET('/api/v1/workcell'))
  await call(client.PUT('/api/v1/workcell', { body: change(saved) }))
}

/** One preset, by its name, with the shape the SDK builds it from and the mode it is. */
export interface Preset {
  name: string
  shape: Schemas['PresetShape']
  wire: WorkcellWire
  mode: Mode
}

/** Every preset the SDK ships, in the order it lists them. */
export async function presets(): Promise<Preset[]> {
  const shapes = await call(client.GET('/api/v1/workcell/presets'))
  return Promise.all(
    shapes.map(async (shape) => {
      const wire = await call(client.GET('/api/v1/workcell/presets/{name}', { params: { path: { name: shape.name } } }))
      return { name: shape.name, shape, wire, mode: modeOf(wire) }
    })
  )
}

// Each preset's robot as the page draws it, asked once per page load: presets are compiled into the SDK.
const presetRobots = new Map<string, Promise<{ urdf: string; joints: Schemas['UrdfJoint'][] }>>()

/** The preset `name`'s composed URDF and its moving joints, fetched once per page load; asked again after a failure. */
export function presetRobot(name: string): Promise<{ urdf: string; joints: Schemas['UrdfJoint'][] }> {
  let robot = presetRobots.get(name)
  if (robot === undefined) {
    const path = { params: { path: { name } } }
    robot = Promise.all([
      fetch(`/api/v1/workcell/presets/${name}/urdf`).then(async (reply) => {
        if (!reply.ok) throw new Error(`GET /workcell/presets/${name}/urdf answered ${reply.status}`)
        return reply.text()
      }),
      call(client.GET('/api/v1/workcell/presets/{name}/urdf/joints', path)),
    ]).then(([urdf, joints]) => ({ urdf, joints }))
    robot.catch(() => presetRobots.delete(name))
    presetRobots.set(name, robot)
  }
  return robot
}

/** A lens's name as a person reads it: `pseudo_fisheye` is Pseudo-fisheye. */
export function lensLabel(lens: Schemas['Lens']): string {
  const words = lens.replaceAll('_', '-')
  return words.charAt(0).toUpperCase() + words.slice(1)
}
