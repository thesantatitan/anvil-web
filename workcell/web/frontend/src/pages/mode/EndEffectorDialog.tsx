import { ArrowRight, Check, ChevronDown, FolderUp, TriangleAlert } from 'lucide-react'
import { lazy, Suspense, useEffect, useRef, useState, type DragEvent, type ReactNode } from 'react'

import {
  armCarrying,
  configureEndEffector,
  TEMPLATE_URL,
  uploadEndEffector,
  weightEstimated,
  type EndEffectorSettings,
  type Imported,
  type UploadedEndEffector,
  type UploadFile,
} from '@/api/endEffectors'
import type { ArmWire, WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { DialogContent } from '@/components/ui/Dialog'
import { InfoTip } from '@/components/ui/InfoTip'
import { Select } from '@/components/ui/Select'
import { Spinner } from '@/components/ui/Spinner'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'

import { NumberField as ExactField } from '@/pages/settings/NumberField'

import { filesDropped, filesPicked } from './uploadFiles'

const EndEffectorPreview = lazy(() => import('./EndEffectorPreview'))

// How long after the last change it is saved.
const SETTLE_MS = 400
// More joints moving on their own than a two-finger gripper has jaws: a hand, which our one motor cannot move.
const MOST_JAWS = 2

/** What is being set up: a new upload of `onOurMotor`'s kind, or one uploaded before, to change. */
export type Editing = { onOurMotor: boolean; uploaded: UploadedEndEffector | null }

/**
 * An end effector of the customer's own, from their URDF to on the arm, in one dialog. First the upload, a folder or a
 * zip of it, dropped or picked: the URDF is taken as it is. Then it is placed on the wrist in a 3D view, and the little
 * a URDF cannot say is asked, each field with what we assumed in its place.
 */
export function EndEffectorDialog({
  editing,
  robot,
  arm,
  onUploaded,
  onDone,
  onClose,
}: {
  editing: Editing
  /** The robot being chosen, on whose arm `arm` it is drawn. */
  robot: WorkcellWire['robot'] | null
  arm: ArmWire | null
  /** Told the name a new upload was kept under, which whoever closes the dialog without using it removes again. */
  onUploaded: (name: string) => void
  /** Told the end effector to use. */
  onDone: (uploaded: UploadedEndEffector) => void
  onClose: () => void
}) {
  const [uploaded, setUploaded] = useState(editing.uploaded)
  const fresh = editing.uploaded === null
  const upload = useAction()

  function send(files: UploadFile[]) {
    if (files.length === 0) return
    void upload.run('upload', async () => {
      const kept = await uploadEndEffector(files, editing.onOurMotor)
      onUploaded(kept.name)
      setUploaded(kept)
    })
  }

  return (
    <DialogContent
      title={uploaded === null ? 'Upload your end effector' : uploaded.name}
      className="max-w-[1120px]"
      onInteractOutside={(event) => event.preventDefault()}
    >
      {uploaded === null ? (
        <>
          <DropZone pending={upload.pending !== null} onFiles={send} />
          <ErrorNote error={upload.error} />
          <div className="flex items-center justify-between gap-3">
            <span className="flex flex-wrap items-center gap-x-5 gap-y-1">
              <HowItWorks />
              {editing.onOurMotor && (
                <a href={TEMPLATE_URL} download className="text-sm font-medium text-ink underline">
                  Start from the Anvil Gripper&apos;s URDF
                </a>
              )}
            </span>
            <Button variant="quiet" onClick={onClose}>
              Cancel
            </Button>
          </div>
        </>
      ) : (
        <Settle
          key={uploaded.name}
          uploaded={uploaded}
          onOurMotor={editing.onOurMotor}
          robot={robot}
          arm={arm}
          fresh={fresh}
          onCancel={onClose}
          onDone={onDone}
        />
      )}
    </DialogContent>
  )
}

/** What happens to a URDF once it is uploaded, for whoever asks before uploading one. */
function HowItWorks() {
  return (
    <InfoTip label="How it works" className="text-ink">
      <ul className="flex list-disc flex-col gap-1.5 pl-4">
        <li>Upload your URDF as it is. Its first link, whatever it is called, is what bolts to the arm.</li>
        <li>
          Meshes are found by file name, so <code>package://</code> paths work. They must be STL or OBJ, in meters; a
          part drawn by another kind, a DAE say, is drawn by its collision mesh.
        </li>
        <li>Parts with no mass are weighed from their meshes, and a tool point is placed for you.</li>
        <li>Next you drag it into place on the wrist and answer what the URDF could not.</li>
      </ul>
    </InfoTip>
  )
}

/** Where the folder or the zip goes: dropped anywhere on it, or picked from one of its two links. */
function DropZone({ pending, onFiles }: { pending: boolean; onFiles: (files: UploadFile[]) => void }) {
  const [over, setOver] = useState(false)
  const folderInput = useRef<HTMLInputElement>(null)
  const zipInput = useRef<HTMLInputElement>(null)

  function dropped(event: DragEvent) {
    event.preventDefault()
    setOver(false)
    void filesDropped(event.dataTransfer).then(onFiles)
  }

  function picked(input: HTMLInputElement) {
    const files = filesPicked(input.files)
    // Cleared, so picking the same folder again after fixing it uploads it again.
    input.value = ''
    onFiles(files)
  }

  return (
    <div
      onDragOver={(event) => {
        event.preventDefault()
        setOver(true)
      }}
      onDragLeave={() => setOver(false)}
      onDrop={dropped}
      className={cn(
        'flex min-h-64 flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-6 py-8 text-center',
        over ? 'border-ink bg-surface' : 'border-line-strong bg-surface/40'
      )}
    >
      {pending ? (
        <>
          <Spinner className="size-7" />
          <p className="text-[15px] font-semibold">Reading your URDF…</p>
        </>
      ) : (
        <>
          <FolderUp className="size-8 text-muted" />
          <p className="text-lg font-semibold">Drop the URDF&apos;s folder or a .zip here</p>
          <p className="text-sm text-muted">
            or pick{' '}
            <button
              type="button"
              className="cursor-pointer font-semibold text-ink underline"
              onClick={() => folderInput.current?.click()}
            >
              a folder
            </button>{' '}
            or{' '}
            <button
              type="button"
              className="cursor-pointer font-semibold text-ink underline"
              onClick={() => zipInput.current?.click()}
            >
              a .zip
            </button>
          </p>
        </>
      )}
      <input
        ref={folderInput}
        type="file"
        aria-label="A folder holding the URDF and its meshes"
        className="hidden"
        {...{ webkitdirectory: '' }}
        onChange={(event) => picked(event.currentTarget)}
      />
      <input
        ref={zipInput}
        type="file"
        aria-label="A zip of the folder holding the URDF and its meshes"
        accept=".zip,application/zip"
        className="hidden"
        onChange={(event) => picked(event.currentTarget)}
      />
    </div>
  )
}

/** A number as a field holds it while it is typed: text, so `-`, `0.` and nothing at all can be on the way to one. */
function typed(value: number | null | undefined, scale: number): string {
  if (value === null || value === undefined) return ''
  return String(Number((value * scale).toPrecision(6)))
}

/** What a field's text means: a number in the unit it is shown in, or nothing typed, which leaves it to us. */
function parsed(text: string, scale: number): number | null | undefined {
  if (text.trim() === '') return null
  const value = Number(text)
  return Number.isFinite(value) ? value / scale : undefined
}

/** How a field is drawn: one left to us greyed with no edge, holding what we came to, so it reads as answered. */
function fieldLook(state: 'bad' | 'needed' | 'ours' | 'stated'): string {
  if (state === 'bad') return 'border-bad bg-card'
  if (state === 'needed') return 'border-warn bg-card'
  return state === 'ours' ? 'border-transparent bg-surface' : 'border-line-strong bg-card'
}

const FIELD =
  'flex h-10 w-36 shrink-0 items-center rounded-sm border pr-2.5 focus-within:border-ink focus-within:bg-card [&>input]:h-full [&>input]:min-w-0 [&>input]:flex-1 [&>input]:bg-transparent [&>input]:pl-2.5 [&>input]:font-mono [&>input]:text-sm [&>input]:outline-none [&>input]:placeholder:text-muted/70'

/**
 * One number of the settings, shown in `unit`, `scale` of them to the unit it is saved in. Left empty it is ours to
 * work out, and shows what we came to; `needed` when the URDF could not tell us.
 */
function NumberInput({
  label,
  unit,
  scale = 1,
  value,
  assumed,
  needed = false,
  className,
  onChange,
}: {
  label: string
  unit: string
  scale?: number
  value: number | null | undefined
  /** What it comes to while left empty. */
  assumed: number | null | undefined
  needed?: boolean
  className?: string
  onChange: (value: number | null) => void
}) {
  const [text, setText] = useState(() => typed(value, scale))
  const bad = parsed(text, scale) === undefined
  return (
    <span
      className={cn(FIELD, className, fieldLook(bad ? 'bad' : text !== '' ? 'stated' : needed ? 'needed' : 'ours'))}
    >
      <input
        inputMode="decimal"
        aria-label={label}
        aria-invalid={bad}
        value={text}
        placeholder={typed(assumed, scale)}
        onChange={(event) => {
          setText(event.currentTarget.value)
          const next = parsed(event.currentTarget.value, scale)
          if (next !== undefined) onChange(next)
        }}
      />
      {unit && <span className="shrink-0 text-[13px] text-muted">{unit}</span>}
    </span>
  )
}

/**
 * One thing the form asks, on one line: what it is and a few words on it, the rest behind an info dot, and its control
 * at the right. Marked where it has to be answered; anything under it is what answering it opens up.
 */
function Row({
  title,
  hint,
  tip,
  needed = false,
  warn = false,
  control,
  children,
}: {
  title: string
  hint: ReactNode
  tip?: ReactNode
  needed?: boolean
  /** Whether the hint is a caution rather than a description. */
  warn?: boolean
  control: ReactNode
  children?: ReactNode
}) {
  return (
    <div className={cn('flex flex-col gap-2.5 px-3.5 py-2.5', needed && 'bg-warn-bg/60')}>
      <div className="flex items-center gap-3">
        <div className="flex min-w-0 flex-1 flex-col">
          <span className="flex items-center gap-1.5 text-sm font-semibold">
            {title}
            {needed && (
              <span className="rounded-full bg-warn-bg px-2 text-[11px] leading-[18px] font-semibold tracking-wide text-warn uppercase">
                Needed
              </span>
            )}
            {tip && <InfoTip label="">{tip}</InfoTip>}
          </span>
          <span className={cn('text-[13px] leading-[18px]', warn ? 'text-warn' : 'text-muted')}>{hint}</span>
        </div>
        {control}
      </div>
      {children}
    </div>
  )
}

/** A group of rows under one small heading, each row parted from the next by a line. */
function Rows({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-1.5">
      <h4 className="text-[12px] font-semibold tracking-[0.06em] text-muted uppercase">{title}</h4>
      <div className="flex flex-col divide-y divide-line overflow-hidden rounded-md border border-line">{children}</div>
    </section>
  )
}

/** The joints of what was read that move on their own, rather than following another. */
function ownJoints(imported: Imported) {
  return imported.joints.filter((joint) => joint.mimics === null || joint.mimics === undefined)
}

/**
 * What one for our motor still needs said, while its URDF does not say enough: which joint the motor turns, where
 * several move on their own, and how wide it opens, where its jaw turns rather than slides.
 */
function stillNeeded(imported: Imported, draft: EndEffectorSettings, wants: boolean) {
  const own = ownJoints(imported)
  const jawName = draft.urdf_joint ?? imported.resolved.urdf_joint ?? own[0]?.name
  const jaw = imported.joints.find((joint) => joint.name === jawName)
  return {
    jawName,
    joint: wants && own.length > 1 && draft.urdf_joint == null,
    opening: wants && jaw !== undefined && !jaw.prismatic && draft.opening_m == null,
  }
}

/** The settings as a form sends them: only what was stated, never a `null` standing for it. */
function stripped(settings: Partial<EndEffectorSettings>): EndEffectorSettings {
  const stated = Object.entries(settings).filter(([, value]) => value !== null && value !== undefined)
  return { external: false, ...Object.fromEntries(stated) } as EndEffectorSettings
}

/** What of the settings holds for an end effector whoever sends it commands: where it sits and what it weighs. */
function placedOnly(settings: EndEffectorSettings): EndEffectorSettings {
  const { mount, tcp_xyz_m, mass_kg } = settings
  return stripped({ external: true, mount, tcp_xyz_m, mass_kg })
}

/**
 * The end effector on the arm, dragged into place, beside the little its URDF could not say, each thing one line. What
 * has to be answered is marked and comes first; the rest is greyed, holding what we assumed. A change is saved a moment
 * after it is made; one for our motor that its URDF does not yet say enough for keeps everything else it says, so the
 * view never waits on an unanswered question. What the settings were is put back on cancel.
 */
function Settle({
  uploaded: first,
  onOurMotor: firstOnOurMotor,
  robot,
  arm,
  fresh,
  onCancel,
  onDone,
}: {
  uploaded: UploadedEndEffector
  onOurMotor: boolean
  robot: WorkcellWire['robot'] | null
  arm: ArmWire | null
  /** Whether it was uploaded just now, so not using it removes it, rather than uploaded before and set up again. */
  fresh: boolean
  onCancel: () => void
  onDone: (uploaded: UploadedEndEffector) => void
}) {
  const [uploaded, setUploaded] = useState(first)
  // An upload that says for itself who sends it commands is that, whichever kind it was uploaded under; one meant for
  // our motor that its URDF does not say enough for yet is still meant for it.
  const saysOurMotor =
    first.wants != null || (first.imported ? !('external' in first.imported.gripper) : firstOnOurMotor)
  const [onOurMotor, setOnOurMotor] = useState(saysOurMotor)
  const [draft, setDraft] = useState<EndEffectorSettings>(() =>
    stripped({ ...first.imported?.stated, external: !saysOurMotor })
  )
  // Why it does not read on our motor yet, while it is kept as the customer's code would send it commands.
  const [wants, setWants] = useState<string | null>(first.wants ?? null)
  const [refused, setRefused] = useState<unknown>(null)
  const [saving, setSaving] = useState(false)
  const before = useRef(first.imported?.stated ?? null)
  // What the robot's computer holds: the draft, until the form changes it.
  const [sent, setSent] = useState(() => JSON.stringify(draft))
  const imported = uploaded.imported

  useEffect(() => {
    const stated = JSON.stringify(draft)
    if (stated === sent) return
    const timer = setTimeout(() => {
      setSent(stated)
      setSaving(true)
      configureEndEffector(uploaded.name, draft)
        .then(
          (next) => {
            setUploaded(next)
            setWants(null)
            setRefused(null)
          },
          async (error: unknown) => {
            if (draft.external) throw error
            // Where it sits and what it weighs are saved all the same, so the view keeps up while a question is open.
            setUploaded(await configureEndEffector(uploaded.name, placedOnly(draft)))
            setWants(error instanceof Error ? error.message : String(error))
            setRefused(null)
          }
        )
        .catch((error: unknown) => setRefused(error))
        .finally(() => setSaving(false))
    }, SETTLE_MS)
    return () => clearTimeout(timer)
  }, [draft, sent, uploaded.name])

  const change = (patch: Partial<EndEffectorSettings>) => setDraft((now) => stripped({ ...now, ...patch }))

  /** Hands it to the customer's code instead: what a hand uploaded as a gripper on our motor wanted all along. */
  function sendFromTheirCode() {
    setOnOurMotor(false)
    setDraft((now) => placedOnly(now))
  }

  async function cancel() {
    // What a cancelled change did to an end effector uploaded before is undone; a new upload is removed whole.
    if (!fresh && before.current !== null && JSON.stringify(stripped(before.current)) !== sent) {
      await configureEndEffector(uploaded.name, stripped(before.current)).catch(() => undefined)
    }
    onCancel()
  }

  if (imported === null || imported === undefined) {
    return (
      <>
        <ErrorNote error={new Error(uploaded.error ?? 'This end effector no longer reads.')} />
        <div className="flex justify-end">
          <Button variant="quiet" onClick={onCancel}>
            Close
          </Button>
        </div>
      </>
    )
  }

  const resolved = imported.resolved
  const own = ownJoints(imported)
  const hand = onOurMotor && own.length > MOST_JAWS
  const needed = stillNeeded(imported, draft, wants !== null)
  const settled = wants === null && refused === null && !saving && JSON.stringify(draft) === sent
  const at = robot && arm ? robot.arms.findIndex((one) => one.name === arm.name) : -1
  const seat = {
    xyz_m: draft.mount?.xyz_m ?? resolved.mount?.xyz_m ?? [0, 0, 0],
    rpy_deg: draft.mount?.rpy_deg ?? resolved.mount?.rpy_deg ?? [0, 0, 0],
  }
  const tool_m = draft.tcp_xyz_m ?? resolved.tcp_xyz_m ?? [0, 0, 0]
  const estimated = weightEstimated(imported)
  const weight = (
    <Row
      title="Weight"
      hint={estimated ? 'Estimated from its meshes. Weigh it before using the real arm.' : 'Of the whole unit'}
      warn={estimated}
      tip="The arm holds itself up against the weight on its wrist. Give the whole unit's weight and each part is scaled to match."
      control={
        <NumberInput
          label="Weight of the whole unit, in kilograms"
          unit="kg"
          value={draft.mass_kg}
          assumed={imported.mass_kg}
          onChange={(mass_kg) => change({ mass_kg })}
        />
      }
    />
  )

  return (
    <>
      <div className="grid min-h-0 items-stretch gap-5 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        {robot && arm && at >= 0 ? (
          <Suspense fallback={<div className="min-h-104 rounded-md bg-[#f7f7f5]" />}>
            <EndEffectorPreview
              robot={{
                ...robot,
                arms: robot.arms.map((one, index) => (index === at ? armCarrying(one, imported.gripper) : one)),
              }}
              arm={at}
              drawn={`${uploaded.name} ${arm.name} ${imported.joints.length}`}
              mountJoint={imported.mount_joint}
              toolJoint={imported.tool_joint ?? null}
              seat={seat}
              tool_m={tool_m}
              onSeat={(mount) => change({ mount })}
              onTool={(tcp_xyz_m) => change({ tcp_xyz_m })}
              className="min-h-104"
            />
          </Suspense>
        ) : (
          <p className="rounded-md border border-line px-4 py-3 text-sm text-muted">
            Choose a robot to see it on the arm.
          </p>
        )}

        <div className="flex min-w-0 flex-col gap-3.5">
          <ReadNote imported={imported} />
          {firstOnOurMotor && !saysOurMotor && (
            <p className="text-[13px] leading-5 text-muted">
              Its own settings say your code sends it commands, so it is set up as your own end effector.
            </p>
          )}
          {hand && wants !== null ? (
            <Note>
              <span>
                <b>This looks like a hand.</b> {own.length} of its joints move on their own, and our gripper motor moves
                one.
              </span>
              <Button variant="dark" size="sm" className="mt-2 w-fit" onClick={sendFromTheirCode}>
                Make it your own end effector <ArrowRight className="size-4" />
              </Button>
            </Note>
          ) : (
            wants !== null &&
            !needed.joint &&
            !needed.opening && (
              // Said by whatever refused it, less the name of the upload it starts with.
              <Note>
                <span>{wants.replace(`${uploaded.name}: `, '')}</span>
              </Note>
            )
          )}

          {onOurMotor ? (
            <Rows title="Your gripper">
              <JawRows imported={imported} draft={draft} needed={needed} change={change} />
              {weight}
            </Rows>
          ) : (
            <Rows title="Your end effector">{weight}</Rows>
          )}

          <Position
            seat={seat}
            tool_m={imported.tool_joint == null ? null : tool_m}
            onSeat={(mount) => change({ mount })}
            onTool={(tcp_xyz_m) => change({ tcp_xyz_m })}
          />
          <ErrorNote error={refused} className="[overflow-wrap:anywhere]" />
        </div>
      </div>

      <div className="sticky -bottom-6 z-20 -mx-6 -mb-6 flex items-center justify-end gap-2.5 border-t border-line bg-card px-5 py-4">
        <span className="mr-auto flex items-center gap-2 text-sm text-muted">
          {saving ? (
            <>
              <Spinner className="size-4" /> Saving…
            </>
          ) : settled ? (
            <>
              <Check className="size-4" /> Saved
            </>
          ) : null}
        </span>
        <Button variant="quiet" size="md" onClick={() => void cancel()}>
          {fresh ? 'Remove it' : 'Cancel'}
        </Button>
        <Button variant="dark" size="md" disabled={!settled} onClick={() => onDone(uploaded)}>
          Use this end effector
        </Button>
      </div>
    </>
  )
}

