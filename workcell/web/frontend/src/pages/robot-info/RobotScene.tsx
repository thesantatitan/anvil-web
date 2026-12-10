import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
  type ComponentProps,
} from 'react'

import { cameraStream, type Frame } from '@/api/cameras'
import { call, client } from '@/api/client'
import type { NearCollision } from '@/api/collisions'
import type { Health, UrdfJoint } from '@/api/motors'
import type { MountChange, PlacedMount } from '@/api/placement'
import type { StateData } from '@/api/stream'
import { Loading } from '@/components/Loading'

import type { FrustumCamera } from './cameraFrustums'
import type { Tone } from './clearance'
import { NO_FRAMES } from './frames'
import type { DrawnBox, EditMode, KeepOutBox } from './keepOutScene'
import { PlacementScene, type PlaceMode } from './placementScene'
import type { ReachEnvelope } from './reachCloud'
import type { ArmLabel, SceneView } from './scene'
import { SceneBoundary } from './SceneBoundary'
import { sharesOf, actuatorLimitsOf, type Tint } from './tint'
import { useViewFrames } from './useViewFrames'

// No hand's tool frame, while the workcell's are read: the same array every render.
const NO_TOOLS: string[] = []
/** What the 3D view draws over the robot, each its own switch in Settings. */
export interface Overlays {
  tint: Tint
  clampFlash: boolean
  targetGhost: boolean
  gripperTrails: boolean
}

// How often a camera's image on its frustum is refreshed: enough to see it live, a fraction of what the camera sends.
const FRUSTUM_IMAGE_RATE_HZ = 5
// A frustum's image is decoded no wider than this, pixels: it is drawn a few centimeters across.
const FRUSTUM_IMAGE_WIDTH_PX = 320

const BOX = 'relative size-full overflow-hidden'

/**
 * The robot drawn from its URDF, posed by `state` and tinted by each actuator's health; a tap on a joint selects its
 * actuator. Each of `overlays` switched on draws off the same `state`: the links tinted by how near each motor stands
 * to the limit `tint` names, a flash on each joint a guard or a limit clamps, the commanded pose while a controller is
 * active, and a trail behind each of `tcpLinks`.
 * Each of `collisions` lights the links it names, with a line across its gap. The workcell's keep-out boxes stand
 * around it, each in its color and tone; with `editing`, a tap on one selects it,
 * and its handles drag it as `mode` says. With `placing`, each unit stands at its mount and the selected one's handles
 * slide or turn it. With `reach`,
 * where each follower's gripper can reach, fetched once per URDF. Each of `cameras` draws its field of view on its
 * link, its live image on the far plane, or why there is none. The meshes are fetched once per mount and revalidated
 * by the browser.
 */
export default function RobotScene(props: ComponentProps<typeof RobotSceneDrawn>) {
  return (
    <SceneBoundary className={BOX}>
      <RobotSceneDrawn {...props} />
    </SceneBoundary>
  )
}

