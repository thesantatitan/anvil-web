import { useEffect, useLayoutEffect, useRef, useState, type ComponentProps } from 'react'
import * as THREE from 'three'

import type { KeyboardArm } from '@/api/teleop'
import type { UrdfJoint } from '@/api/motors'
import { Loading } from '@/components/Loading'
import { Scene, type ArmLabel } from '@/pages/robot-info/scene'
import { SceneBoundary } from '@/pages/robot-info/SceneBoundary'

const DRIVEN = 0xff5b1a
const IDLE = 0x8f8f8b
const BLOCKED = 0xd92d20
// The grid a click lands on: this wide around the driven gripper, at its height.
const GRID_RADIUS_M = 0.35
const MARKER_RADIUS_M = 0.018

/** One arm's markers: where it is aimed, a line down to the floor under that, and where a click sent it. */
interface Markers {
  target: THREE.Mesh<THREE.SphereGeometry, THREE.MeshBasicMaterial>
  drop: THREE.Line
  goal: THREE.Mesh<THREE.TorusGeometry, THREE.MeshBasicMaterial>
  path: THREE.Line
}

/** A gripper a click sent: the arm, and where, world frame, meters. */
export interface Click {
  arm: string
  position_m: [number, number, number]
}

/** A line drawn over the robot, never hidden behind it. */
function line(color: number, opacity: number): THREE.Line {
  const geometry = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()])
  const drawn = new THREE.Line(
    geometry,
    new THREE.LineBasicMaterial({ color, transparent: true, opacity, depthTest: false })
  )
  drawn.renderOrder = 10
  return drawn
}

function setLine(drawn: THREE.Line, from: THREE.Vector3, to: THREE.Vector3): void {
  drawn.geometry.setFromPoints([from, to])
}

/**
 * The robot scene as the keyboard drives it: every arm's target as a ball, the driven one in the accent, a goal a click
 * set as a ring with a line to it, and a grid at the driven gripper's height that a click lands on. Everything drawn
 * here is in the URDF's frame, which is the world frame the targets are in.
 */
class DriveScene extends Scene {
  // The URDF's frame, Z up, as the robot is turned into three.js's Y up.
  private readonly world = new THREE.Group()
  private readonly grid: THREE.PolarGridHelper
  private markers = new Map<string, Markers>()
  private arms: KeyboardArm[] = []
  private driven: string | null = null

  constructor(
    container: HTMLElement,
    private readonly actuatorArm: Map<number, string>,
    private readonly onClick: (click: Click) => void,
    private readonly onArm: (arm: string) => void
  ) {
    super(container)
    this.world.rotation.x = -Math.PI / 2
    this.scene.add(this.world)
    this.grid = new THREE.PolarGridHelper(GRID_RADIUS_M, 12, 5, 48, DRIVEN, 0xb9b9b4)
    // The helper lies in its XZ plane; the URDF's floor is its XY.
    this.grid.rotation.x = Math.PI / 2
    for (const material of [this.grid.material].flat()) {
      material.transparent = true
      material.opacity = 0.45
    }
    this.grid.visible = false
    this.world.add(this.grid)
  }

  /** The way the view faces, radians about the world's +Z from +X: what W drives toward. */
  heading(): number {
    const from = this.world.worldToLocal(this.camera.position.clone())
    const to = this.world.worldToLocal(this.controls.target.clone())
    return Math.atan2(to.y - from.y, to.x - from.x)
  }

  /** Every arm as the driver last reported it. */
  show(arms: KeyboardArm[], driven: string | null): void {
    this.arms = arms
    this.driven = driven
    for (const arm of arms) {
      const markers = this.markers.get(arm.name) ?? this.addMarkers(arm.name)
      const isDriven = arm.name === driven
      const color = arm.blocked ? BLOCKED : isDriven ? DRIVEN : IDLE
      const target = arm.target_m === null ? null : new THREE.Vector3(...arm.target_m)
      markers.target.visible = target !== null
      markers.drop.visible = target !== null && isDriven
      markers.target.material.color.setHex(color)
      if (target !== null) {
        markers.target.position.copy(target)
        setLine(markers.drop, target, new THREE.Vector3(target.x, target.y, 0))
      }
      const goal = arm.goal_m === null ? null : new THREE.Vector3(...arm.goal_m)
      markers.goal.visible = goal !== null
      markers.path.visible = goal !== null && target !== null
      if (goal !== null) {
        markers.goal.position.copy(goal)
        if (target !== null) setLine(markers.path, target, goal)
      }
      if (isDriven && target !== null) this.grid.position.copy(target)
    }
    this.grid.visible = arms.some((arm) => arm.name === driven && arm.target_m !== null)
    this.render()
  }

