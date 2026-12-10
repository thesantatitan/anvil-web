import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { OBJLoader } from 'three/examples/jsm/loaders/OBJLoader.js'
import URDFLoader, { type URDFJoint, type URDFRobot } from 'urdf-loader'

import { gapLabel, type NearCollision } from '@/api/collisions'
import type { Health, UrdfJoint } from '@/api/motors'

import { CameraFrustums, type FrustumCamera } from './cameraFrustums'
import { firstJointsOf, framedNames, Frames, linkTreeOf, NO_FRAMES, type LinkTree, type ViewFrames } from './frames'
import { ViewGizmo } from './gizmo'
import { Trail } from './trail'

// Where the URDF's mesh filenames resolve: `GET /workcell/urdf/files/{filename}`, the meshes the SDK carries.
const MESHES = '/api/v1/workcell/urdf/files/'
// Each mesh read once per page load and kept, so a robot drawn again, or another of the same arms, draws at once: a mesh
// changes only with an update, which reloads the page.
THREE.Cache.enabled = true

// Each OBJ mesh parsed once per page load, every robot drawn after taking a copy that shares its geometry: parsing
// them is most of what drawing a robot again costs.
const objs = new Map<string, Promise<THREE.Group>>()

/** The OBJ at `url`, parsed, its normals faceted as urdf-loader draws an STL rather than the CAD's smooth ones. */
function parsedObj(url: string): Promise<THREE.Group> {
  let parsed = objs.get(url)
  if (parsed === undefined) {
    parsed = new OBJLoader().loadAsync(url).then((group) => {
      group.traverse((part) => {
        if (part instanceof THREE.Mesh) (part.geometry as THREE.BufferGeometry).computeVertexNormals()
      })
      return group
    })
    parsed.catch(() => objs.delete(url))
    objs.set(url, parsed)
  }
  return parsed
}
// The touch screen draws at its own density; a laptop's retina screen is held to this, since every pose redraws.
const MAX_PIXEL_RATIO = 1.5
// A tap moves the pointer less than this, in CSS pixels; more is the view being turned.
const TAP_SLOP_PX = 6
// Hits nearer each other than this, meters, are on one surface.
const COINCIDENT_M = 0.005
// A joint moving less than this, radians or meters for a prismatic one, is not drawn again: no pixel would change.
const UNSEEN_MOTION = 1e-4

// What the view clears to, which `SceneBoundary`'s notes fill its place with too.
export const BACKGROUND = 0xf7f7f5
// A part framed on its own is given this much room around it, and is never framed smaller than this, so a bare flange
// is not looked at from inside it.
const FRAMED_MARGIN = 1.5
const MIN_FRAMED_M = 0.12
// The view draws each finish a URDF names in one of three plain tones, warm under the lights, rather than the
// description's own colors: white shells and structure, dark anodized parts, the motors and the rest light gray.
// Each a URDF `rgba` channel, as urdf-loader sets one: linear, not sRGB.
const PLAIN_WHITE = 1
const PLAIN_DARK = 0.235294
const PLAIN_GRAY = 0.686275
const PLAIN_TONES: Record<string, number> = {
  frosted_white: PLAIN_WHITE,
  white_plastic: PLAIN_WHITE,
  sheet_metal: PLAIN_WHITE,
  aluminium: PLAIN_WHITE,
  aluminium_plate: PLAIN_WHITE,
  anodized_black: PLAIN_DARK,
  dark_60: PLAIN_DARK,
}
// An actuator whose drive faults or stops replying is drawn in this, over any selection.
const SICK = 0xe0141e
const TINTS: Record<Health, number | null> = {
  ok: null,
  disabled: null,
  off: null,
  fault: SICK,
  unreachable: SICK,
}
const SELECTED = 0xff5b1a
// A link turns toward this as its motor nears the limit the tint measures.
const STRAINED = new THREE.Color(0xe02424)
// A share of a limit is drawn in this many steps: a finer change is a redraw no eye tells from the last.
const SHARE_STEPS = 20
// An actuator a guard or a limit clamps glows this, fading out over `FLASH_MS` once it stops, in `FLASH_STEPS` steps.
const FLASH = new THREE.Color(0xff8a00)
const FLASH_MS = 600
const FLASH_STEPS = 10
const PICKED_GLOW = 0x401400
// The links a collision rule acts on glow amber, and a line runs across the gap between them, drawn through whatever
// hides it: bright while the collision stop holds the arms, fainter for a warning or a hold homing passes by.
const CLOSE = { holding: 0x7a5200, warning: 0x3d2900, exempt: 0x3d2900 } as const
const GAP_LINE = 0xf59e0b
const GAP_END_M = 0.006
const GHOST = 0x4f7cac
const GHOST_OPACITY = 0.3
// How long the view takes to turn to look along an axis picked on the gizmo.
const TURN_MS = 300
// The view already looks from a side when the camera stands this near straight out from it, as a cosine.
const ALREADY_FACING = 0.9999

