import { CircleAlert, TriangleAlert } from 'lucide-react'
import { useState, type PointerEvent } from 'react'

import { USB2_FALLBACK_TEXT } from '@/api/cameras'
import { call, client, type Schemas } from '@/api/client'
import { isLive } from '@/api/motors'
import { stream } from '@/api/stream'
import { lensLabel, type CameraConfig } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Serial } from '@/components/Serial'
import { Button } from '@/components/ui/Button'
import type { Tone } from '@/components/ui/Dot'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'
import { camerasOf, SLOW_SHARE, type Glance } from '@/pages/control/glance'

import { BringBackUsbController } from './BringBackUsbController'
import type { CameraSecond } from './cameraHistory'
import { SPANS_KEPT } from './canTraffic'
import { CARD_TONES, whole } from './cards'
import { pctText, WINDOW_TEXT } from './categories'
import { Stat } from './Stat'

// The chart's drawing, in its own units: a slot per reading kept, about a second each, a bar in each.
const SLOT = 5
const BAR = 3
const CHART_WIDTH = SPANS_KEPT * SLOT
const CHART_HEIGHT = 48
// The strip along the chart's top where a second that dropped frames is marked.
const DROP_MARK = 4

const ROLE_TEXT: Record<Schemas['CameraRole'], string> = { scene: 'Scene camera', wrist: 'Wrist camera' }
const USB_TEXT: Record<Schemas['UsbLink'], string | null> = {
  usb3: 'USB 3',
  usb2: 'USB 2',
  usb2_fallback: 'USB 2',
  unknown: null,
}

/** How a camera stands, in a word: red out, amber slow or dropping, green streaming, gray closed or starting. */
function standingOf(
  status: Schemas['CameraStatus'] | undefined,
  closed: boolean,
  dropping: boolean
): { tone: Tone; text: string } {
  if (status === undefined) return closed ? { tone: 'off', text: 'closed' } : { tone: 'bad', text: 'not open' }
  if (status.opening) return { tone: 'busy', text: 'opening' }
  if (status.error !== null) return { tone: 'bad', text: 'no video' }
  if (status.achieved_fps === null) return { tone: 'off', text: 'starting' }
  if (status.usb_link === 'usb2_fallback') return { tone: 'warn', text: 'USB 2' }
  if (camerasOf([status])?.slow) return { tone: 'warn', text: 'slow' }
  if (dropping) return { tone: 'warn', text: 'dropping frames' }
  return { tone: 'ok', text: 'streaming' }
}

/**
 * The cameras' details: each camera the workcell states as a card, with the rate it delivers, the frames it delivered
 * and dropped, a minute of its rate, and the mode it streams; then the counts of the whole, and a way to open again
 * the cameras that stopped.
 */
export function CameraDetails({
  glance,
  dropping,
  lostPct,
}: {
  glance: Glance
  /** The cameras dropping frames now, by name. */
  dropping: string[]
  lostPct: number | undefined
}) {
  const action = useAction()
  const wanted = (glance.saved?.cameras ?? []) as CameraConfig[]
  if (wanted.length === 0) {
    return <p className="text-sm text-muted">The workcell names no camera; add them in Settings.</p>
  }
  const open = glance.cameras
  const closed = open.length === 0
  const statusOf = (name: string) => open.find((status) => status.name === name)
  const delivering = wanted.filter((camera) => {
    const status = statusOf(camera.name)
    return status !== undefined && status.error === null && !status.opening
  }).length
  const frames = open.reduce((sum, status) => sum + status.frames, 0)
  const dropped = open.reduce((sum, status) => sum + status.frames_dropped, 0)
  const receivedPct = glance.shares?.frames_good_pct ?? null
  const lossy = receivedPct !== null && lostPct !== undefined && receivedPct < 100 - lostPct
  const recording = glance.recording?.recording === true
  return (
    <>
      <p className="text-sm text-muted">
        {closed
          ? 'The cameras are closed while no page shows them and no episode records them: showing one opens them.'
          : glance.sim === true
            ? 'The sim renders each camera from where it sits on the robot, at the size and rate its mode asks.'
            : 'Each camera sends frames at the rate its mode asks; a gap in its frame numbers is a frame its driver dropped.'}
      </p>
      <div className={cn('grid gap-3', wanted.length > 1 && 'lg:grid-cols-2')}>
        {wanted.map((camera) => (
          <CameraCard
            key={camera.name}
            camera={camera}
            status={statusOf(camera.name)}
            seconds={glance.cameraHistory.seconds[camera.name] ?? []}
            standing={standingOf(statusOf(camera.name), closed, dropping.includes(camera.name))}
            dropping={dropping.includes(camera.name)}
            sim={glance.sim === true}
          />
        ))}
      </div>
      {!closed && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          <Stat
            label="Streaming"
            value={`${delivering}/${wanted.length}`}
            sub="cameras delivering frames"
            tone={delivering === wanted.length ? 'ok' : 'bad'}
          />
          <Stat
            label="Frames received"
            value={receivedPct === null ? '—' : `${receivedPct.toFixed(1)}%`}
            sub={
              receivedPct === null
                ? pctText(glance.shares, receivedPct)
                : `worst camera, ${WINDOW_TEXT[glance.shares?.window ?? 'episode']}`
            }
            tone={receivedPct === null ? 'plain' : lossy ? 'warn' : 'ok'}
          />
          <Stat
            label="Dropped by the drivers"
            value={whole(dropped)}
            sub={`of ${whole(frames + dropped)} frames since opened`}
            tone={dropping.length > 0 ? 'warn' : dropped === 0 ? 'ok' : 'plain'}
          />
        </div>
      )}
      {isLive(glance.robot) && delivering < wanted.length && !closed && (
        <div className="flex flex-wrap items-center gap-3">
          <Button
            size="sm"
            disabled={recording || action.pending !== null}
            onClick={() =>
              action.run('cameras', async () => {
                await call(client.POST('/api/v1/cameras'))
                await stream.flush()
              })
            }
          >
            Open them again
          </Button>
          <span className="text-sm text-muted">
            {recording
              ? 'Once the recording ends: the episode keeps the cameras it started with.'
              : 'Plug a camera back in first; the arms do not move.'}
          </span>
          <ErrorNote error={action.error} className="w-full" />
        </div>
      )}
    </>
  )
}