  private addMarkers(arm: string): Markers {
    const target = new THREE.Mesh(
      new THREE.SphereGeometry(MARKER_RADIUS_M, 24, 16),
      new THREE.MeshBasicMaterial({ color: DRIVEN, transparent: true, opacity: 0.85, depthTest: false })
    )
    target.renderOrder = 10
    const goal = new THREE.Mesh(
      new THREE.TorusGeometry(MARKER_RADIUS_M * 1.6, MARKER_RADIUS_M * 0.3, 8, 32),
      new THREE.MeshBasicMaterial({ color: DRIVEN, depthTest: false })
    )
    goal.renderOrder = 10
    const markers = { target, drop: line(DRIVEN, 0.5), goal, path: line(DRIVEN, 0.8) }
    this.world.add(markers.target, markers.drop, markers.goal, markers.path)
    this.markers.set(arm, markers)
    return markers
  }

  /** A tap on another arm drives that arm; anywhere else, the driven arm itself included, sends the driven gripper
   * there, across the grid, or with shift up and down a wall through it facing the view. */
  protected override tapped(actuator: number | null, event: PointerEvent): void {
    const arm = actuator === null ? undefined : this.actuatorArm.get(actuator)
    if (arm !== undefined && arm !== this.driven) {
      this.onArm(arm)
      return
    }
    const driven = this.arms.find((one) => one.name === this.driven)
    if (driven?.target_m === null || driven === undefined) return
    const at = new THREE.Vector3(...driven.target_m)
    const ray = this.raycaster.ray.clone().applyMatrix4(this.world.matrixWorld.clone().invert())
    let normal = new THREE.Vector3(0, 0, 1)
    if (event.shiftKey) {
      const heading = this.heading()
      normal = new THREE.Vector3(Math.cos(heading), Math.sin(heading), 0)
    }
    const hit = ray.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(normal, at), new THREE.Vector3())
    if (hit === null) return
    this.onClick({ arm: driven.name, position_m: [hit.x, hit.y, hit.z] })
  }
}

const BOX = 'relative size-full overflow-hidden'

/** The robot posed live with the keyboard driver's targets and goals over it; a click sends the driven gripper. */
export default function DriveSceneView(props: ComponentProps<typeof DriveSceneViewDrawn>) {
  return (
    <SceneBoundary className={BOX}>
      <DriveSceneViewDrawn {...props} />
    </SceneBoundary>
  )
}

function DriveSceneViewDrawn({
  urdf,
  joints,
  labels,
  actuatorArm,
  q,
  externalQ,
  arms,
  driven,
  headingRef,
  gizmoHost,
  onClick,
  onArm,
}: {
  urdf: string
  joints: UrdfJoint[]
  labels: ArmLabel[]
  actuatorArm: Map<number, string>
  q: number[] | undefined
  /** Where each joint of an external gripper stands, as the `state` topic's `external_q` has it. */
  externalQ: (number | null)[] | undefined
  arms: KeyboardArm[]
  driven: string | null
  /** Set to read the way the view faces, for the keys. */
  headingRef: React.RefObject<(() => number) | null>
  /** Where the world axes stand, clear of the sticks in the bottom corners; until it is mounted, nowhere. */
  gizmoHost: HTMLElement | null
  onClick: (click: Click) => void
  onArm: (arm: string) => void
}) {
  const container = useRef<HTMLDivElement>(null)
  const scene = useRef<DriveScene | null>(null)
  const [loading, setLoading] = useState(true)
  // What the scene reads from its callbacks, which outlive the render that made them.
  const latest = useRef({ q, externalQ, arms, driven, onClick, onArm })
  useLayoutEffect(() => {
    latest.current = { q, externalQ, arms, driven, onClick, onArm }
  })

  useEffect(() => {
    if (container.current === null) return
    const built = new DriveScene(
      container.current,
      actuatorArm,
      (click) => latest.current.onClick(click),
      (arm) => latest.current.onArm(arm)
    )
    scene.current = built
    headingRef.current = () => built.heading()
    built.load(urdf, joints, labels, () => setLoading(false))
    if (latest.current.q) built.pose(latest.current.q, latest.current.externalQ)
    built.show(latest.current.arms, latest.current.driven)
    return () => {
      headingRef.current = null
      built.dispose()
      scene.current = null
    }
  }, [urdf, joints, labels, actuatorArm, headingRef])

  useEffect(() => {
    if (q) scene.current?.pose(q, externalQ)
  }, [q, externalQ])

  useEffect(() => {
    if (gizmoHost !== null) scene.current?.mountGizmo(gizmoHost)
  }, [gizmoHost, urdf, joints, labels, actuatorArm, headingRef])

  useEffect(() => {
    scene.current?.show(arms, driven)
  }, [arms, driven])

  return (
    <div ref={container} className={BOX}>
      {loading && <Loading label="Loading the robot's meshes…" className="pointer-events-none absolute inset-0" />}
    </div>
  )
}