/**
 * The URDF as the files route serves its meshes: a link's visuals, or for a link with none its collision meshes, the
 * rule the recorder's `recorded_urdf` draws by, so a link modeled by its collision geometry alone is drawn too.
 */
function drawnUrdf(urdf: string): Document {
  const document = new DOMParser().parseFromString(urdf, 'text/xml')
  for (const link of document.querySelectorAll('robot > link')) {
    if (link.querySelector(':scope > visual') !== null) continue
    for (const collision of link.querySelectorAll(':scope > collision')) {
      const visual = document.createElementNS(null, 'visual')
      visual.append(...collision.childNodes)
      collision.replaceWith(visual)
    }
  }
  return document
}

/** Draws `material` in its finish's plain tone, opaque. */
function drawPlain(material: THREE.Material): void {
  if (!(material instanceof THREE.MeshPhongMaterial)) return
  material.color.setScalar(PLAIN_TONES[material.name] ?? PLAIN_GRAY)
  material.opacity = 1
  material.transparent = false
  material.depthWrite = true
}

/** Each actuator's joints in `robot`, by the URDF joints' names; or with `external`, each external joint's. */
function actuatorJointsOf(robot: URDFRobot, specs: UrdfJoint[], external = false): ActuatorJoints {
  const joints: ActuatorJoints = new Map()
  for (const spec of specs) {
    const joint = robot.joints[spec.name]
    const index = external ? spec.external : spec.actuator
    if (index === null || joint === undefined) continue
    const ofIndex = joints.get(index) ?? []
    ofIndex.push({ joint, spec })
    joints.set(index, ofIndex)
  }
  return joints
}

/** The link each gripper's fingers hang from, by its actuator: an actuator whose joints all slide, from one link. */
function gripperBodiesOf(actuatorJoints: ActuatorJoints): Map<number, THREE.Object3D> {
  const bodies = new Map<number, THREE.Object3D>()
  for (const [actuator, ofActuator] of actuatorJoints) {
    const parents = new Set(ofActuator.map(({ joint }) => joint.parent))
    const [body] = parents
    if (parents.size !== 1 || !body || ofActuator.some(({ joint }) => joint.jointType !== 'prismatic')) continue
    bodies.set(actuator, body)
  }
  return bodies
}

/** An arm's label, drawn over the arm's first joint. */
export interface ArmLabel {
  text: string
  actuator: number
}

interface Tinted {
  material: THREE.MeshPhongMaterial
  color: THREE.Color
  // The actuator whose joints move the mesh, if any.
  actuator: number | null
}

/** Where a scene's camera stands and looks, and the depth it draws. */
export interface SceneView {
  position: THREE.Vector3
  target: THREE.Vector3
  near: number
  far: number
}

/** Each actuator's joints in one copy of the robot, posed by `scale * q[actuator] + offset`. */
type ActuatorJoints = Map<number, { joint: URDFJoint; spec: UrdfJoint }[]>

/** Poses `joints` off `q`; whether any moved enough to show. */
function poseJoints(joints: ActuatorJoints, q: readonly (number | null)[]): boolean {
  let moved = false
  for (const [actuator, ofActuator] of joints) {
    const value = q[actuator]
    if (value === undefined || value === null) continue
    for (const { joint, spec } of ofActuator) {
      const angle = spec.scale * value + spec.offset
      if (Math.abs(angle - Number(joint.angle)) < UNSEEN_MOTION) continue
      joint.setJointValue(angle)
      moved = true
    }
  }
  return moved
}

/**
 * The robot's URDF in three.js, drawn only when something changes: a pose, a tint, the view turned or resized. Each
 * moving joint owns the meshes between it and the next moving joint, and a gripper all of itself, which is what a tap
 * selects and a tint colors. Over it, each switched on alone: the links tinted by how near each motor stands to a limit,
 * a translucent ghost of the commanded pose sharing the robot's meshes, a flash on each joint a guard or a limit
 * clamps, and a fading trail behind each gripper.
 */
