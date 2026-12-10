import { History, ScanSearch, Square } from 'lucide-react'
import { Suspense, lazy, useMemo, type ReactNode } from 'react'

import { call, client, type RobotStatus } from '@/api/client'
import { useExperimental } from '@/api/experimental'
import { useCollisions } from '@/api/collisions'
import { severityLabel } from '@/api/findings'
import { canStateLabel, isLive, type UrdfJoint } from '@/api/motors'
import { robotName, type CameraConfig, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Loading } from '@/components/Loading'
import { Button } from '@/components/ui/Button'
import { Spinner } from '@/components/ui/Spinner'
import { useHealth } from '@/health/context'
import { cn } from '@/lib/utils'

import type { Glance } from '../control/glance'
import type { FrustumCamera } from './cameraFrustums'
import { CollisionsCard } from './Collisions'
import { armLabel, useArmLabels, useHardware, useLoaded } from './data'
import { KeepOutRows } from './KeepOut'
import { MotorDialog, MotorList } from './MotorList'
import { loopReadings, scannedReadings, type ReadingSource } from './readings'
import { clipLengthS, useFaultReplay } from './useFaultReplay'
import { useKeepOut } from './useKeepOut'
import { frustumCameras } from './layers'
import { ViewLayers } from './ViewLayers'

// three.js and the URDF loader are most of the page's weight; only this view needs them.
const RobotScene = lazy(() => import('./RobotScene'))

const loadTcpLinks = () => call(client.GET('/api/v1/workcell/urdf/tcp_links'))

/**
 * The robot view: the URDF posed live with how to use it under it, and beside it the motors, and on the hardware what is
 * plugged in. A motor at fault is red in the view and in the list, and nowhere else here. A motor tapped, in the list or the view, opens its details; `selected` is the one open.
 */
