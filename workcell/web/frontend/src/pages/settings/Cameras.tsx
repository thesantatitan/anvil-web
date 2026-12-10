import {
  CameraOff,
  Check,
  ChevronDown,
  Maximize2,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  TriangleAlert,
  Undo2,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'

import { call, client, type Schemas } from '@/api/client'
import { useHostLimits } from '@/api/robot'
import { defaultMode, lensLabel, type CameraConfig, type WorkcellWire } from '@/api/workcell'
import { CameraView } from '@/components/CameraView'
import { ErrorNote } from '@/components/ErrorNote'
import { Serial } from '@/components/Serial'
import { Button } from '@/components/ui/Button'
import { Dialog, DialogContent, DialogTrigger } from '@/components/ui/Dialog'
import { Spinner } from '@/components/ui/Spinner'
import { useHealth } from '@/health/context'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'

import { CameraFocus } from '../setup/CameraFocus'
import { CameraControls } from './CameraControls'
import { CameraPrivacy } from './CameraPrivacy'
import { CameraRestart, UsbControllerRecovery } from './CameraRestart'
import {
  cameraLocations,
  initialPicks,
  locationKeyOf,
  namesProblem,
  saveCameras,
  streamOf,
  type CameraLocation,
  type CameraPick,
} from './cameraPicks'
import { NoWorkcell } from './NoWorkcell'

type Mode = Schemas['Mode']

const modeKey = (mode: Mode) => `${mode.width_px}x${mode.height_px}@${mode.fps}`
const modeLabel = (mode: Mode) => `${mode.width_px} × ${mode.height_px} · ${mode.fps} fps`
// Frames a second each row's feed is shown at: enough to see a hand move, light on a box with several cameras.
const ROW_RATE_HZ = 10
// Frames a second the feed is shown at opened big.
const BIG_RATE_HZ = 15

/** Settings › Cameras: which cameras and their focus, once a workcell is saved. */
export function Cameras({ saved, onSaved }: { saved: WorkcellWire | null | undefined; onSaved: () => unknown }) {
  if (saved === null) {
    return <NoWorkcell />
  }
  if (saved === undefined) return <p className="px-1 text-muted">Reading the saved workcell…</p>
  return (
    <div className="flex flex-col gap-6">
      <CameraSetup saved={saved} onSaved={onSaved} />
      <CameraRestart />
      <UsbControllerRecovery />
      <CameraPrivacy />
    </div>
  )
}

/**
 * Every part of the workcell's cameras in one place: which of the box's they are, then each one's lens focused. Focus
 * starts again whenever the saved cameras change, so it shows what was just saved.
 */
export function CameraSetup({ saved, onSaved }: { saved: WorkcellWire; onSaved: () => unknown }) {
  return (
    <div className="flex flex-col gap-6">
      <section className="flex flex-col gap-2">
        <h3 className="text-sm font-semibold text-muted">Cameras in the workcell</h3>
        <CameraEditor saved={saved} onSaved={onSaved} />
      </section>
      <section className="flex flex-col gap-2">
        <h3 className="text-sm font-semibold text-muted">Focus</h3>
        <CameraFocus key={JSON.stringify(saved.cameras)} />
      </section>
    </div>
  )
}

/**
 * Which of this box's cameras are the workcell's and how each is set up: the workcell's first, each with a frame of
 * what it sees, its name and where it is, its mode and own settings under More, and its X; below them every other camera on
 * the box, with Add bringing one up. Saved into the workcell together, which the cameras open follow at once.
 */
export function CameraEditor({ saved, onSaved }: { saved: WorkcellWire; onSaved: () => unknown }) {
  const savedCameras = useMemo(() => saved.cameras as CameraConfig[], [saved])
  const [devices, setDevices] = useState<Schemas['VideoDevice'][] | null>(null)
  // The robot's camera links, which a camera rides on; in the sim each is a camera on its own, on no device.
  const [links, setLinks] = useState<string[]>([])
  const [lenses, setLenses] = useState<Schemas['LensFov'][]>([])
  const inSim = useHealth().glance.sim === true
  const noCameras = useHostLimits().cameras
  // Someone's changes to each device, over the workcell's cameras they were made over: saving it, they give way once it
  // is read back. Kept by device, so looking again shows a camera plugged in since on top of them.
  const [edits, setEdits] = useState<{ over: CameraConfig[]; changes: Record<string, Partial<CameraPick>> } | null>(
    null
  )
  const [savedNote, setSavedNote] = useState(false)
  const action = useAction()

  const readDevices = useCallback(() => {
    call(client.GET('/api/v1/cameras/devices')).then(setDevices, () => setDevices([]))
    call(client.GET('/api/v1/workcell/camera-links')).then(setLinks, () => setLinks([]))
    call(client.GET('/api/v1/workcell/lenses')).then(setLenses, () => setLenses([]))
  }, [])
  const lookForDevices = () => {
    setDevices(null)
    readDevices()
  }
  useEffect(readDevices, [readDevices])

  const initial = useMemo(
    () => (devices === null ? [] : initialPicks(devices, savedCameras, inSim ? links : [])),
    [devices, savedCameras, inSim, links]
  )
  const changes = edits?.over === savedCameras ? edits.changes : {}
  const picks = initial.map((pick) => ({ ...pick, ...changes[pick.key] }))
  const dirty = JSON.stringify(picks) !== JSON.stringify(initial)
  const inWorkcell = picks.filter((pick) => pick.included)
  const detected = picks.filter((pick) => !pick.included)
  const problem = namesProblem(picks)
  const change = (key: string, pick: Partial<CameraPick>) => {
    setSavedNote(false)
    setEdits({ over: savedCameras, changes: { ...changes, [key]: { ...changes[key], ...pick } } })
  }

  const save = () =>
    action.run('save', async () => {
      await saveCameras(picks)
      setEdits(null)
      await onSaved()
      setSavedNote(true)
    })

  return (
    <section className="flex flex-col gap-3" data-testid="camera-editor">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-160 text-[13px] leading-[18px] text-muted">
          Your workcell&apos;s cameras, then the others on the robot&apos;s computer. Add or remove them, and Save to
          apply.
        </p>
        <Button variant="ghost" size="sm" onClick={lookForDevices} disabled={devices === null || noCameras !== null}>
          <RefreshCw className="size-4" />
          Look again
        </Button>
      </div>
      {devices === null ? (
        <p className="flex items-center gap-2 text-sm text-muted">
          <Spinner className="size-4" />
          Looking for cameras…
        </p>
      ) : (
        <>
          <h4 className="text-[13px] font-semibold text-muted">In the workcell</h4>
          {inWorkcell.length === 0 ? (
            <p className="text-sm text-muted">No camera in the workcell yet: add one from those below.</p>
          ) : (
            <div className="flex flex-col divide-y divide-line rounded-md border border-line bg-card">
              {inWorkcell.map((pick) => (
                <PickRow
                  key={pick.key}
                  pick={pick}
                  streamed={streamOf(pick, initial)}
                  links={links}
                  lenses={lenses}
                  onChange={(next) => change(pick.key, next)}
                  onRestarted={readDevices}
                />
              ))}
            </div>
          )}
          <h4 className="mt-2 text-[13px] font-semibold text-muted">Other cameras on the robot&apos;s computer</h4>
          {noCameras !== null && <p className="text-sm text-warn">{noCameras}</p>}
          {detected.length === 0 ? (
            noCameras === null && (
              <p className="text-sm text-muted">
                {picks.length === 0
                  ? 'No camera on the robot’s computer: plug one in and look again.'
                  : 'None: every camera is in.'}
              </p>
            )
          ) : (
            <div className="flex flex-col divide-y divide-line rounded-md border border-line bg-card">
              {detected.map((pick) => (
                <DetectedRow
                  key={pick.key}
                  pick={pick}
                  streamed={streamOf(pick, initial)}
                  onAdd={() => change(pick.key, { included: true })}
                  onRestarted={readDevices}
                />
              ))}
            </div>
          )}
        </>
      )}
      <div className="flex flex-wrap items-center justify-end gap-3">
        {problem && dirty && <span className="mr-auto text-sm text-bad-ink">{problem}</span>}
        {!problem && dirty && (
          <span className="mr-auto text-sm text-warn">Not applied yet: saving restarts the feeds it changes.</span>
        )}
        {savedNote && !dirty && (
          <span className="mr-auto flex items-center gap-1.5 text-sm font-medium text-ok-ink">
            <Check className="size-4" />
            Saved to the workcell.
          </span>
        )}
        <Button variant="quiet" size="sm" disabled={!dirty || action.pending !== null} onClick={() => setEdits(null)}>
          <Undo2 className="size-4" />
          Discard
        </Button>
        <Button
          variant="dark"
          size="sm"
          disabled={!dirty || problem !== null || action.pending !== null}
          onClick={save}
        >
          {action.pending === 'save' ? <Spinner className="size-4" /> : <Save className="size-4" />}
          Save cameras to the workcell
        </Button>
      </div>
      <ErrorNote error={action.error} />
    </section>
  )
}

/**
 * Why a camera that links at USB 3 offers only its slower modes, while it is at USB 2, and Restart it, which most often
 * brings it back at USB 3 and then looks again; nothing otherwise.
 */
function Usb2Note({ pick, onRestarted }: { pick: CameraPick; onRestarted: () => void }) {
  const action = useAction()
  // How many times the last restart tried, when the camera came back at USB 2 each time.
  const [stayed, setStayed] = useState<number | null>(null)
  if (pick.usbLink !== 'usb2_fallback') return null
  const restart = () =>
    action.run('restart', async () => {
      const relinked = await call(client.POST('/api/v1/cameras/devices/relink', { body: { device: pick.device } }))
      setStayed(relinked.usb_link === 'usb3' ? null : relinked.restarts)
      onRestarted()
    })
  const text =
    stayed === null
      ? 'Came up at USB 2, not USB 3, so it offers only its slower modes. Restart it, and it most often comes back at USB 3.'
      : `Restarted ${stayed === 1 ? 'once' : `${stayed} times`}, it came back at USB 2 each time: unplug it and plug it ` +
        'back in, firmly, or try another cable or port. Then look again.'
  return (
    <div className="flex w-full flex-col gap-1">
      <div className="flex w-full items-center gap-2 rounded-sm bg-warn-bg px-2.5 py-1 text-[13px] text-warn">
        <TriangleAlert className="size-3.5 shrink-0" />
        <span className="min-w-0 flex-1 break-words">{text}</span>
        <Button variant="quiet" size="sm" disabled={action.pending !== null} onClick={restart}>
          {action.pending === 'restart' ? <Spinner className="size-4" /> : <RotateCcw className="size-4" />}
          Restart it
        </Button>
      </div>
      <ErrorNote error={action.error} />
    </div>
  )
}

/** A camera on the box that is not the workcell's: what it sees, what it is, and Add. */
function DetectedRow({
  pick,
  streamed,
  onAdd,
  onRestarted,
}: {
  pick: CameraPick
  streamed: string | null
  onAdd: () => void
  onRestarted: () => void
}) {
  const label =
    pick.device === '' ? `${pick.link}, rendered by the sim` : (pick.deviceName?.replace(/:$/, '') ?? pick.device)
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
      <Preview streamed={streamed} name={label} />
      <span className="min-w-0 flex-1 truncate text-sm" title={pick.device}>
        {label}
      </span>
      <Serial serial={pick.serial} />
      <Button variant="quiet" size="sm" aria-label={`Add ${label}`} onClick={onAdd}>
        <Plus className="size-4" />
        Add
      </Button>
      <Usb2Note pick={pick} onRestarted={onRestarted} />
    </div>
  )
}