export class Scene {
  protected readonly renderer: THREE.WebGLRenderer
  protected readonly camera = new THREE.PerspectiveCamera(35, 1, 0.01, 50)
  protected readonly scene = new THREE.Scene()
  protected readonly controls: OrbitControls
  protected readonly raycaster = new THREE.Raycaster()
  private readonly resize: ResizeObserver
  private readonly labels: { element: HTMLElement; joint: URDFJoint }[] = []
  protected robot: URDFRobot | null = null
  // Each actuator's joints, and every mesh with the actuator it belongs to.
  private actuatorJoints: ActuatorJoints = new Map()
  // Each joint of an external gripper, by its index in the `state` topic's `external_q`.
  private externalJoints: ActuatorJoints = new Map()
  private meshes: Tinted[] = []
  // The link each gripper's fingers hang from, by the gripper's actuator: the gripper's body, which its actuator owns
  // whole.
  private gripperBodies = new Map<number, THREE.Object3D>()
  private frame = 0
  private framed = false
  // What a scene built again looked like, kept in place of framing the robot.
  private kept: SceneView | null = null
  // The health and selection the meshes were last tinted for, so a reading that changes none draws nothing.
  private tinted = ''
  private actuatorHealth = new Map<number, Health>()
  private selectedActuator: number | null = null
  // How near each actuator stands to the limit the tint measures, in steps of `SHARE_STEPS`.
  private readonly shareSteps = new Map<number, number>()
  // When each actuator was last seen clamped, `performance.now()` ms, and how bright it glows now, in `FLASH_STEPS`.
  private readonly clampedAtMs = new Map<number, number>()
  private readonly flashSteps = new Map<number, number>()
  // Built once every mesh has loaded and first asked for, then added to the scene only while it is shown.
  private loaded = false
  private ghost: { robot: URDFRobot; joints: ActuatorJoints; material: THREE.MeshPhongMaterial } | null = null
  private trails: { links: string[]; drawn: { link: THREE.Object3D; trail: Trail }[] } | null = null
  private readonly tcp = new THREE.Vector3()
  private readonly frustums = new CameraFrustums()
  // Each mesh material of a link a collision rule acts on, and how; the gaps drawn across, with their labels.
  private close = new Map<THREE.Material, NearCollision['state']>()
  private closeKey = ''
  private readonly gaps = new THREE.Group()
  private gapLabels: { element: HTMLElement; at: THREE.Vector3 }[] = []
  private readonly frames: Frames
  private shownFrames: ViewFrames = NO_FRAMES
  private toolLinks: string[] = []
  // The URDF's links by name, and each arm's first joint, which the frames are found by.
  private linkTree: LinkTree | null = null
  private firstJoints: string[] = []
  private readonly gizmo: ViewGizmo
  private turning = 0