const AXES = ['X', 'Y', 'Z'] as const
const TURNS = ['Roll', 'Pitch', 'Yaw'] as const
const millimeters = (m: number) => Math.round(m * 10000) / 10

/**
 * Where it sits on the flange, and its tool point where that is ours to place, as numbers: what the handles in the view
 * came to, typed over for an exact value and taken on Enter or on leaving the field.
 */
function Position({
  seat,
  tool_m,
  onSeat,
  onTool,
}: {
  seat: { xyz_m: number[]; rpy_deg: number[] }
  /** The tool point, `null` where the URDF brings its own. */
  tool_m: number[] | null
  onSeat: (seat: { xyz_m: number[]; rpy_deg: number[] }) => void
  onTool: (xyz_m: number[]) => void
}) {
  const cell = (title: string, label: string, value: number, onCommit: (value: number) => void) => (
    <label key={label} className="flex min-w-0 items-center gap-1.5 text-[12px] text-muted">
      <span className="w-7 shrink-0 text-right">{label}</span>
      <ExactField label={`${title}: ${label}`} className="h-8 px-1.5 text-[13px]" value={value} onCommit={onCommit} />
    </label>
  )
  const moved = (was: number[], at: number, value: number) => was.map((one, index) => (index === at ? value : one))
  return (
    <section className="flex flex-col gap-1.5">
      <h4 className="flex items-baseline justify-between text-[12px] font-semibold tracking-[0.06em] text-muted uppercase">
        Position on the wrist
        <span className="font-normal tracking-normal normal-case">drag it in the view, or type</span>
      </h4>
      <div className="grid grid-cols-3 gap-x-2 gap-y-1.5 rounded-md border border-line px-2.5 py-2.5">
        {AXES.map((axis, at) =>
          cell('End effector, from the flange', `${axis}`, millimeters(seat.xyz_m[at] ?? 0), (value) =>
            onSeat({ ...seat, xyz_m: moved(seat.xyz_m, at, value / 1000) })
          )
        )}
        {TURNS.map((turn, at) =>
          cell('End effector, from the flange', turn, seat.rpy_deg[at] ?? 0, (value) =>
            onSeat({ ...seat, rpy_deg: moved(seat.rpy_deg, at, value) })
          )
        )}
        {tool_m !== null && (
          <>
            <span className="col-span-3 border-t border-line pt-1.5 text-[12px] text-muted">Tool point</span>
            {AXES.map((axis, at) =>
              cell('Tool point, from the flange', `${axis}`, millimeters(tool_m[at] ?? 0), (value) =>
                onTool(moved(tool_m, at, value / 1000))
              )
            )}
          </>
        )}
      </div>
      <p className="text-[12px] text-muted">Millimeters and degrees, from the arm&apos;s flange. Z points out of it.</p>
    </section>
  )
}