function RobotSceneDrawn({
  urdf,
  joints,
  labels,
  state,
  overlays,
  tcpLinks,
  health,
  selected,
  onSelect,
  keepOut,
  editing,
  placing,
  reach,
  cameras,
  collisions,
  frames: withFrames = false,
  focus,
}: {
  urdf: string
  joints: UrdfJoint[]
  labels: ArmLabel[]
  state: StateData | undefined
  overlays: Overlays
  tcpLinks: string[] | undefined
  health: Map<number, Health>
  selected: number | null
  onSelect: (actuator: number | null) => void
  keepOut: { boxes: DrawnBox[]; tones: Map<string, Tone> }
  editing?: {
    selectedBox: string | null
    mode: EditMode
    onSelectBox: (name: string | null) => void
    onMoveBox: (box: KeepOutBox) => void
  }
  placing?: {
    mounts: PlacedMount[]
    selected: string | null
    mode: PlaceMode
    onPlace: (mount: MountChange) => void
    onPick: (prefix: string | null) => void
  }
  reach: boolean
  cameras: FrustumCamera[]
  collisions?: NearCollision[]
  /** Whether it draws the coordinate frames the preferences choose: the robot view's alone, not a smaller view's. */
  frames?: boolean
  /** A part to look at close up in place of the whole robot, the link it hangs from, and the links whose frames to
   * draw with it: for a view of an end effector. */
  focus?: { link: string; frames: string[] }
}) {
  const selectedBox = editing?.selectedBox ?? null
  const mode = editing?.mode ?? 'translate'
  const container = useRef<HTMLDivElement>(null)
  const scene = useRef<PlacementScene | null>(null)
  // Where the operator left the camera, so a scene built again after a save looks where they were looking; by the robot it
  // looked at, so another robot is framed afresh rather than seen from where the last one was.
  const view = useRef<{ robot: string; view: SceneView | null } | null>(null)
  const [loading, setLoading] = useState(true)
  const [envelope, setEnvelope] = useState<ReachEnvelope | null>(null)
  // Why each camera that sends no frames sends none, by camera.
  const [unseen, setUnseen] = useState<ReadonlyMap<string, string>>(new Map())
  const onUnseen = useCallback((camera: string, error: string | null) => {
    setUnseen((was) => {
      if ((was.get(camera) ?? null) === error) return was
      const now = new Map(was)
      if (error === null) now.delete(camera)
      else now.set(camera, error)
      return now
    })
  }, [])
  // A view without frames follows the preferences into nothing, its own scene left out of what they redraw.
  const noScene = useRef<PlacementScene | null>(null)
  const frames = useViewFrames(withFrames ? scene : noScene, tcpLinks ?? NO_TOOLS)
  // What the scene reads from its callbacks, which outlive the render that made them.
  const latest = useRef({
    state,
    health,
    selected,
    onSelect,
    keepOut,
    selectedBox,
    mode,
    editing,
    placing,
    cameras,
    focus,
  })
  useLayoutEffect(() => {
    latest.current = { state, health, selected, onSelect, keepOut, selectedBox, mode, editing, placing, cameras, focus }
  })

  useEffect(() => {
    if (container.current === null) return
    const built = new PlacementScene(
      container.current,
      (actuator) => latest.current.onSelect(actuator),
      (name) => latest.current.editing?.onSelectBox(name),
      (box) => latest.current.editing?.onMoveBox(box),
      (mount) => latest.current.placing?.onPlace(mount),
      (prefix) => latest.current.placing?.onPick(prefix)
    )
    scene.current = built
    const robot = joints.map((joint) => joint.name).join(' ')
    if (view.current?.robot === robot && view.current.view) built.keepView(view.current.view)
    if (withFrames) built.showFrames(frames.current.frames, frames.current.tools)
    const { focus: focused } = latest.current
    if (focused) built.showFrames({ ...NO_FRAMES, preset: 'custom', custom: focused.frames }, NO_TOOLS)
    const shown = latest.current
    built.showKeepOut(shown.keepOut.boxes, shown.keepOut.tones, shown.selectedBox, shown.mode)
    const kept = view.current?.robot === robot && view.current.view !== null
    built.load(urdf, joints, labels, () => {
      setLoading(false)
      built.tint(latest.current.health, latest.current.selected)
      if (focused && !kept) built.frameLink(focused.link)
    })
    built.showCameras(latest.current.cameras)
    const placed = latest.current.placing
    if (placed) built.showMounts(placed.mounts, placed.selected, placed.mode)
    if (latest.current.state) built.pose(latest.current.state.q, latest.current.state.external_q)
    return () => {
      view.current = { robot, view: built.view() }
      built.dispose()
      scene.current = null
    }
  }, [urdf, joints, labels, frames, withFrames])

  useEffect(() => {
    if (!reach) return
    let current = true
    call(client.GET('/api/v1/workcell/reach-envelope')).then(
      (fetched) => current && setEnvelope(fetched),
      () => current && setEnvelope(null)
    )
    return () => {
      current = false
    }
  }, [urdf, reach])

  // After the scene is built, so a scene built again draws it too.
  useEffect(() => {
    scene.current?.showReach(reach ? envelope : null)
  }, [reach, envelope, urdf, joints, labels])

  const { tint, clampFlash, targetGhost, gripperTrails } = overlays
  const limits = useMemo(() => actuatorLimitsOf(joints), [joints])
  // The actuators clamped since activation as the last message had them, so one clamped between two messages flashes
  // too; `null` until a message has said, so what clamped before the page opened does not flash.
  const clampedBefore = useRef<Set<number> | null>(null)
  useEffect(() => {
    const built = scene.current
    if (built === null) return
    if (state) built.pose(state.q, state.external_q)
    built.showShares(state ? sharesOf(tint, state, limits) : null)
    if (clampFlash && state) {
      const since = state.clamped_since_activation
      const before = clampedBefore.current ?? new Set(since)
      built.flash([...state.clamped, ...since.filter((actuator) => !before.has(actuator))], performance.now())
      clampedBefore.current = new Set(since)
    } else built.flash(null, performance.now())
    // With no controller active nothing is commanded, whatever the last command's positions were.
    built.showGhost(targetGhost && state?.active ? state.q_commanded : null)
    // After the pose, so each gripper is where this message has it.
    built.trace(gripperTrails && state && tcpLinks ? tcpLinks : null)
  }, [state, tint, limits, clampFlash, targetGhost, gripperTrails, tcpLinks, loading])

  useEffect(() => {
    scene.current?.tint(health, selected)
  }, [health, selected])

  useEffect(() => {
    scene.current?.showKeepOut(keepOut.boxes, keepOut.tones, selectedBox, mode)
  }, [keepOut, selectedBox, mode])

  useEffect(() => {
    scene.current?.showCameras(cameras)
  }, [cameras])

  // Once the meshes are in, whose materials it lights.
  useEffect(() => {
    if (!loading) scene.current?.showCollisions(collisions ?? [])
  }, [collisions, loading])

  const { mounts, selected: selectedMount, mode: placeMode } = placing ?? {}
  useEffect(() => {
    if (mounts !== undefined) scene.current?.showMounts(mounts, selectedMount ?? null, placeMode ?? 'translate')
  }, [mounts, selectedMount, placeMode])

  const unseenBy = new Map<string, string[]>()
  for (const { name } of cameras) {
    const error = unseen.get(name)
    if (error !== undefined) unseenBy.set(error, [...(unseenBy.get(error) ?? []), name])
  }

  return (
    <div ref={container} className={BOX}>
      {!loading &&
        cameras.map((camera) => (
          <CameraFeed key={camera.name} scene={scene} camera={camera.name} onUnseen={onUnseen} />
        ))}
      {unseenBy.size > 0 && (
        <div className="pointer-events-none absolute top-9 left-2.5 z-10 flex max-w-md flex-col gap-1">
          {[...unseenBy].map(([error, names]) => (
            <span key={error} className="rounded-sm bg-card/85 px-2 py-1 text-xs text-ink">
              No picture from {names.join(', ')}: {error}
            </span>
          ))}
        </div>
      )}
      {loading && <Loading label="Loading the robot's meshes…" className="pointer-events-none absolute inset-0" />}
    </div>
  )
}