  constructor(
    private readonly container: HTMLElement,
    private readonly onTap: (actuator: number | null, event: PointerEvent) => void = () => undefined
  ) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true })
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, MAX_PIXEL_RATIO))
    this.renderer.setClearColor(BACKGROUND)
    this.renderer.domElement.style.display = 'block'
    this.renderer.domElement.style.touchAction = 'none'
    container.prepend(this.renderer.domElement)
    // three.js sets itself up again on the context given back, its clear color back to black; the view draws only when
    // asked.
    this.renderer.domElement.addEventListener('webglcontextrestored', () => {
      this.renderer.setClearColor(BACKGROUND)
      this.render()
    })
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x8f8f8b, 2.2))
    const key = new THREE.DirectionalLight(0xffffff, 1.6)
    key.position.set(-2, 4, 3)
    this.scene.add(key)
    // The URDF's root frame, the world frame the backend measures gaps in, turned as the robot is; beside the robot
    // rather than in it, so its ghost does not copy them.
    this.gaps.rotation.x = -Math.PI / 2
    this.scene.add(this.gaps)
    this.controls = new OrbitControls(this.camera, this.renderer.domElement)
    this.controls.addEventListener('change', () => this.render())
    this.resize = new ResizeObserver(() => this.fit())
    this.resize.observe(container)
    this.frames = new Frames(container)
    this.scene.add(this.frames.group)
    this.gizmo = new ViewGizmo((direction) => this.lookAlong(direction))
    this.gizmo.element.setAttribute('class', 'group absolute bottom-1.5 left-1.5 z-10 select-none')
    container.append(this.gizmo.element)
    // A drag takes the view from a turn the gizmo started.
    this.controls.addEventListener('start', () => cancelAnimationFrame(this.turning))
    this.listenForTaps()
    this.fit()
  }

  /** Builds the robot from the URDF's text, its meshes arriving one by one and drawn as they do. */
  load(urdf: string, joints: UrdfJoint[], labels: ArmLabel[], onLoaded: () => void): void {
    const manager = new THREE.LoadingManager()
    const loader = new URDFLoader(manager)
    loader.workingPath = MESHES
    const defaultMeshLoader = loader.defaultMeshLoader.bind(loader)
    loader.loadMeshCb = (url, meshManager, material, done) => {
      drawPlain(material)
      const drawn: typeof done = (mesh, error) => {
        done(mesh, error)
        this.indexMeshes()
        this.render()
      }
      // urdf-loader reads STL and DAE, not OBJ
      if (!/\.obj$/i.test(url)) {
        defaultMeshLoader(url, meshManager, material, drawn)
        return
      }
      // Counted by the manager as urdf-loader's own loads are, so it says when every mesh is in, parsed or kept.
      meshManager.itemStart(url)
      parsedObj(url).then(
        (parsed) => {
          const group = parsed.clone()
          group.traverse((part) => {
            if (part instanceof THREE.Mesh) part.material = material
          })
          drawn(group)
          meshManager.itemEnd(url)
        },
        (error: unknown) => {
          drawn(new THREE.Group(), error instanceof Error ? error : new Error(String(error)))
          meshManager.itemEnd(url)
        }
      )
    }
    manager.onLoad = () => {
      this.loaded = true
      this.indexMeshes()
      this.frameRobot()
      onLoaded()
    }
    const robot = loader.parse(drawnUrdf(urdf))
    // URDF is Z up; three.js is Y up.
    robot.rotation.x = -Math.PI / 2
    this.scene.add(robot)
    this.robot = robot
    this.actuatorJoints = actuatorJointsOf(robot, joints)
    this.externalJoints = actuatorJointsOf(robot, joints, true)
    this.linkTree = linkTreeOf(urdf)
    this.firstJoints = firstJointsOf(joints)
    this.drawFrames()
    this.gripperBodies = gripperBodiesOf(this.actuatorJoints)
    for (const label of labels) {
      const joint = this.actuatorJoints.get(label.actuator)?.[0]?.joint
      if (joint === undefined) continue
      const element = document.createElement('div')
      element.textContent = label.text
      element.className =
        'pointer-events-none absolute -translate-x-1/2 rounded-sm bg-card/80 px-2 py-0.5 text-xs font-semibold tracking-[0.06em] text-muted'
      this.container.append(element)
      this.labels.push({ element, joint })
    }
    this.frameRobot()
  }

  /** Where the camera looks from and at, for a scene built again to look as this one did; `null` before it is framed. */
  view(): SceneView | null {
    if (!this.framed) return this.kept
    const { near, far } = this.camera
    return { position: this.camera.position.clone(), target: this.controls.target.clone(), near, far }
  }

  /** Looks as `view` says once the robot is in, in place of framing it. */
  keepView(view: SceneView): void {
    this.kept = view
  }

  /**
   * Looks at the link `name` and all that hangs from it, close up, in place of the whole robot: for a view of one part,
   * such as an end effector. Nothing for a link the robot lacks, or before its meshes are in.
   */
  frameLink(name: string): void {
    const link = this.robot?.links[name]
    if (link === undefined) return
    const box = new THREE.Box3().setFromObject(link)
    if (box.isEmpty()) return
    const size = Math.max(box.getSize(new THREE.Vector3()).length(), MIN_FRAMED_M)
    const center = box.getCenter(new THREE.Vector3())
    const distance = (size * FRAMED_MARGIN) / 2 / Math.sin((this.camera.fov * Math.PI) / 360)
    this.framed = true
    this.look({
      position: center.clone().add(new THREE.Vector3(-0.75, 0.5, 0.45).normalize().multiplyScalar(distance)),
      target: center,
      near: distance / 100,
      far: distance * 20,
    })
  }

  /**
   * Poses every joint off one `state` message's `q`, and an external gripper's off its `external_q`, drawing only when
   * a joint moved enough to show.
   */
  pose(q: number[], externalQ: readonly (number | null)[] = []): void {
    const moved = poseJoints(this.actuatorJoints, q)
    if (poseJoints(this.externalJoints, externalQ) || moved) this.render()
  }

  /** Colors each actuator's meshes by its health, the selected one in the accent over all. */
  tint(health: Map<number, Health>, selected: number | null): void {
    const tinted = JSON.stringify([[...health], selected])
    if (tinted === this.tinted) return
    this.tinted = tinted
    this.actuatorHealth = health
    this.selectedActuator = selected
    this.paint()
  }

  /** Tints each healthy actuator's meshes toward red by its share of `shares`, 0 to 1; `null` takes the tint off. */
  showShares(shares: Map<number, number> | null): void {
    let changed = false
    for (const actuator of new Set([...this.shareSteps.keys(), ...(shares?.keys() ?? [])])) {
      const step = Math.round((shares?.get(actuator) ?? 0) * SHARE_STEPS)
      if (step === (this.shareSteps.get(actuator) ?? 0)) continue
      this.shareSteps.set(actuator, step)
      changed = true
    }
    if (changed) this.paint()
  }

  /**
   * Flashes each of `clamped`, the actuators a guard or a limit clamps now, and fades every other out as of `nowMs`;
   * `null` takes every flash off.
   */
  flash(clamped: number[] | null, nowMs: number): void {
    if (clamped === null) this.clampedAtMs.clear()
    for (const actuator of clamped ?? []) this.clampedAtMs.set(actuator, nowMs)
    let changed = false
    for (const actuator of new Set([...this.flashSteps.keys(), ...this.clampedAtMs.keys()])) {
      const sinceMs = nowMs - (this.clampedAtMs.get(actuator) ?? -Infinity)
      const step = Math.max(0, Math.round((1 - sinceMs / FLASH_MS) * FLASH_STEPS))
      if (step === 0) this.clampedAtMs.delete(actuator)
      if (step === (this.flashSteps.get(actuator) ?? 0)) continue
      this.flashSteps.set(actuator, step)
      changed = true
    }
    if (changed) this.paint()
  }

  /** Draws a translucent copy of the robot posed off `q_commanded`, or takes it away for `null`. */
  showGhost(qCommanded: number[] | null): void {
    if (qCommanded === null) {
      if (this.ghost?.robot.parent) {
        this.scene.remove(this.ghost.robot)
        this.render()
      }
      return
    }
    if (this.robot === null || !this.loaded) return
    const ghost = (this.ghost ??= this.buildGhost(this.robot))
    const moved = poseJoints(ghost.joints, qCommanded)
    if (ghost.robot.parent === null) this.scene.add(ghost.robot)
    else if (!moved) return
    this.render()
  }

  /** Adds where each of `tcpLinks` stands now to its gripper's trail, or clears every trail for `null`. */
  trace(tcpLinks: string[] | null): void {
    if (this.trails !== null && tcpLinks !== this.trails.links) {
      this.clearTrails()
      this.render()
    }
    if (tcpLinks === null || this.robot === null) return
    const robot = this.robot
    this.trails ??= {
      links: tcpLinks,
      drawn: tcpLinks.flatMap((name) => {
        const link = robot.links[name]
        if (link === undefined) return []
        const trail = new Trail()
        this.scene.add(trail.line)
        return [{ link, trail }]
      }),
    }
    const nowMs = performance.now()
    let changed = false
    for (const { link, trail } of this.trails.drawn)
      changed = trail.add(link.getWorldPosition(this.tcp), nowMs) || changed
    if (changed) this.render()
  }

  /**
   * Lights the links each of `collisions` names and draws a line across its gap, labeled with its length; a hold
   * brighter than a warning. Called with none, it takes them all away.
   */
  showCollisions(collisions: NearCollision[]): void {
    const key = JSON.stringify(
      collisions.map(({ state, link, other_link, points_m }) => [state, link, other_link, points_m])
    )
    if (this.robot === null || !this.loaded || key === this.closeKey) return
    this.closeKey = key
    this.close = new Map()
    for (const near of collisions) {
      for (const name of [near.link, near.other_link]) {
        for (const material of this.linkMaterials(name)) {
          if (this.close.get(material) !== 'holding') this.close.set(material, near.state)
        }
      }
    }
    this.clearGaps()
    for (const near of collisions) {
      const [from, to] = (near.points_m ?? []).map(([x = 0, y = 0, z = 0]) => new THREE.Vector3(x, y, z))
      if (from === undefined || to === undefined) continue
      const opacity = near.state === 'holding' ? 1 : 0.5
      const line = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([from, to]),
        new THREE.LineBasicMaterial({ color: GAP_LINE, depthTest: false, transparent: true, opacity })
      )
      line.renderOrder = 2
      this.gaps.add(line)
      for (const end of [from, to]) {
        const ball = new THREE.Mesh(
          new THREE.SphereGeometry(GAP_END_M, 12, 8),
          new THREE.MeshBasicMaterial({ color: GAP_LINE, depthTest: false, transparent: true, opacity })
        )
        ball.position.copy(end)
        ball.renderOrder = 2
        this.gaps.add(ball)
      }
      const element = document.createElement('div')
      element.textContent = gapLabel(near.distance_m)
      element.className = `pointer-events-none absolute -translate-x-1/2 -translate-y-full rounded-sm px-1.5 py-0.5 font-mono text-xs font-semibold ${
        near.state === 'holding' ? 'bg-hold text-ink' : 'bg-hold-bg text-hold-ink'
      }`
      this.container.append(element)
      this.gapLabels.push({ element, at: from.clone().add(to).multiplyScalar(0.5) })
    }
    this.paint()
  }

  /** Draws each of `cameras`' field of view on its link, and takes away any other's. */
  showCameras(cameras: FrustumCamera[]): void {
    if (this.robot === null) return
    this.frustums.show(this.robot, cameras)
    this.render()
  }

  /** Shows `image` on the camera `name`'s far plane, or nothing there for `null`. */
  showCameraImage(name: string, image: ImageBitmap | null): void {
    this.frustums.image(name, image)
    this.render()
  }

  dispose(): void {
    cancelAnimationFrame(this.frame)
    // Out of the scene they are not reached by the walk below; the ghost's geometry is the robot's, disposed with it.
    this.ghost?.material.dispose()
    this.clearTrails()
    this.clearGaps()
    this.frustums.dispose()
    this.resize.disconnect()
    this.controls.dispose()
    for (const { element } of this.labels) element.remove()
    cancelAnimationFrame(this.turning)
    this.frames.dispose()
    this.gizmo.element.remove()
    this.scene.traverse((object) => {
      // A Line covers the drive view's markers and its grid, a LineSegments.
      if (object instanceof THREE.Mesh || object instanceof THREE.Line) {
        object.geometry.dispose()
        for (const material of [object.material].flat()) material.dispose()
      }
    })
    this.renderer.dispose()
    // Handed back now rather than at collection: switching views would otherwise pile up contexts until the browser
    // drops the oldest.
    this.renderer.forceContextLoss()
    this.renderer.domElement.remove()
  }

  /** Asks for one frame; any number of asks before it is drawn draw it once. */
  render(): void {
    if (this.frame !== 0) return
    this.frame = requestAnimationFrame(() => {
      this.frame = 0
      // three.js stops drawing only once `webglcontextlost` reaches it, a task after the context is gone: a frame
      // between would compile shaders on the lost context, which Safari answers with a throw.
      if (this.renderer.getContext().isContextLost()) return
      // The frames follow their links, whose matrices the pose has moved since the last frame.
      this.scene.updateMatrixWorld()
      this.frames.follow()
      this.renderer.render(this.scene, this.camera)
      this.gizmo.update(this.camera)
      this.placeLabels()
    })
  }

  private fit(): void {
    const { clientWidth: width, clientHeight: height } = this.container
    if (width === 0 || height === 0) return
    this.renderer.setSize(width, height)
    this.camera.aspect = width / height
    this.camera.updateProjectionMatrix()
    this.render()
  }

  /**
   * Looks at the whole robot from behind it, above and to its left, so its left arm is on the left of the screen.
   */
  private frameRobot(): void {
    if (this.robot === null || this.framed) return
    const box = new THREE.Box3().setFromObject(this.robot)
    if (box.isEmpty()) return
    // Until the meshes arrive the box is the links' frames alone, too small to frame by.
    if (box.getSize(new THREE.Vector3()).length() < 0.3) return
    this.framed = true
    if (this.kept !== null) {
      this.look(this.kept)
      return
    }
    const size = box.getSize(new THREE.Vector3()).length()
    const center = box.getCenter(new THREE.Vector3())
    // Far enough that the box's bounding sphere fits the view's height, so the arms above the stand, nearest the camera
    // and drawn largest, are not cut off at the top.
    const distance = size / 2 / Math.sin((this.camera.fov * Math.PI) / 360)
    this.look({
      position: center.clone().add(new THREE.Vector3(-0.75, 0.5, 0.45).normalize().multiplyScalar(distance)),
      target: center,
      near: distance / 100,
      far: distance * 10,
    })
  }

  /** Takes the gizmo off the view, for one that shows the robot only to be recognized. */
  hideGizmo(): void {
    this.gizmo.element.remove()
  }

  /** Moves the gizmo into `host`, for a view whose own controls take its corner and say where it goes instead. */
  mountGizmo(host: HTMLElement): void {
    this.gizmo.element.setAttribute('class', 'group pointer-events-auto select-none')
    host.append(this.gizmo.element)
  }

  /** Draws the coordinate frames `shown` asks for, now or once the robot is in. */
  /** Draws the frames `shown` picks, `tools` each hand's tool frame link, and takes away any other. */
  showFrames(shown: ViewFrames, tools: string[]): void {
    this.shownFrames = shown
    this.toolLinks = tools
    this.drawFrames()
    this.render()
  }

  private drawFrames(): void {
    if (this.robot === null || this.linkTree === null) return
    const framed = framedNames(this.linkTree, this.firstJoints, this.toolLinks, this.shownFrames)
    this.frames.show(this.robot, framed, this.shownFrames)
  }

  /**
   * Turns the view, over `TURN_MS`, to look at its center from `direction`, three.js's frame, at the distance it looks
   * from now; a second pick of the side it already looks from turns it to the opposite side.
   */
  private lookAlong(direction: THREE.Vector3): void {
    cancelAnimationFrame(this.turning)
    const target = this.controls.target
    const offset = this.camera.position.clone().sub(target)
    if (offset.clone().normalize().dot(direction) > ALREADY_FACING) {
      this.lookAlong(direction.clone().negate())
      return
    }
    const from = new THREE.Spherical().setFromVector3(offset)
    // Straight down or up, its heading is 0, which keeps the URDF's +Y up the screen.
    const to = new THREE.Spherical().setFromVector3(direction)
    to.radius = from.radius
    // The shorter way round.
    let turn = to.theta - from.theta
    turn = Math.atan2(Math.sin(turn), Math.cos(turn))
    const startMs = performance.now()
    const step = (nowMs: number) => {
      const share = Math.min(1, (nowMs - startMs) / TURN_MS)
      const eased = share * share * (3 - 2 * share)
      const at = new THREE.Spherical(
        from.radius,
        from.phi + (to.phi - from.phi) * eased,
        from.theta + turn * eased
      ).makeSafe()
      this.camera.position.setFromSpherical(at).add(target)
      this.controls.update()
      this.render()
      if (share < 1) this.turning = requestAnimationFrame(step)
    }
    this.turning = requestAnimationFrame(step)
  }

  private look(view: SceneView): void {
    this.camera.position.copy(view.position)
    this.camera.near = view.near
    this.camera.far = view.far
    this.camera.updateProjectionMatrix()
    this.controls.target.copy(view.target)
    this.controls.update()
    this.render()
  }

  /**
   * Colors each mesh: a sick actuator's by its health, the selected actuator's in the accent, else its own color toward
   * red by how near its actuator stands to the limit the tint measures; a clamped actuator's glows over that.
   */
  private paint(): void {
    for (const { material, color: own, actuator } of this.meshes) {
      const picked = actuator !== null && actuator === this.selectedActuator
      const healthTint = actuator === null ? null : TINTS[this.actuatorHealth.get(actuator) ?? 'off']
      const flagged = healthTint ?? (picked ? SELECTED : null)
      const share = actuator === null ? 0 : (this.shareSteps.get(actuator) ?? 0) / SHARE_STEPS
      if (flagged === null) material.color.copy(own).lerp(STRAINED, share)
      else material.color.setHex(flagged)
      // A fault's red wins over a clamp's flash, as the legend says.
      const glow = actuator === null || healthTint !== null ? 0 : (this.flashSteps.get(actuator) ?? 0) / FLASH_STEPS
      const close = this.close.get(material)
      if (glow > 0) material.emissive.copy(FLASH).multiplyScalar(glow)
      else if (close !== undefined) material.emissive.setHex(CLOSE[close])
      else material.emissive.setHex(picked ? PICKED_GLOW : 0x000000)
    }
    this.render()
  }

  /** Every mesh material on the link `name`, down to the next joint; none for `null` or a link the URDF lacks. */
  private linkMaterials(name: string | null): THREE.Material[] {
    const link = name === null ? undefined : this.robot?.links[name]
    if (link === undefined) return []
    const found: THREE.Material[] = []
    const walk = (parent: THREE.Object3D) => {
      for (const child of parent.children) {
        if ((child as URDFJoint).isURDFJoint) continue
        if (child instanceof THREE.Mesh && child.material instanceof THREE.MeshPhongMaterial) found.push(child.material)
        walk(child)
      }
    }
    walk(link)
    return found
  }

  private clearGaps(): void {
    for (const object of [...this.gaps.children]) {
      if (object instanceof THREE.Mesh || object instanceof THREE.Line) {
        object.geometry.dispose()
        for (const material of [object.material].flat()) material.dispose()
      }
      this.gaps.remove(object)
    }
    for (const { element } of this.gapLabels) element.remove()
    this.gapLabels = []
  }

  private clearTrails(): void {
    for (const { trail } of this.trails?.drawn ?? []) {
      this.scene.remove(trail.line)
      trail.dispose()
    }
    this.trails = null
  }

  /** A copy of the loaded robot sharing its meshes' geometry, every mesh in one translucent material. */
  private buildGhost(robot: URDFRobot): NonNullable<Scene['ghost']> {
    const material = new THREE.MeshPhongMaterial({
      color: GHOST,
      transparent: true,
      opacity: GHOST_OPACITY,
      depthWrite: false,
      // Behind the robot where the two coincide, so an arm on its target is drawn as itself.
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    })
    const copy = robot.clone()
    // What is drawn on the robot's links, a camera's view, is the robot's alone: the ghost shows only its pose.
    const overlays: THREE.Object3D[] = []
    copy.traverse((object) => {
      if (object.userData.overlay === true) overlays.push(object)
      else if (object instanceof THREE.Mesh) object.material = material
    })
    for (const overlay of overlays) overlay.removeFromParent()
    const specs = [...this.actuatorJoints.values()].flat().map(({ spec }) => spec)
    return { robot: copy, joints: actuatorJointsOf(copy, specs), material }
  }

  /**
   * Each mesh and its actuator: the actuator whose joints it is below, down to the next joint some actuator drives, and
   * all of a gripper, its body as well as its fingers.
   */
  private indexMeshes(): void {
    if (this.robot === null) return
    const owned = new Set<THREE.Object3D>(this.gripperBodies.values())
    for (const joints of this.actuatorJoints.values()) for (const { joint } of joints) owned.add(joint)
    for (const [actuator, joints] of this.actuatorJoints) {
      const walk = (object: THREE.Object3D) => {
        for (const child of object.children) {
          if (owned.has(child)) continue
          if (child instanceof THREE.Mesh) child.userData.actuator = actuator
          walk(child)
        }
      }
      const body = this.gripperBodies.get(actuator)
      if (body === undefined) for (const { joint } of joints) walk(joint)
      else walk(body)
    }
    this.meshes = []
    this.tinted = ''
    for (const object of Object.values(this.robot.links)) {
      const walk = (parent: THREE.Object3D) => {
        for (const child of parent.children) {
          if ((child as URDFJoint).isURDFJoint) continue
          if (child instanceof THREE.Mesh && child.material instanceof THREE.MeshPhongMaterial) {
            // The URDF's named materials are shared between links; a tint is one mesh's alone.
            if (child.userData.color === undefined) {
              child.material = child.material.clone()
              child.userData.color = child.material.color.clone()
            }
            const actuator = (child.userData.actuator as number | undefined) ?? null
            this.meshes.push({ material: child.material, color: child.userData.color as THREE.Color, actuator })
          }
          walk(child)
        }
      }
      walk(object)
    }
    this.paint()
  }

  private placeLabels(): void {
    const { clientWidth: width, clientHeight: height } = this.container
    const at = new THREE.Vector3()
    for (const { element, joint } of this.labels) {
      joint.getWorldPosition(at).project(this.camera)
      element.style.left = `${((at.x + 1) / 2) * width}px`
      // Below the arm's base, where it stands.
      element.style.top = `${((1 - at.y) / 2) * height + 18}px`
    }
    this.frames.placeLabels(this.camera, width, height)
    for (const { element, at: middle } of this.gapLabels) {
      this.gaps.localToWorld(at.copy(middle)).project(this.camera)
      element.style.left = `${((at.x + 1) / 2) * width}px`
      // Just over the gap, so the line it labels stays in sight.
      element.style.top = `${((1 - at.y) / 2) * height - 6}px`
    }
  }

  /** A tap, the raycaster aimed through it: the actuator whose meshes it landed on, else `null`. */
  protected tapped(actuator: number | null, event: PointerEvent): void {
    this.onTap(actuator, event)
  }

  private listenForTaps(): void {
    const canvas = this.renderer.domElement
    let down: { x: number; y: number } | null = null
    canvas.addEventListener('pointerdown', (event) => {
      down = { x: event.clientX, y: event.clientY }
    })
    canvas.addEventListener('pointerup', (event) => {
      if (down === null || Math.hypot(event.clientX - down.x, event.clientY - down.y) > TAP_SLOP_PX) return
      down = null
      const rect = canvas.getBoundingClientRect()
      const pointer = new THREE.Vector2(
        ((event.clientX - rect.left) / rect.width) * 2 - 1,
        -((event.clientY - rect.top) / rect.height) * 2 + 1
      )
      this.raycaster.setFromCamera(pointer, this.camera)
      const hits = this.robot ? this.raycaster.intersectObject(this.robot, true) : []
      // A mesh no joint moves, a mount or a stand, shares its surface with the joint it carries, and either may come
      // first: the tap is on the joint's.
      const nearest = hits[0]?.distance ?? 0
      const hit = hits.find(
        (one) => one.distance - nearest <= COINCIDENT_M && one.object.userData.actuator !== undefined
      )
      const actuator = hit?.object.userData.actuator as number | undefined
      this.tapped(actuator ?? null, event)
    })
  }
}