/**
 * One of the workcell's cameras: what it sees, its name, where it is on the robot and its lens, its mode and settings
 * under More, and its X.
 */
function PickRow({
  pick,
  streamed,
  links,
  lenses,
  onChange,
  onRestarted,
}: {
  pick: CameraPick
  streamed: string | null
  links: string[]
  lenses: Schemas['LensFov'][]
  onChange: (pick: Partial<CameraPick>) => void
  onRestarted: () => void
}) {
  const [more, setMore] = useState(false)
  return (
    <div className="flex flex-col gap-2 px-3 py-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Preview streamed={streamed} name={pick.name} />
        <input
          aria-label={`Name of the camera on ${pick.device !== '' ? pick.device : `${pick.link ?? 'no link'} in the sim`}`}
          className="h-9 w-44 rounded-sm border border-line-strong bg-card px-2 font-mono text-sm"
          value={pick.name}
          onChange={(event) => onChange({ name: event.target.value })}
        />
        <LocationPicker
          label={`Where ${pick.name} is`}
          // A sim camera is rendered from its link, so it stays there, as in the setup guide.
          locations={
            pick.device === ''
              ? cameraLocations(links).filter((location) => location.link === pick.link)
              : cameraLocations(links)
          }
          value={locationKeyOf(pick)}
          onChange={onChange}
        />
        <select
          aria-label={`Lens of ${pick.name}`}
          className="h-9 rounded-sm border border-line-strong bg-card px-2 text-sm"
          value={pick.lens}
          onChange={(event) => onChange({ lens: event.target.value as CameraPick['lens'] })}
        >
          {lenses.map(({ lens, fov_h_deg, fov_v_deg }) => (
            <option key={lens} value={lens}>
              {lensLabel(lens)} lens · {fov_h_deg}° × {fov_v_deg}°
            </option>
          ))}
        </select>
        <span className="min-w-0 flex-1 truncate text-[13px] text-muted" title={pick.device}>
          {pick.device === '' ? 'Rendered by the sim' : (pick.deviceName?.replace(/:$/, '') ?? 'Not plugged in')}
        </span>
        <Serial serial={pick.serial} />
        {pick.plugged && (
          <Button variant="ghost" size="sm" aria-expanded={more} onClick={() => setMore(!more)}>
            <ChevronDown className={cn('size-4 transition-transform', !more && '-rotate-90')} />
            More
          </Button>
        )}
        <Button
          variant="ghost"
          size="sm"
          aria-label={`Take ${pick.name} out of the workcell`}
          title={`Take ${pick.name} out of the workcell`}
          onClick={() => onChange({ included: false })}
        >
          <X className="size-4" />
        </Button>
      </div>
      <Usb2Note pick={pick} onRestarted={onRestarted} />
      {more && (
        <div className="flex flex-col gap-2 pl-51">
          <ModePicker device={pick.device} mode={pick.mode} onChange={(mode) => onChange({ mode })} />
          <CameraControls
            device={pick.device}
            saved={pick.controls ?? {}}
            onSaved={(controls) => onChange({ controls })}
          />
        </div>
      )}
    </div>
  )
}

