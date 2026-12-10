import { useEffect, useRef, useState, type ComponentProps } from 'react'

import type { UrdfJoint } from '@/api/motors'
import type { LockAxis, LockFrame } from '@/api/teleop'
import { Loading } from '@/components/Loading'
import { SceneBoundary } from '@/pages/robot-info/SceneBoundary'

import { AxisLockScene } from './axisLockScene'

const BOX = 'relative h-72 overflow-hidden rounded-md'

/** The robot in 3D at `q`, one arm's tool frame marked with the axes a lock keeps, each toggled by a click. */
export default function AxisLockView(props: ComponentProps<typeof AxisLockViewDrawn>) {
  return (
    <SceneBoundary className={BOX}>
      <AxisLockViewDrawn {...props} />
    </SceneBoundary>
  )
}

function AxisLockViewDrawn({
  urdf,
  joints,
  q,
  tcpLink,
  frame,
  kept,
  onToggle,
}: {
  urdf: string
  joints: UrdfJoint[]
  q: number[] | null
  tcpLink: string
  frame: LockFrame
  kept: LockAxis[]
  onToggle: (axis: LockAxis) => void
}) {
  const container = useRef<HTMLDivElement>(null)
  const [scene, setScene] = useState<AxisLockScene | null>(null)
  const [loading, setLoading] = useState(true)
  // The latest toggle, so the scene built once keeps calling the one the last render was given.
  const toggle = useRef(onToggle)
  useEffect(() => {
    toggle.current = onToggle
  })

  useEffect(() => {
    if (container.current === null) return
    setLoading(true)
    const built = new AxisLockScene(container.current, (axis) => toggle.current(axis))
    // A scene taken down before its meshes are in is not handed over when they arrive.
    let current = true
    built.load(urdf, joints, [], () => {
      if (!current) return
      setLoading(false)
      setScene(built)
    })
    return () => {
      current = false
      built.dispose()
      setScene(null)
    }
  }, [urdf, joints])

  useEffect(() => {
    if (scene !== null && q !== null) scene.pose(q)
  }, [scene, q])

  useEffect(() => {
    scene?.show(tcpLink, frame, kept)
  }, [scene, tcpLink, frame, kept])

  return (
    <div ref={container} className={BOX}>
      {loading && <Loading label="Loading the 3D view…" className="pointer-events-none absolute inset-0" />}
    </div>
  )
}