/** Where a camera is plugged in as a person finds it: the USB port its `by-path` device names, `4.2` for port 2 of a hub
 * on port 4, else the device's own name. */
function portOf(device: string): string {
  const port = device.match(/-usb-\d+:([\d.]+):/)?.[1]
  return port === undefined ? (device.split('/').at(-1) ?? device) : `USB port ${port}`
}

/** One camera: how it stands, what it streams, the rate it delivers and the frames it delivered and dropped beside a
 * minute of its rate, and why it stopped, once it has. */
function CameraCard({
  camera,
  status,
  seconds,
  standing,
  dropping,
  sim,
}: {
  camera: CameraConfig
  status: Schemas['CameraStatus'] | undefined
  seconds: CameraSecond[]
  standing: { tone: Tone; text: string }
  dropping: boolean
  sim: boolean
}) {
  const streaming = status !== undefined && status.error === null && !status.opening
  const fps = streaming ? status.achieved_fps : null
  const askedFps = status?.fps ?? camera.mode.fps
  const device = status?.device ?? camera.device
  // A sim camera is named for its link as Settings adds it, and said by it only where it is not.
  const rendered =
    camera.link === null || camera.link === camera.name ? 'rendered by the sim' : `rendered from ${camera.link}`
  const where = sim ? rendered : device === '' ? null : portOf(device)
  const usb = USB_TEXT[status?.usb_link ?? 'unknown']
  const size = `${status?.width_px ?? camera.mode.width_px}×${status?.height_px ?? camera.mode.height_px}`
  const stream = [ROLE_TEXT[camera.role], where, usb, size, `${lensLabel(camera.lens)} lens`].filter(
    (part) => part !== null
  )
  return (
    <section
      aria-label={`${camera.name}: ${standing.text}`}
      className={cn('flex min-w-0 flex-col gap-2.5 rounded-md border p-3.5', CARD_TONES[standing.tone].frame)}
    >
      <header className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col">
          <span className="truncate text-[15px] font-semibold">{camera.name}</span>
          <span className="truncate text-xs text-muted" title={sim ? undefined : device}>
            {stream.join(' · ')}
          </span>
          <Serial serial={status?.serial} />
        </div>
        <span className={cn('shrink-0 text-xs font-semibold', CARD_TONES[standing.tone].text)}>{standing.text}</span>
      </header>
      {status?.error != null && (
        <p className="flex items-start gap-2 rounded-sm bg-card px-2.5 py-1.5 text-[13px] text-bad-ink">
          <CircleAlert className="mt-0.5 size-3.5 shrink-0" />
          <span className="min-w-0 break-words">{status.error}</span>
        </p>
      )}
      {status?.dead_usb_controller != null && status.device !== null && (
        <BringBackUsbController device={status.device} />
      )}
      {streaming && status.usb_link === 'usb2_fallback' && (
        <p className="flex items-start gap-2 rounded-sm bg-warn-bg px-2.5 py-1.5 text-[13px] text-warn">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
          <span className="min-w-0 break-words">Came up at USB 2, not USB 3. {USB2_FALLBACK_TEXT}</span>
        </p>
      )}
      <div className="grid grid-cols-2 items-start gap-x-4 gap-y-3 sm:grid-cols-[auto_auto_minmax(0,1fr)]">
        <Reading
          label="Rate"
          value={fps === null ? '—' : fps.toFixed(fps < 10 ? 1 : 0)}
          unit="fps"
          sub={`of ${askedFps} asked`}
        />
        <Reading
          label="Frames"
          value={streaming ? whole(status.frames) : '—'}
          sub={streaming ? `${whole(status.frames_dropped)} dropped` : 'since opened'}
          subTone={dropping ? 'warn' : undefined}
        />
        <div className="col-span-2 min-w-0 sm:col-span-1">
          <RateChart seconds={seconds} askedFps={askedFps} />
        </div>
      </div>
    </section>
  )
}

