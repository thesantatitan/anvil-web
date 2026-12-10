import { useEffect, useLayoutEffect, useRef, useState, type ComponentProps } from 'react'

import type { UrdfJoint } from '@/api/motors'
import { Loading } from '@/components/Loading'
import { Scene, type ArmLabel } from '@/pages/robot-info/scene'
import { SceneBoundary } from '@/pages/robot-info/SceneBoundary'

const BOX = 'relative size-full overflow-hidden'

/** The robot drawn from its URDF, posed by `q`, a sample of a recorded episode; drawn again only when a joint moves. */
export default function ReplayScene(props: ComponentProps<typeof ReplaySceneDrawn>) {
  return (
    <SceneBoundary className={BOX}>
      <ReplaySceneDrawn {...props} />
    </SceneBoundary>
  )
}

function ReplaySceneDrawn({
  urdf,
  joints,
  labels,
  q,
}: {
  urdf: string
  joints: UrdfJoint[]
  labels: ArmLabel[]
  q: number[] | undefined
}) {
  const container = useRef<HTMLDivElement>(null)
  const scene = useRef<Scene | null>(null)
  const [loading, setLoading] = useState(true)
  const latest = useRef(q)
  useLayoutEffect(() => {
    latest.current = q
  })

  useEffect(() => {
    if (container.current === null) return
    const built = new Scene(container.current)
    scene.current = built
    built.load(urdf, joints, labels, () => setLoading(false))
    if (latest.current) built.pose(latest.current)
    return () => {
      built.dispose()
      scene.current = null
    }
  }, [urdf, joints, labels])

  useEffect(() => {
    if (q) scene.current?.pose(q)
  }, [q])

  return (
    <div ref={container} className={BOX}>
      {loading && <Loading label="Loading the robot's meshes…" className="pointer-events-none absolute inset-0" />}
    </div>
  )
}
