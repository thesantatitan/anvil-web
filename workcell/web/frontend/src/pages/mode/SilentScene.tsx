import { useEffect, useRef, useState, type ComponentProps } from 'react'

import { motorsOf, type Health, type UrdfJoint } from '@/api/motors'
import { presetRobot, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Loading } from '@/components/Loading'
import { useArmLabels } from '@/pages/robot-info/data'
import { Scene } from '@/pages/robot-info/scene'
import { SceneBoundary } from '@/pages/robot-info/SceneBoundary'

const BOX = 'relative h-72 overflow-hidden rounded-md border border-line'

/** The preset `name`'s robot standing at zero, the motors `silent` names by arm and joint drawn red. */
export default function SilentScene(props: ComponentProps<typeof SilentSceneDrawn>) {
  return (
    <SceneBoundary className={BOX}>
      <SilentSceneDrawn {...props} />
    </SceneBoundary>
  )
}

function SilentSceneDrawn({
  name,
  wire,
  silent,
}: {
  name: string
  wire: WorkcellWire
  silent: { arm: string; joint: string }[]
}) {
  const container = useRef<HTMLDivElement>(null)
  const built = useRef<Scene | null>(null)
  const [robot, setRobot] = useState<{ urdf: string; joints: UrdfJoint[] } | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const labels = useArmLabels(wire, robot ? motorsOf(robot.joints) : [])
  const silentKey = JSON.stringify(silent)

  useEffect(() => {
    presetRobot(name).then(setRobot, setError)
  }, [name])

  useEffect(() => {
    if (container.current === null || robot === null) return
    const scene = new Scene(container.current)
    built.current = scene
    const health = new Map<number, Health>()
    for (const motor of motorsOf(robot.joints)) {
      const red = (JSON.parse(silentKey) as typeof silent).some(
        (found) => found.arm === motor.arm && found.joint === motor.joint
      )
      if (red) health.set(motor.actuator, 'fault')
    }
    scene.load(robot.urdf, robot.joints, labels, () => {
      setLoading(false)
      scene.tint(health, null)
    })
    return () => {
      scene.dispose()
      built.current = null
    }
  }, [robot, labels, silentKey])

  return (
    <div ref={container} className={BOX}>
      <ErrorNote error={error} className="m-4" />
      {loading && error === null && (
        <Loading
          label="Loading the robot's meshes…"
          family={wire.robot.arms[0]?.description.family}
          className="pointer-events-none absolute inset-0"
        />
      )}
    </div>
  )
}