/** One of a camera's numbers, large, with what it counts above it and what it is of below. */
function Reading({
  label,
  value,
  unit,
  sub,
  subTone,
}: {
  label: string
  value: string
  unit?: string
  sub: string
  subTone?: 'warn'
}) {
  return (
    <div className="flex min-w-0 flex-col">
      <span className="text-[11px] font-semibold text-muted">{label}</span>
      <span className="font-mono text-[22px] leading-7 font-semibold whitespace-nowrap">
        {value}
        {unit && <span className="ml-1 text-xs font-normal text-muted">{unit}</span>}
      </span>
      <span
        className={cn(
          'font-mono text-xs whitespace-nowrap',
          subTone === 'warn' ? 'font-semibold text-warn' : 'text-muted'
        )}
      >
        {sub}
      </span>
    </div>
  )
}

/**
 * A minute of a camera's rate, a bar a reading: green at the rate its mode asks, amber where it ran slow, a red band
 * where it was out, and a red mark along the top over each second it dropped frames, under the line the rate asked
 * draws. A second under the pointer says its numbers below, where otherwise the minute is summed up in words.
 */
function RateChart({ seconds, askedFps }: { seconds: CameraSecond[]; askedFps: number }) {
  const [pointed, setPointed] = useState<number | null>(null)
  const bottom = CHART_HEIGHT - 1
  // Room above the rate asked, so its line stands clear of the drop marks.
  const top = Math.max(askedFps * 1.15, ...seconds.map((second) => second.fps ?? 0), 1)
  const tall = (fps: number) => (fps / top) * (bottom - DROP_MARK - 2)
  const first = SPANS_KEPT - seconds.length
  const slowBelow = askedFps * SLOW_SHARE
  const out = seconds.filter((second) => second.out).length
  const slow = seconds.filter((second) => second.fps !== null && second.fps < slowBelow).length
  const dropping = seconds.filter((second) => second.dropped > 0).length
  const at = pointed === null ? undefined : seconds[pointed]
  const point = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const slot = Math.floor(((event.clientX - box.left) / box.width) * SPANS_KEPT) - first
    setPointed(slot >= 0 && slot < seconds.length ? slot : null)
  }
  const [summary, tone] =
    seconds.length === 0
      ? ['Counting the first second', null]
      : out > 0
        ? [`No video for ${out} s`, 'bad']
        : slow > 0
          ? [`${slow} s under ${Math.round(slowBelow)} fps`, 'warn']
          : dropping > 0
            ? [`Frames dropped in ${dropping} s`, 'warn']
            : [`On rate: ${askedFps} fps`, null]
  return (
    <div className="flex flex-col gap-1">
      <svg
        viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`Frames a second over the last minute. ${summary}.`}
        className="h-12 w-full touch-none rounded-xs bg-card"
        onPointerMove={point}
        onPointerDown={point}
        onPointerLeave={() => setPointed(null)}
      >
        {pointed !== null && (
          <rect x={(first + pointed) * SLOT} y={0} width={SLOT} height={CHART_HEIGHT} className="fill-line-strong" />
        )}
        <line
          x1={0}
          x2={CHART_WIDTH}
          y1={bottom - tall(askedFps)}
          y2={bottom - tall(askedFps)}
          vectorEffect="non-scaling-stroke"
          className="stroke-line-strong"
        />
        {seconds.map((second, index) => {
          const x = (first + index) * SLOT
          return (
            // Keyed by its slot: each reading moves one slot left as the next comes in.
            <g key={index}>
              {second.out && (
                <rect x={x} y={DROP_MARK + 1} width={SLOT} height={bottom - DROP_MARK - 1} className="fill-bad/20" />
              )}
              {second.fps !== null && (
                <rect
                  x={x + 1}
                  y={bottom - tall(second.fps)}
                  width={BAR}
                  height={tall(second.fps)}
                  className={second.fps < slowBelow ? 'fill-warn-dot' : 'fill-ok/55'}
                />
              )}
              {second.dropped > 0 && <rect x={x + 1} y={1} width={BAR} height={DROP_MARK} className="fill-bad" />}
            </g>
          )
        })}
      </svg>
      <div className="flex h-4 items-center text-[11px] whitespace-nowrap text-muted">
        {at === undefined ? (
          <span
            className={cn(
              'flex min-w-0 items-center gap-1',
              tone === 'bad' && 'font-semibold text-bad-ink',
              tone === 'warn' && 'font-semibold text-warn'
            )}
          >
            {tone !== null && <TriangleAlert className="size-3 shrink-0" />}
            <span className="truncate">
              <span className={cn(tone === null && 'text-subtle')}>Last minute · </span>
              {summary}
            </span>
          </span>
        ) : (
          <span className="truncate text-ink tabular-nums">
            {seconds.length - (pointed ?? 0)} s ago ·{' '}
            {at.out
              ? 'no video'
              : at.fps === null
                ? 'opening'
                : `${at.fps.toFixed(at.fps < 10 ? 1 : 0)} fps · ${whole(at.dropped)} dropped`}
          </span>
        )}
      </div>
    </div>
  )
}
