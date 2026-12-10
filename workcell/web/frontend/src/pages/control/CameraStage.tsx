import { Camera, LayoutGrid, LayoutTemplate, OctagonPause } from 'lucide-react'
import { useMemo, useState, type ReactNode } from 'react'

import type { Schemas } from '@/api/client'
import { gapLabel, holdOf, pairLabel } from '@/api/collisions'
import type { CameraConfig, WorkcellWire } from '@/api/workcell'
import { CameraView } from '@/components/CameraView'
import { FullscreenToggle } from '@/components/Fullscreen'
import { useHealth } from '@/health/context'
import { cn } from '@/lib/utils'

import { camerasOf, type Glance } from './glance'
import { clockText } from './time'

type CameraStatus = Schemas['CameraStatus']
type Mode = 'focus' | 'grid'
/** The outline the stage carries while a collision rule acts: the stop holding the arms, or only a warning. */
type Ring = 'holding' | 'warning' | null

// The big camera, under Focus, at up to this rate and the thumbnails at the last; every camera in the grid at the next.
const BIG_RATE_HZ = 30
const GRID_RATE_HZ = 15
const TINY_RATE_HZ = 5
// A soft amber outline around the feed of a camera short of its rate or dropping frames, so a glance says which one;
// the Cameras tile says the rest.
const SHORT_RING = 'pointer-events-none absolute z-10 ring-3 ring-warn/60 ring-inset'
// The view this browser last chose, kept for the next visit.
const MODE_KEY = 'anvil.cameras.mode'

const MODES: { id: Mode; label: string; Icon: typeof LayoutTemplate }[] = [
  { id: 'focus', label: 'Focus: one camera big, the rest small over its corner', Icon: LayoutTemplate },
  { id: 'grid', label: 'Grid: every camera the same size', Icon: LayoutGrid },
]

function readMode(): Mode {
  try {
    return localStorage.getItem(MODE_KEY) === 'grid' ? 'grid' : 'focus'
  } catch {
    return 'focus'
  }
}

function keepMode(mode: Mode): void {
  try {
    localStorage.setItem(MODE_KEY, mode)
  } catch {
    // A browser that keeps nothing shows Focus on the next visit.
  }
}

/**
 * The cameras, as Focus, one big, the scene camera to start with, the rest small over its corner, a small one tapped
 * swapping in; or as a grid, every camera the same size. In full screen, edge to edge, its buttons leaving the corner to
 * the way back and fading with it while the pointer rests.
 */
export function CameraStage({
  glance,
  fullscreen = false,
  idle = false,
}: {
  glance: Glance
  fullscreen?: boolean
  idle?: boolean
}) {
  const { recording } = glance
  const cameras = useMemo(() => staged(glance.saved, glance.cameras), [glance.saved, glance.cameras])
  const [mode, setMode] = useState(readMode)
  const [focus, setFocus] = useState<string | null>(null)
  const { camerasDropping } = useHealth()
  // One with no video at all is out, not short: the Cameras tile says that, in red.
  const short = cameras
    .filter((camera) => camera.error === null)
    .filter((camera) => camerasOf([camera])?.slow === true || camerasDropping.includes(camera.name))
    .map((camera) => camera.name)

  const isRecording = recording?.recording === true
  const elapsed = isRecording ? (recording.elapsed_s ?? 0) : 0
  const collisions = glance.robot?.collisions ?? []
  const hold = holdOf(collisions)
  const ring: Ring = hold !== null ? 'holding' : collisions.length > 0 ? 'warning' : null

  return (
    <div
      data-testid="cameras"
      className={cn('relative min-h-70 flex-1 overflow-hidden bg-ink', fullscreen ? 'rounded-none' : 'rounded-lg')}
    >
      {glance.saved === undefined ? null : cameras.length === 0 ? (
        <div className="flex size-full flex-col items-center justify-center gap-2.5 text-subtle">
          <Camera className="size-11" strokeWidth={1.5} />
          <span className="text-lg font-medium">No cameras</span>
          <span className="max-w-90 text-center text-sm">
            The workcell names no camera, so an episode records the robot alone. Settings › Cameras adds them.
          </span>
        </div>
      ) : mode === 'grid' && cameras.length > 1 ? (
        <Grid cameras={cameras} short={short} />
      ) : (
        <Focus
          cameras={cameras}
          short={short}
          focus={focus}
          onFocus={setFocus}
          // Inside the recording's outline, and round as the stage is while it is not the whole screen.
          edge={cn(
            isRecording ? 'inset-[5px]' : 'inset-0',
            !fullscreen && (isRecording ? 'rounded-[15px]' : 'rounded-lg')
          )}
        />
      )}
      <HoldRing ring={ring} fullscreen={fullscreen} inside={isRecording} />
      {isRecording && (
        <span
          aria-hidden
          className={cn(
            'pointer-events-none absolute inset-0 z-20 ring-5 ring-accent ring-inset',
            !fullscreen && 'rounded-lg'
          )}
        />
      )}
      <div className={cn('absolute right-3 z-20 flex items-center gap-2', fullscreen ? 'top-16' : 'top-3')}>
        {cameras.length > 1 && (
          <div
            className={cn(
              'flex items-center gap-0.5 rounded-md bg-ink/70 p-0.5 text-white transition-opacity duration-300',
              idle && 'opacity-0'
            )}
          >
            {MODES.map(({ id, label, Icon }) => (
              <StageButton
                key={id}
                label={label}
                pressed={mode === id}
                onClick={() => {
                  setMode(id)
                  keepMode(id)
                }}
              >
                <Icon className="size-5" />
              </StageButton>
            ))}
          </div>
        )}
        {isRecording && (
          <div className="flex h-12 items-center gap-3 rounded-md bg-ink px-4 text-white">
            <span className="size-3 animate-pulse rounded-full bg-bad" />
            <span className="font-bold tracking-[0.08em]">REC</span>
            <span className="font-mono text-[26px] font-medium">{clockText(elapsed)}</span>
          </div>
        )}
        <FullscreenToggle
          className={cn(
            'size-12 rounded-md bg-ink/70 text-white transition-opacity duration-300 hover:bg-ink hover:text-white',
            idle && 'opacity-0'
          )}
        />
      </div>
      <div className="pointer-events-none absolute bottom-3 left-3 z-20 flex flex-col items-start gap-1.5">
        {hold !== null && (
          <div
            data-testid="collision-hold"
            className="flex animate-hold-flash items-center gap-2 rounded-sm bg-hold px-3 py-1.5 text-sm font-semibold text-ink"
          >
            <OctagonPause className="size-4" />
            Collision hold · {pairLabel(hold)} · {gapLabel(hold.distance_m)}
          </div>
        )}
      </div>
    </div>
  )
}