/**
 * Where a camera is on the robot, from the places it can carry one, `null` for one not placed yet. A location saved
 * before that the robot no longer offers stays listed, so it shows as it is.
 */
export function LocationPicker({
  label,
  locations,
  value,
  onChange,
}: {
  label: string
  locations: CameraLocation[]
  value: string | null
  onChange: (location: Pick<CameraLocation, 'link' | 'role'>) => void
}) {
  const listed = value === null || locations.some((location) => location.key === value)
  return (
    <select
      aria-label={label}
      className="h-9 cursor-pointer rounded-sm border border-line-strong bg-card px-2 text-sm"
      value={value ?? ''}
      onChange={(event) => {
        const picked = locations.find((location) => location.key === event.target.value)
        if (picked !== undefined) onChange({ link: picked.link, role: picked.role })
      }}
    >
      {value === null && (
        <option value="" disabled>
          Select location
        </option>
      )}
      {!listed && <option value={value}>{value}</option>}
      {locations.map((location) => (
        <option key={location.key} value={location.key}>
          {location.label}
        </option>
      ))}
    </select>
  )
}

/** The modes `device` offers, asked when shown; a camera nobody picked a mode for streams its default. */
export function ModePicker({
  device,
  mode,
  onChange,
}: {
  device: string
  mode: Mode | null
  onChange: (mode: Mode) => void
}) {
  const [offered, setOffered] = useState<Mode[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  useEffect(() => {
    call(client.GET('/api/v1/cameras/devices/modes', { params: { query: { device } } })).then(setOffered, setError)
  }, [device])
  const shown = mode ?? (offered === null ? null : defaultMode(offered))
  const current = shown === null ? '' : modeKey(shown)
  const listed = offered?.some((candidate) => modeKey(candidate) === current) ?? false
  return (
    <label className="flex flex-wrap items-center gap-2 text-sm">
      <span className="font-semibold text-muted">Mode</span>
      <select
        className="h-9 cursor-pointer rounded-sm border border-line-strong bg-card px-2 text-sm"
        value={current}
        disabled={offered === null}
        onChange={(event) => {
          const picked = offered?.find((candidate) => modeKey(candidate) === event.target.value)
          if (picked) onChange(picked)
        }}
      >
        {shown !== null && !listed && <option value={current}>{modeLabel(shown)}</option>}
        {offered?.map((candidate) => (
          <option key={modeKey(candidate)} value={modeKey(candidate)}>
            {modeLabel(candidate)}
          </option>
        ))}
      </select>
      <span className="text-[13px] text-subtle">
        {error !== null
          ? 'The device did not answer, so its modes are unknown'
          : offered === null
            ? 'Asking the device…'
            : shown !== null && !listed
              ? 'The saved mode is not one the device offers'
              : 'Modes the device offers'}
      </span>
    </label>
  )
}

/**
 * What a camera sees, live, how one camera is told from another before naming it and its settings judged as they
 * change; tapped, shown big. Blank for one with nothing to stream yet.
 */
function Preview({ streamed, name }: { streamed: string | null; name: string }) {
  const box = 'relative flex h-36 w-48 shrink-0 items-center justify-center overflow-hidden rounded-sm bg-ink'
  if (streamed === null) {
    return (
      <span className={cn(box, 'text-faint')} title="Nothing to show until it is plugged in, or saved in the sim">
        <CameraOff className="size-5" />
      </span>
    )
  }
  return (
    <Dialog>
      <DialogTrigger asChild>
        <button type="button" aria-label={`Show ${name} bigger`} className={cn(box, 'group cursor-zoom-in')}>
          <CameraView camera={streamed} label={name} rate={ROW_RATE_HZ} className="size-full rounded-sm" />
          <span className="absolute right-1 bottom-1 rounded-[6px] bg-ink/60 p-1 text-white opacity-0 group-hover:opacity-100">
            <Maximize2 className="size-3.5" />
          </span>
        </button>
      </DialogTrigger>
      <DialogContent title={name} description={streamed !== name ? streamed : undefined} className="max-w-5xl">
        <CameraView camera={streamed} label={name} rate={BIG_RATE_HZ} className="aspect-video max-h-[70dvh] w-full" />
      </DialogContent>
    </Dialog>
  )
}
