import { useLayoutEffect, useRef, useState, type ComponentProps } from 'react'

import { call, client } from '@/api/client'
import type { UrdfJoint } from '@/api/motors'
import { presetRobot, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Loading } from '@/components/Loading'
import { cn } from '@/lib/utils'
import { SceneBoundary } from '@/pages/robot-info/SceneBoundary'

import { planPoses, type ZeroPlan } from './plan'
import { PreviewScene } from './previewScene'

const BOX = 'relative h-64 overflow-hidden rounded-md border border-line'

/** A preview as built: its scene, and the element it draws in, which is put in whichever box shows it. */
interface Built {
  host: HTMLDivElement
  scene: PreviewScene
  loaded: boolean
}

// The previews last shown and since taken off the page, the one off longest first, by what they draw. A robot shown
// again is back at once, where building it is a URDF parsed and every mesh sent to the GPU again. Each holds a WebGL
// context, of which a browser gives a page about sixteen, so only a few are kept.
const KEPT_MOST = 6
const kept = new Map<string, Built>()

/** Keeps a preview that has left the page for when `key` is shown again, letting the one off longest go. */
function keep(key: string, built: Built) {
  // One still loading, or a second of what is kept already, is of no use later.
  if (!built.loaded || kept.has(key)) return built.scene.dispose()
  kept.set(key, built)
  for (const [oldest, old] of kept) {
    if (kept.size <= KEPT_MOST) break
    kept.delete(oldest)
    old.scene.dispose()
  }
}

/**
 * Builds the preview of `robot` in `box`: on its table, standing in `plan`'s run and playing it where there is one,
 * seen as `view` says. `onLoaded` is called once its meshes are in.
 */
function build(
  box: HTMLElement,
  robot: { urdf: string; joints: UrdfJoint[] },
  plan: ZeroPlan | null,
  view: { wire: WorkcellWire; above: boolean; wrist: boolean },
  onLoaded: () => void
): Built {
  const { wire } = view
  const host = document.createElement('div')
  host.className = 'absolute inset-0'
  box.prepend(host)
  const scene = new PreviewScene(host)
  const built: Built = { host, scene, loaded: false }
  const poses = plan === null ? [] : planPoses(plan, wire, robot.joints)
  const axes = wire.robot.arms.flatMap((arm) => {
    const j1 = arm.description.joints.find((joint) => joint.motor === 'J1')
    return robot.joints.find((joint) => joint.arm === arm.name && joint.joint === j1?.name)?.name ?? []
  })
  const firstArm = wire.robot.arms[0]
  const wristJoints = ((firstArm?.description.joints ?? []) as { name: string }[]).slice(-3).flatMap((joint) => {
    return robot.joints.find((drawn) => drawn.arm === firstArm?.name && drawn.joint === joint.name)?.name ?? []
  })
  scene.load(robot.urdf, robot.joints, [], () => {
    built.loaded = true
    onLoaded()
    if (poses[0]) scene.pose(poses[0])
    scene.showTable(axes)
    scene.play(poses, axes)
    if (view.wrist) scene.viewWrist(wristJoints)
    if (!view.above) return
    scene.markBase(axes)
    scene.viewFromAbove()
  })
  // Framed as its meshes arrive: standing in the run's first move, its tallest, the whole run stays in view.
  if (poses[1]) scene.pose(poses[1])
  return built
}

/**
 * The preset `name`'s robot, `wire` its workcell, on a table whose edge runs behind its base. With `motion` it plays the
 * run that zeroes its arms' joint 1 again, as switching an OpenYAM's mount does, and shades the space that run sweeps;
 * `above`, it is seen from above with its bases in the accent, for how they sit against the table edge; `wrist`, its
 * first arm's wrist is seen close up, its last three joints, for a family whose versions differ there. One that leaves
 * the page is kept as it was, so the same robot shown again is there at once.
 */
export default function RobotPreview(props: Omit<ComponentProps<typeof RobotPreviewDrawn>, 'drawn'>) {
  // What is drawn, a preset's robot from one side. Each is a preview of its own, so one starts as its own was left.
  const drawn = `${props.name} ${props.motion ?? false} ${props.above ?? false} ${props.wrist ?? false}`
  return (
    <SceneBoundary className={cn(BOX, props.className)}>
      <RobotPreviewDrawn key={drawn} drawn={drawn} {...props} />
    </SceneBoundary>
  )
}

function RobotPreviewDrawn({
  drawn,
  name,
  wire,
  motion = false,
  above = false,
  wrist = false,
  className,
}: {
  /** What names the preview among those kept. */
  drawn: string
  name: string
  wire: WorkcellWire
  motion?: boolean
  above?: boolean
  wrist?: boolean
  className?: string
}) {
  const container = useRef<HTMLDivElement>(null)
  // A run being played draws every frame, on the page or off it, so it is built each time and never kept.
  const [loading, setLoading] = useState(() => motion || !kept.has(drawn))
  const [error, setError] = useState<unknown>(null)
  const description = wire.robot.arms[0]?.description
  const variant = description ? `${description.family}/v${description.version}` : null

  // Before the page is painted, so one kept from before is there in the frame that asks for it.
  useLayoutEffect(() => {
    const box = container.current
    if (box === null) return
    let current = true
    let built = motion ? undefined : kept.get(drawn)
    if (built !== undefined) {
      kept.delete(drawn)
      box.prepend(built.host)
    } else {
      const plan = { params: { query: { variant: variant ?? '', joints: ['joint_1'] } } }
      Promise.all([
        presetRobot(name),
        motion ? call(client.GET('/api/v1/zeroing/plan', plan)) : Promise.resolve(null),
      ]).then(
        ([robot, planned]) => {
          if (!current) return
          built = build(box, robot, planned as ZeroPlan | null, { wire, above, wrist }, () => {
            if (current) setLoading(false)
          })
        },
        (error: unknown) => current && setError(error)
      )
    }
    return () => {
      current = false
      if (built === undefined) return
      built.host.remove()
      if (motion) built.scene.dispose()
      else keep(drawn, built)
    }
  }, [drawn, name, variant, wire, motion, above, wrist])

  return (
    <div
      ref={container}
      className={cn(
        BOX,
        '[&_canvas]:transition-opacity [&_canvas]:duration-200',
        loading && '[&_canvas]:opacity-0',
        className
      )}
    >
      <ErrorNote error={error} className="m-4" />
      {loading && error === null && (
        <Loading
          label="Loading the robot…"
          family={description?.family}
          className="pointer-events-none absolute inset-0"
        />
      )}
    </div>
  )
}
