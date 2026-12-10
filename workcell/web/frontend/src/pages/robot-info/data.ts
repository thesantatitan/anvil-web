import { useCallback, useEffect, useMemo, useState } from 'react'

import { call, client, type RobotStatus, type Schemas } from '@/api/client'
import { useOnReconnect } from '@/api/stream'
import { armsOf, type Motor } from '@/api/motors'
import { drivenGripperOf, type WorkcellWire } from '@/api/workcell'
import { usePoll } from '@/lib/usePoll'

import type { ArmLabel } from './scene'

export type HardwareReport = Schemas['HardwareReport']
export type CanLink = Schemas['CanLink']

// How often the live hardware report, each link's counters, is read while the robot is up.
const HARDWARE_PERIOD_MS = 1000

/**
 * What a call answered, why it was refused, and a way to ask again: `undefined` while the first answer is coming, and
 * while `load` is `null`, nothing to ask yet. An answer the same as the last keeps the last, so asking again rebuilds
 * nothing that depends on it.
 */
export function useLoaded<T>(load: (() => Promise<T>) | null): {
  value: T | undefined
  error: unknown
  reload: () => void
} {
  const [value, setValue] = useState<T | undefined>(undefined)
  const [error, setError] = useState<unknown>(null)
  const reload = useCallback(() => {
    if (load === null) return
    load().then(
      (loaded) => {
        setValue((last) => (JSON.stringify(last) === JSON.stringify(loaded) ? last : loaded))
        setError(null)
      },
      (refused: unknown) => setError(refused)
    )
  }, [load])
  useEffect(reload, [reload])
  useOnReconnect(reload)
  return load === null ? { value: undefined, error: null, reload } : { value, error, reload }
}

/** Whether there is a loop for `GET /hardware` to report live, rather than a probe of every bus. */
function hasLoop(robot: RobotStatus | undefined): boolean {
  return robot !== undefined && robot.phase !== 'down' && robot.phase !== 'starting'
}

/**
 * The hardware report, read every second while the robot has a loop: the links each arm is on and their counters.
 * While it is down, only `scan()` reads it, since that probes and configures every CAN interface on the box.
 */
export function useHardware(robot: RobotStatus | undefined) {
  // With whether the robot had a loop when it was read: a report from before it came up or went down is stale.
  const [read, setRead] = useState<{ live: boolean; report: HardwareReport; at: Date } | undefined>(undefined)
  const [error, setError] = useState<unknown>(null)
  const [scanning, setScanning] = useState(false)
  const live = hasLoop(robot)

  // A report that lands after the robot went down is dropped below, as one of a robot no longer there.
  const poll = useCallback(() => {
    call(client.GET('/api/v1/hardware')).then(
      (report) => {
        setRead({ live: true, report, at: new Date() })
        setError(null)
      },
      (refused: unknown) => setError(refused)
    )
  }, [])
  usePoll(poll, live ? HARDWARE_PERIOD_MS : null)

  const scan = useCallback(async () => {
    setScanning(true)
    setError(null)
    try {
      setRead({ live: false, report: await call(client.POST('/api/v1/hardware/probe')), at: new Date() })
    } catch (refused) {
      setError(refused)
    } finally {
      setScanning(false)
    }
  }, [])

  // A read from before the robot came up or went down is of a robot no longer there: once it changes, none is shown
  // until the next, rather than a scan from before an Activate coming back after the Deactivate.
  if (read !== undefined && read.live !== live) setRead(undefined)
  const current = read?.live === live ? read : undefined
  const report = current?.report
  // When `report` was read, by this page's clock.
  const readAt = current?.at
  return useMemo(() => ({ report, readAt, error, scanning, scan, live }), [report, readAt, error, scanning, scan, live])
}

/** The saved workcell's arm by its name, `undefined` for one it does not have. */
export function armOf(wire: WorkcellWire | null | undefined, arm: string) {
  return wire?.robot.arms.find((candidate) => candidate.name === arm)
}

/**
 * What the page calls an arm: by its side and role, as the saved workcell states them, else by its name. A follower is
 * an arm where nothing leads it.
 */
export function armLabel(wire: WorkcellWire | null | undefined, arm: string): string {
  const stated = armOf(wire, arm)
  if (stated === undefined) return arm
  const led = wire?.robot.arms.some((candidate) => candidate.role === 'leader')
  const role = stated.role === 'leader' ? 'leader' : led ? 'follower' : 'arm'
  if (stated.side === null) return role.charAt(0).toUpperCase() + role.slice(1)
  return `${stated.side === 'left' ? 'Left' : 'Right'} ${role}`
}

/** A motor's CAN ID, its slave ID as the saved workcell's description states it; `undefined` where it states none. */
export function slaveIdOf(wire: WorkcellWire | null | undefined, arm: string, joint: string): number | undefined {
  const statedArm = armOf(wire, arm)
  if (statedArm === undefined) return undefined
  const gripper = drivenGripperOf(statedArm)
  const stated = [...statedArm.description.joints, ...(gripper ? [gripper.joint] : [])]
  return stated.find((candidate) => candidate.name === joint)?.slave_id
}

/** The workcell's URDF, as the robot view draws it. */
export async function fetchUrdf(): Promise<string> {
  const reply = await fetch('/api/v1/workcell/urdf')
  if (!reply.ok) throw new Error(`GET /workcell/urdf answered ${reply.status}: ${await reply.text()}`)
  return reply.text()
}

/**
 * Each arm's label as the 3D view stands it beside the arm, at the arm's first actuator. By their text, so a save that
 * changes nothing about the arms, a keep-out box, leaves a scene built on them standing.
 */
export function useArmLabels(saved: WorkcellWire | null | undefined, motors: Motor[]): ArmLabel[] {
  const labelsKey = JSON.stringify(
    armsOf(motors).map((arm) => ({
      text: armLabel(saved, arm).replace(/ arm$/, '').toUpperCase(),
      actuator: motors.find((motor) => motor.arm === arm)?.actuator ?? 0,
    }))
  )
  return useMemo(() => JSON.parse(labelsKey) as ArmLabel[], [labelsKey])
}