function StageButton({
  label,
  pressed,
  onClick,
  children,
}: {
  label: string
  pressed?: boolean
  onClick: () => void
  children: ReactNode
}) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      aria-pressed={pressed}
      onClick={onClick}
      className={cn(
        'flex size-10 cursor-pointer items-center justify-center rounded-sm',
        pressed ? 'bg-white/20 text-white' : 'text-white/70 hover:bg-white/10 hover:text-white'
      )}
    >
      {children}
    </button>
  )
}

/**
 * Every camera the workcell states, as it streams now or, closed while nothing watched it, as it will open: the stage
 * shows each, and showing one is what opens it.
 */
function staged(saved: WorkcellWire | null | undefined, open: CameraStatus[]): CameraStatus[] {
  return ((saved?.cameras ?? []) as CameraConfig[]).map(
    (camera) =>
      open.find((status) => status.name === camera.name) ?? {
        name: camera.name,
        role: camera.role,
        link: camera.link,
        device: camera.device,
        serial: null,
        width_px: camera.mode.width_px,
        height_px: camera.mode.height_px,
        fps: camera.mode.fps,
        lens: camera.lens,
        achieved_fps: null,
        frames: 0,
        frames_dropped: 0,
        opening: false,
        error: null,
        usb_link: 'unknown',
        dead_usb_controller: null,
      }
  )
}

/**
 * An amber outline around the stage's edge while a collision rule acts: thick, flashing as the stop takes hold and
 * staying while it holds; thin and faint for a warning. `inside` the recording outline when that is drawn too, so both
 * show at once.
 */
function HoldRing({ ring, fullscreen, inside }: { ring: Ring; fullscreen: boolean; inside: boolean }) {
  if (ring === null) return null
  return (
    <span
      aria-hidden
      data-testid="collision-ring"
      className={cn(
        'pointer-events-none absolute z-20 ring-inset',
        inside ? 'inset-[5px]' : 'inset-0',
        !fullscreen && (inside ? 'rounded-[15px]' : 'rounded-lg'),
        ring === 'holding' ? 'animate-hold-flash ring-5 ring-hold' : 'ring-2 ring-hold/60'
      )}
    />
  )
}

/** One camera big, the rest as thumbnails over its corner, one tapped swapping in; each in `short` outlined, the big
 * one along the stage's `edge`. */
function Focus({
  cameras,
  short,
  focus,
  onFocus,
  edge,
}: {
  cameras: CameraStatus[]
  short: string[]
  focus: string | null
  onFocus: (name: string) => void
  edge: string
}) {
  const big =
    cameras.find((camera) => camera.name === focus) ?? cameras.find((camera) => camera.role === 'scene') ?? cameras[0]!
  const small = cameras.filter((camera) => camera !== big)
  return (
    <>
      <CameraView key={big.name} camera={big.name} rate={Math.min(big.fps, BIG_RATE_HZ)} className="size-full" />
      {short.includes(big.name) && <span aria-hidden data-testid="camera-short" className={cn(SHORT_RING, edge)} />}
      {small.length > 0 && (
        <div className="absolute right-3 bottom-3 flex gap-2.5">
          {small.map((camera) => (
            <button
              key={camera.name}
              type="button"
              title={`Show ${camera.name} big`}
              className="relative h-24 w-36 cursor-pointer overflow-hidden rounded-md border border-ink-2"
              onClick={() => onFocus(camera.name)}
            >
              <CameraView camera={camera.name} rate={TINY_RATE_HZ} className="size-full rounded-none" />
              {short.includes(camera.name) && (
                <span aria-hidden data-testid="camera-short" className={cn(SHORT_RING, 'inset-0 rounded-md')} />
              )}
            </button>
          ))}
        </div>
      )}
    </>
  )
}

/** Every camera the same size: two side by side, up to four two by two, more in as square a grid as fits them. */
function Grid({ cameras, short }: { cameras: CameraStatus[]; short: string[] }) {
  const cols = cameras.length <= 4 ? 2 : Math.ceil(Math.sqrt(cameras.length))
  return (
    <div
      className="grid size-full auto-rows-fr gap-1"
      style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
    >
      {cameras.map((camera) => (
        <div key={camera.name} className="relative min-h-0">
          <CameraView
            camera={camera.name}
            rate={Math.min(camera.fps, GRID_RATE_HZ)}
            className="size-full min-h-0 rounded-none"
          />
          {short.includes(camera.name) && (
            <span aria-hidden data-testid="camera-short" className={cn(SHORT_RING, 'inset-0')} />
          )}
        </div>
      ))}
    </div>
  )
}