/** Something the form needs before the end effector can be used, said where the form starts. */
function Note({ children }: { children: ReactNode }) {
  return (
    <div
      role="status"
      className="flex items-start gap-2 rounded-md border border-warn/30 bg-warn-bg px-3.5 py-2.5 text-sm text-warn"
    >
      <TriangleAlert className="mt-0.5 size-4 shrink-0" />
      <div className="flex min-w-0 flex-col [overflow-wrap:anywhere]">{children}</div>
    </div>
  )
}

/** That the URDF was read, and behind a fold everything we did to fit it to the arm. */
function ReadNote({ imported }: { imported: Imported }) {
  const did = imported.assumptions.length
  return (
    <details className="group rounded-md bg-surface/60 px-3.5 py-2.5 text-sm">
      <summary className="flex cursor-pointer list-none items-center gap-2 [&::-webkit-details-marker]:hidden">
        <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-ink text-white">
          <Check className="size-3.5" />
        </span>
        <b>We read your URDF.</b>
        <span className="ml-auto flex items-center gap-1 text-[13px] text-muted">
          {did === 0 ? 'How it is attached' : `${did} ${did === 1 ? 'thing' : 'things'} we did for you`}
          <ChevronDown className="size-4 transition-transform group-open:rotate-180" />
        </span>
      </summary>
      <div className="flex flex-col gap-2 pt-2.5 leading-5 text-muted select-text">
        <p>
          Its first link is bolted to the arm&apos;s flange and the rest hangs from it. The arm is steered by its tool
          point and carries its weight, and it is drawn, simulated and recorded with the arm.
        </p>
        {did > 0 && (
          <ul className="flex list-disc flex-col gap-1.5 pl-5 [overflow-wrap:anywhere]">
            {imported.assumptions.map((assumption) => (
              <li key={assumption.kind + assumption.detail}>{assumption.detail}</li>
            ))}
          </ul>
        )}
      </div>
    </details>
  )
}