export function RobotView({
  glance,
  joints,
  selected,
  onSelect,
}: {
  glance: Glance
  joints: UrdfJoint[] | undefined
  selected: number | null
  onSelect: (actuator: number | null) => void
}) {
  const { robot, motors, saved, hardware } = glance
  const { urdf, preferences, open: openDetails } = useHealth()
  const labels = useArmLabels(saved, motors)
  const { collisions } = useCollisions({ follow: true, read: saved !== null && saved !== undefined })
  const keepOut = useKeepOut(collisions, robot)
  // A fault selects its joint until the operator picks another.
  const faulted = motors.find((motor) => {
    const motorHealth = glance.health.get(motor.actuator)
    return motorHealth === 'fault' || motorHealth === 'unreachable'
  })
  // While the latest fault is replayed, the view draws the robot as the loop read it then, health and all.
  const replay = useFaultReplay(`${faulted?.actuator ?? ''} ${robot?.phase ?? ''}`)
  const replayed = replay.frame?.state
  const state = replayed ?? glance.state
  const shown = selected ?? faulted?.actuator ?? null
  // With no loop to read the motors, what a scan of the CAN interfaces read of them while the robot is down.
  const scanned = useMemo(() => scannedReadings(hardware.report, saved, motors), [hardware.report, saved, motors])
  const readings = useMemo(() => (state ? loopReadings(state, motors) : scanned), [state, motors, scanned])
  // A motor at fault is red in the view as in the list, whichever read it.
  const health = useMemo(
    () => new Map(motors.map((motor) => [motor.actuator, readings?.get(motor.actuator)?.health ?? 'off'])),
    [motors, readings]
  )
  const source: ReadingSource = replayed
    ? 'replay'
    : state
      ? isLive(robot)
        ? 'live'
        : 'last'
      : scanned
        ? 'scan'
        : 'none'
  const experimental = useExperimental()
  const variant = saved?.robot.arms[0]?.description
  const reach = preferences?.view_reach_envelope ?? false
  // Each off until the preferences are read.
  const tint = preferences?.view_tint ?? 'off'
  const clampFlash = preferences?.view_clamp_flash === true
  const targetGhost = preferences?.view_target_ghost === true
  const gripperTrails = preferences?.view_gripper_trails === true
  const overlays = useMemo(
    () => ({ tint, clampFlash, targetGhost, gripperTrails }),
    [tint, clampFlash, targetGhost, gripperTrails]
  )
  const tcpLinks = useLoaded(saved ? loadTcpLinks : null).value
  const frustums = useFrustums(saved, preferences?.view_frustums)

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 p-3 md:flex-row">
      <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-3">
        <div className="relative min-h-60 flex-1 overflow-hidden rounded-md bg-[#f7f7f5]">
          <span className="absolute top-3 left-3 z-10 font-mono text-[11px] tracking-[0.06em] text-muted">
            {variant ? `${robotName(variant.family, variant.version).toUpperCase()} · ` : ''}
            {replay.frame
              ? `REPLAY · ${replay.frame.beforeS.toFixed(1)} S BEFORE THE FAULT`
              : state === undefined
                ? 'NOT LIVE · WAITING FOR POSE'
                : isLive(robot)
                  ? robot?.phase === 'estopped'
                    ? 'LIVE POSE · FROZEN BY THE E-STOP'
                    : 'LIVE POSE'
                  : 'LAST POSE BEFORE THE FAULT'}
          </span>
          <div className="absolute top-2.5 right-2.5 z-10 flex flex-col items-end gap-2">
            <ViewLayers preferences={preferences} cameras={frustumCameras(saved)} sim={robot?.sim === true} />
          </div>
          {replay.clip && (
            <Button
              size="sm"
              className="absolute right-2.5 bottom-2.5 z-10 bg-card/85"
              onClick={replay.frame ? replay.stop : replay.play}
              title={`The ${clipLengthS(replay.clip).toFixed(1)} s before ${replay.clip.why}, at ${new Date(replay.clip.at).toLocaleTimeString()}`}
            >
              {replay.frame ? <Square className="size-4" /> : <History className="size-4" />}
              {replay.frame ? 'Stop the replay' : 'Replay the fault'}
            </Button>
          )}
          {replay.clip && replay.frame && (
            <span className="absolute right-2.5 bottom-14 left-2.5 z-10 rounded-sm bg-card/85 px-2 py-1 text-xs text-ink">
              {replay.frame.beforeS.toFixed(1)} s before {replay.clip.why}, at{' '}
              {new Date(replay.clip.at).toLocaleTimeString()}
            </span>
          )}
          {urdf.error !== null && <ErrorNote error={urdf.error} className="m-10" />}
          {urdf.value !== undefined && joints !== undefined && (
            <Suspense fallback={<Loading label="Loading the 3D view…" className="absolute inset-0" />}>
              <RobotScene
                urdf={urdf.value}
                joints={joints}
                labels={labels}
                state={state}
                overlays={overlays}
                tcpLinks={tcpLinks}
                health={health}
                selected={shown}
                onSelect={onSelect}
                keepOut={keepOut.keepOut}
                reach={reach}
                cameras={frustums}
                collisions={replay.frame ? undefined : robot?.collisions}
                frames
              />
            </Suspense>
          )}
        </div>
        <div className="flex shrink-0 flex-col gap-1.5 rounded-md bg-surface px-4 py-2.5">
          <span className="font-semibold">Tap a joint for details</span>
          <span className="text-[13px] leading-[18px] text-muted">
            A joint turns red when its motor reports a fault or stops replying: check that joint's cable first.{' '}
            {replay.clip && 'Replay the fault plays back the seconds before the latest one. '}Drag to turn the view, or
            tap an axis at its bottom left to look along it. Layers, at its top right, turns each thing it draws over
            the robot on or off, the coordinate frames among them.
          </span>
        </div>
      </div>
      <MotorDialog
        motor={motors.find((candidate) => candidate.actuator === selected)}
        reading={selected === null ? undefined : readings?.get(selected)}
        scannedAt={source === 'scan' ? hardware.readAt : undefined}
        saved={saved}
        down={robot?.phase === 'down'}
        sim={robot?.sim === true}
        onClose={() => onSelect(null)}
      />
      <div className="flex w-full shrink-0 flex-col gap-3 md:w-72">
        <MotorList
          glance={glance}
          readings={readings}
          source={source}
          selected={shown}
          onSelect={onSelect}
          onOpenAll={() => openDetails('motors')}
        />
        {robot?.sim === false && <Connections robot={robot} hardware={hardware} saved={saved} />}
        {saved && experimental.collision_avoidance && (
          <CollisionsCard
            collisions={robot?.collisions ?? []}
            live={isLive(robot)}
            urdf={urdf.value}
            joints={joints}
            saved={saved}
            keepOut={
              collisions && (
                <KeepOutRows
                  boxes={collisions.boxes}
                  tones={keepOut.keepOut.tones}
                  gaps={keepOut.gaps}
                  live={isLive(robot)}
                />
              )
            }
          />
        )}
      </div>
    </div>
  )
}

function Dot({ tone }: { tone: 'ok' | 'bad' | 'none' | 'off' }) {
  return (
    <span
      className={cn(
        'size-2 shrink-0 rounded-full',
        tone === 'ok' && 'bg-ok',
        tone === 'bad' && 'bg-bad',
        tone === 'off' && 'bg-off',
        tone === 'none' && 'border-[1.5px] border-off'
      )}
    />
  )
}

function Row({ tone, port, children }: { tone: 'ok' | 'bad' | 'none' | 'off'; port: string; children: ReactNode }) {
  return (
    <div className="flex min-h-5 items-center gap-2 text-[13px]">
      <Dot tone={tone} />
      <span className="w-20 shrink-0 truncate font-mono text-[11px] text-muted" title={port}>
        {port}
      </span>
      <span className="min-w-0 truncate">{children}</span>
    </div>
  )
}