/**
 * One camera's frames, a few a second, decoded newest-wins and handed to the scene for its frustum: a frame that
 * arrives while the last is still decoding replaces any waiting. A camera the stream refuses, a private one among
 * them, has its picture taken away rather than left standing, and `onUnseen` told why until frames come again.
 */
function CameraFeed({
  scene,
  camera,
  onUnseen,
}: {
  scene: RefObject<PlacementScene | null>
  camera: string
  onUnseen: (camera: string, error: string | null) => void
}) {
  useEffect(() => {
    let decoding = false
    let waiting: Frame | null = null
    let stopped = false
    let refused = false

    async function decode(frame: Frame) {
      decoding = true
      const { width_px: width, height_px: height } = frame.header
      const scale = Math.min(1, FRUSTUM_IMAGE_WIDTH_PX / width)
      try {
        const image = await createImageBitmap(new Blob([frame.jpeg], { type: 'image/jpeg' }), {
          resizeWidth: Math.max(1, Math.round(width * scale)),
          resizeHeight: Math.max(1, Math.round(height * scale)),
        })
        if (stopped || refused || scene.current === null) image.close()
        else scene.current.showCameraImage(camera, image)
      } catch {
        // A frame that will not decode leaves the last one shown.
      }
      decoding = false
      const next = waiting
      waiting = null
      if (next !== null && !stopped) void decode(next)
    }

    const unsubscribe = cameraStream.subscribe(camera, FRUSTUM_IMAGE_RATE_HZ, {
      frame: (frame) => {
        refused = false
        onUnseen(camera, null)
        if (decoding) waiting = frame
        else void decode(frame)
      },
      error: (error) => {
        refused = true
        waiting = null
        scene.current?.showCameraImage(camera, null)
        onUnseen(camera, error)
      },
    })
    return () => {
      stopped = true
      unsubscribe()
      onUnseen(camera, null)
    }
  }, [scene, camera, onUnseen])
  return null
}