/**
 * One on our gripper motor, a classic two-finger gripper: how wide the jaws open and which joint the motor turns, both
 * read from the URDF where it says. Once it reads as one, the motor's angle with the jaws shut and open, the Anvil
 * Gripper's until changed. The motor itself is the Anvil Gripper's, and not the page's to change.
 */
function JawRows({
  imported,
  draft,
  needed,
  change,
}: {
  imported: Imported
  draft: EndEffectorSettings
  needed: ReturnType<typeof stillNeeded>
  change: (patch: Partial<EndEffectorSettings>) => void
}) {
  const resolved = imported.resolved
  const own = ownJoints(imported)
  return (
    <>
      <Row
        title="Jaw opening"
        hint="Between the jaws, fully open"
        needed={needed.opening}
        tip="For a two-finger gripper: our gripper motor opens and closes its jaws, and teleop and policies grip with it as they do with the Anvil Gripper. Grip strength and gains are tuned later, in Settings › Gains."
        control={
          <NumberInput
            label="Jaw opening, in millimeters"
            unit="mm"
            scale={1000}
            value={draft.opening_m}
            assumed={resolved.opening_m}
            needed={needed.opening}
            onChange={(opening_m) => change({ opening_m })}
          />
        }
      />
      {own.length > 1 && needed.jawName !== undefined && (
        <Row
          title="Jaw joint"
          hint="The joint our motor turns"
          needed={needed.joint}
          tip="Our gripper motor turns one joint of your URDF. A second jaw follows it if your URDF makes it a mimic of the first."
          control={
            <Select
              size="sm"
              label="Joint the motor turns"
              value={needed.jawName}
              options={own.map((one) => ({ value: one.name, label: one.name }))}
              onChange={(urdf_joint) => change({ urdf_joint })}
              className="h-10 w-44"
            />
          }
        />
      )}
      {resolved.joint && (
        <Row
          title="Motor angle"
          hint="Jaws shut, then fully open"
          tip="How far our motor turns to open your jaws: we take the jaws to open evenly between these two angles. Left as they are, they are the Anvil Gripper's, which is right for new fingers on its mechanism. Jaws that meet sooner, or stop opening sooner, need their own: read each off Robot info, the gripper's Motor angle, with the jaws shut and then fully open."
          control={
            <span className="flex shrink-0 items-center gap-1.5">
              <NumberInput
                label="Motor angle with the jaws shut, in degrees"
                unit="°"
                className="w-24"
                value={draft.closed_deg}
                assumed={resolved.closed_deg}
                onChange={(closed_deg) => change({ closed_deg })}
              />
              <span className="text-[13px] text-muted">to</span>
              <NumberInput
                label="Motor angle with the jaws fully open, in degrees"
                unit="°"
                className="w-24"
                value={draft.open_deg}
                assumed={resolved.open_deg}
                onChange={(open_deg) => change({ open_deg })}
              />
            </span>
          }
        />
      )}
    </>
  )
}