// CAN controller states in which the link still carries frames.
const LINK_OK = new Set(['ERROR-ACTIVE', 'ERROR-WARNING'])

/** What is plugged in on the hardware: each arm's link while the robot is up, red only for a link that carries no
 * frames, and the probe of every bus while down. A motor's fault is its own, said in the list above. */
function Connections({
  robot,
  hardware,
  saved,
}: {
  robot: RobotStatus | undefined
  hardware: ReturnType<typeof useHardware>
  saved: WorkcellWire | null | undefined
}) {
  const report = hardware.report

  return (
    <div className="flex w-full shrink-0 flex-col gap-1 rounded-md border border-line px-3.5 py-3">
      <span className="mb-0.5 flex items-center justify-between text-xs font-semibold text-muted">
        Connections
        {!hardware.live && (
          <Button
            variant="ghost"
            size="sm"
            className="-my-2 -mr-2 h-8 px-2 text-xs"
            disabled={hardware.scanning || robot?.phase !== 'down'}
            onClick={() => void hardware.scan()}
            title="Probes every CAN interface for motors, reads each one's status, position and temperatures, and runs the saved workcell's readiness check; holds the robot down meanwhile"
          >
            {hardware.scanning ? <Spinner className="size-3.5" /> : <ScanSearch className="size-3.5" />}
            Scan CAN interfaces
          </Button>
        )}
      </span>
      {report?.links?.map((link) => {
        const linkBad = link.state !== null && !LINK_OK.has(link.state)
        return (
          <Row key={link.interface} tone={linkBad ? 'bad' : 'ok'} port={link.interface}>
            <span className="font-medium">
              {link.arm ? armLabel(saved, link.arm) : 'No arm'}
              {link.state !== null && <span className="text-muted"> · {canStateLabel(link.state)}</span>}
            </span>
          </Row>
        )
      })}
      {report?.interfaces?.map((probed) => (
        <Row
          key={probed.interface}
          tone={probed.error ? 'bad' : probed.motors.length > 0 ? 'ok' : 'none'}
          port={probed.interface}
        >
          <span className={probed.motors.length > 0 ? 'font-medium' : 'text-muted'} title={probed.error ?? undefined}>
            {probed.error
              ? 'Did not open'
              : probed.motors.length === 0
                ? 'No device'
                : `${probed.motors.length} motors${
                    probed.identified?.family
                      ? ` · ${probed.identified.family}${probed.identified.side ? ` ${probed.identified.side}` : ''}${probed.identified.role ? ` ${probed.identified.role}` : ''}`
                      : ''
                  }`}
          </span>
        </Row>
      ))}
      {report?.interfaces?.length === 0 && !hardware.live && (
        <span className="text-[13px] leading-[18px] text-muted">
          No CAN interface is up on the robot&apos;s computer. Check the CAN interface is plugged in.
        </span>
      )}
      {report === undefined && !hardware.live && (
        <span className="text-[13px] leading-[18px] text-muted">
          The robot is inactive. Scan CAN interfaces to see what answers on each, and to read the motors without
          activating.
        </span>
      )}
      {report?.report && !report.report.ok && (
        <span
          className="text-[13px] leading-[18px] text-bad-ink"
          title={report.report.findings
            .map((finding) => `${severityLabel(finding.severity)} · ${finding.subject}: ${finding.detail}`)
            .join('\n')}
        >
          {report.report.summary}
        </span>
      )}
      <ErrorNote error={hardware.error} className="mt-1 px-2.5 py-1.5 text-xs" />
    </div>
  )
}

const loadLenses = () => call(client.GET('/api/v1/workcell/lenses'))

/**
 * Each of the workcell's cameras on a robot link at its lens's field of view, but those `shown` turns off, by their text
 * so a reload of the same workcell leaves the frustums and their feeds standing; none until the preferences are read, so
 * the view opens no camera it is not to draw.
 */
function useFrustums(
  saved: WorkcellWire | null | undefined,
  shown: Record<string, boolean> | undefined
): FrustumCamera[] {
  const lenses = useLoaded(loadLenses).value
  const key = JSON.stringify(
    shown !== undefined && lenses !== undefined
      ? ((saved?.cameras ?? []) as CameraConfig[]).flatMap(({ name, link, lens }) => {
          const fov = lenses.find((option) => option.lens === lens)
          return link === null || fov === undefined || shown[name] === false
            ? []
            : [{ name, link, fov_h_deg: fov.fov_h_deg, fov_v_deg: fov.fov_v_deg }]
        })
      : []
  )
  return useMemo(() => JSON.parse(key) as FrustumCamera[], [key])
}
