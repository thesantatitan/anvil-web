import { Download, Plus, SlidersHorizontal, Trash2, TriangleAlert } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import {
  endEffectorDownloadUrl,
  removeEndEffector,
  uploadedEndEffectors,
  weightEstimated,
  type UploadedEndEffector,
} from '@/api/endEffectors'
import {
  drivenGripperOf,
  endKindOfGripper,
  gripperLabel,
  isUploaded,
  SHIPPED_END,
  urdfOf,
  type ArmWire,
  type EndChoice,
  type EndKind,
} from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button, buttonVariants } from '@/components/ui/Button'
import { Dialog, DialogClose, DialogContent } from '@/components/ui/Dialog'
import { InfoTip } from '@/components/ui/InfoTip'
import { Spinner } from '@/components/ui/Spinner'
import { Switch } from '@/components/ui/Switch'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'

import { EndEffectorDialog, type Editing } from './EndEffectorDialog'
import { endOf, type ModeChoice } from './useModeChoice'

function optionClass(selected: boolean) {
  return cn(
    'flex cursor-pointer flex-col gap-1 rounded-md border-2 px-4 py-2.5 text-left disabled:cursor-not-allowed disabled:opacity-40',
    selected ? 'border-ink bg-card' : 'border-surface bg-surface hover:border-line-strong'
  )
}

// The ways an end effector of the customer's own goes on an arm, said by what it is.
const CUSTOM: { kind: Exclude<EndKind, 'shipped'>; label: string; description: string }[] = [
  {
    kind: 'motor',
    label: 'Built on the Anvil Gripper',
    description: 'Your jaws on our gripper motor. We send commands to it.',
  },
  {
    kind: 'code',
    label: 'Your own end effector',
    description: 'A hand or tool with its own motors. Your code sends commands to it.',
  },
  { kind: 'none', label: 'Nothing mounted', description: 'The arm ends at its flange.' },
]

/** A follower as its tab names it: by its side where it has one. */
function armTitle(arm: ArmWire): string {
  if (arm.side === 'left') return 'Left arm'
  if (arm.side === 'right') return 'Right arm'
  return arm.name.charAt(0).toUpperCase() + arm.name.slice(1)
}

/** What a choice is called, in a tab's small print. */
function endTitle(end: EndChoice, shipped: string, all: UploadedEndEffector[]): string {
  if (end.kind === 'shipped') return shipped
  if (end.kind === 'none') return 'Nothing mounted'
  const chosen = end.gripper && urdfOf(end.gripper)
  const upload = all.find((one) => one.imported && urdfOf(one.imported.gripper) === chosen)
  return upload?.name ?? (end.gripper ? 'Custom' : 'Not chosen yet')
}

/**
 * What the followers end in. The gripper the arms ship with, as nearly everyone keeps, or a custom one: the customer's
 * own on our gripper motor, their own that their code sends commands to, or nothing. Their own are uploaded here, a URDF and its
 * meshes, and chosen from the list of every one uploaded. One choice goes on every follower, or, where a robot has more
 * than one, each follower its own, as a left and a right hand need.
 */
export function EndEffectorOptions({ choice }: { choice: ModeChoice }) {
  const { followers, ends, setEnd, setPerArm, chosenRobot, control, presetOf, arms, preset } = choice
  const [tab, setTab] = useState<string | null>(null)
  const [all, setAll] = useState<UploadedEndEffector[] | null>(null)
  const [editing, setEditing] = useState<Editing | null>(null)
  // The name a new upload was kept under while its dialog is open.
  const fresh = useRef<string | null>(null)
  // The kind last looked at under Custom, kept while the Anvil gripper is chosen so coming back shows it again.
  const [customKind, setCustomKind] = useState<Exclude<EndKind, 'shipped'> | null>(null)

  useEffect(() => {
    uploadedEndEffectors().then(setAll, () => setAll([]))
  }, [])

  const arm = followers.find((one) => one.name === tab) ?? followers[0]
  const shippedArm = (presetOf(chosenRobot, control) ?? presetOf(chosenRobot, 'quest'))?.wire.robot.arms.find(
    (one) => one.role === 'follower'
  )
  const shippedGripper = shippedArm && drivenGripperOf(shippedArm)
  const shipped = shippedGripper ? gripperLabel(shippedGripper.family) : 'Standard gripper'
  if (arm === undefined) return null
  const end = endOf(ends, arm.name)
  const custom = end.kind === 'shipped' ? null : end.kind
  const choose = (next: EndChoice) => setEnd(arm.name, next)
  const chosenUrdf = end.gripper && urdfOf(end.gripper)
  const chosenUpload = (all ?? []).find((one) => one.imported && urdfOf(one.imported.gripper) === chosenUrdf)
  // The arms hold themselves up against the weight on their wrists: a guessed one is the sim's to shrug off, not theirs.
  const guessedOnHardware = !choice.sim && chosenUpload?.imported != null && weightEstimated(chosenUpload.imported)

  function chooseKind(kind: Exclude<EndKind, 'shipped'>) {
    setCustomKind(kind)
    if (kind === end.kind) return
    // The one of this kind chosen before, on this arm or another, comes back with the kind.
    const before = [end, ...followers.map((one) => endOf(ends, one.name))].find(
      (one) => one.gripper && endKindOfGripper(one.gripper) === kind
    )
    choose({ kind, gripper: isUploaded(kind) ? (before?.gripper ?? null) : null })
  }

  /** Closes the dialog: `used` goes on the arm, and a new upload closed any other way is removed again. */
  async function close(used?: UploadedEndEffector) {
    const unused = used ? null : fresh.current
    fresh.current = null
    setEditing(null)
    if (unused !== null) await removeEndEffector(unused).catch(() => undefined)
    await reload(used)
  }

  /** Opens the dialog on `uploaded`, or on a new upload. */
  function edit(uploaded: UploadedEndEffector | null) {
    setEditing({ onOurMotor: custom === 'motor', uploaded })
  }

  /** Reads the list again, `chosen` going on the arm first so a Save pressed meanwhile carries it. */
  async function reload(chosen?: UploadedEndEffector) {
    if (chosen?.imported) {
      choose({ kind: endKindOfGripper(chosen.imported.gripper), gripper: chosen.imported.gripper })
    }
    setAll(await uploadedEndEffectors())
  }

  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-semibold text-muted">End effector</h3>
      <div className="flex flex-col rounded-md border border-line bg-card">
        {followers.length > 1 && (
          <div className="flex min-h-13 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-line px-3 py-2">
            {ends.perArm ? (
              <div role="tablist" aria-label="Arm" className="inline-flex gap-0.5 rounded-[9px] bg-surface p-0.5">
                {followers.map((one) => (
                  <button
                    key={one.name}
                    type="button"
                    role="tab"
                    aria-selected={one.name === arm.name}
                    title={endTitle(endOf(ends, one.name), shipped, all ?? [])}
                    onClick={() => setTab(one.name)}
                    className={cn(
                      'flex h-9 cursor-pointer items-center rounded-[7px] px-3.5 text-sm',
                      one.name === arm.name
                        ? 'bg-card font-semibold shadow-[0_1px_2px_rgb(0_0_0/0.08),0_0_0_0.5px_rgb(0_0_0/0.05)]'
                        : 'font-medium text-muted hover:text-ink'
                    )}
                  >
                    {armTitle(one)}
                  </button>
                ))}
              </div>
            ) : (
              <span className="text-sm font-medium">Same on both arms</span>
            )}
            <label className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
              Different on each arm
              <Switch
                checked={ends.perArm}
                onCheckedChange={setPerArm}
                aria-label="Choose a different end effector for each arm"
              />
            </label>
          </div>
        )}
        <div className="flex flex-col gap-3 p-3">
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              aria-pressed={custom === null}
              className={optionClass(custom === null)}
              onClick={() => choose(SHIPPED_END)}
            >
              <span className="text-[15px] font-semibold">{shipped}</span>
              <span className="text-[13px] text-muted">The one the arms ship with</span>
            </button>
            <button
              type="button"
              aria-pressed={custom !== null}
              className={optionClass(custom !== null)}
              onClick={() => chooseKind(customKind ?? 'motor')}
            >
              <span className="text-[15px] font-semibold">Custom</span>
              <span className="text-[13px] text-muted">Your own, or nothing at all</span>
            </button>
          </div>
          {custom !== null && (
            <>
              <div className="grid grid-cols-3 gap-2 border-t border-line pt-3">
                {CUSTOM.map((option) => (
                  <button
                    key={option.kind}
                    type="button"
                    aria-pressed={option.kind === custom}
                    className={cn(optionClass(option.kind === custom), 'px-3')}
                    onClick={() => chooseKind(option.kind)}
                  >
                    <span className="text-sm font-semibold">{option.label}</span>
                    <span className="text-[13px] leading-[18px] text-muted">{option.description}</span>
                  </button>
                ))}
              </div>
              {custom === 'code' && <CanWarning arm={arm} />}
              {custom !== 'none' && (
                <Uploads
                  kind={custom}
                  all={all}
                  chosen={end.gripper && urdfOf(end.gripper)}
                  onChoose={(gripper) => choose({ kind: custom, gripper })}
                  onEdit={edit}
                  onUpload={() => edit(null)}
                  onRemoved={(one) => {
                    if (one.imported && urdfOf(one.imported.gripper) === (end.gripper && urdfOf(end.gripper))) {
                      choose({ kind: custom, gripper: null })
                    }
                    void reload()
                  }}
                />
              )}
              {guessedOnHardware && chosenUpload && (
                <p
                  role="status"
                  className="flex items-start gap-2 rounded-md border border-warn/30 bg-warn-bg px-3.5 py-2.5 text-sm text-warn"
                >
                  <TriangleAlert className="mt-0.5 size-4 shrink-0" />
                  <span>
                    <b>{chosenUpload.name}&apos;s weight is our estimate.</b> Weigh it and enter that in{' '}
                    <button
                      type="button"
                      className="cursor-pointer font-semibold underline"
                      onClick={() => edit(chosenUpload)}
                    >
                      its settings
                    </button>
                    , or the real arm will sag or lift.
                  </span>
                </p>
              )}
            </>
          )}
        </div>
      </div>
      <Dialog open={editing !== null} onOpenChange={(open) => !open && void close()}>
        {editing !== null && (
          <EndEffectorDialog
            editing={editing}
            robot={preset && arms ? { ...preset.wire.robot, arms } : null}
            arm={arm}
            onUploaded={(name) => {
              fresh.current = name
            }}
            onClose={() => void close()}
            onDone={(uploaded) => void close(uploaded)}
          />
        )}
      </Dialog>
    </section>
  )
}

/** CAN IDs as a person reads them, in hex, each run of neighbors as its first and last. */
function idRuns(ids: number[]): string {
  const hex = (id: number) => `0x${id.toString(16).padStart(2, '0')}`
  const sorted = [...new Set(ids)].sort((one, other) => one - other)
  const runs: string[] = []
  for (let first = 0; first < sorted.length; ) {
    let last = first
    while (sorted[last + 1] === (sorted[last] ?? 0) + 1) last += 1
    const [from, to] = [sorted[first] ?? 0, sorted[last] ?? 0]
    runs.push(from === to ? hex(from) : `${hex(from)}–${hex(to)}`)
    first = last + 1
  }
  return runs.join(', ')
}

/**
 * What an end effector with motors of its own must never do on the arm's CAN interface, said in red where one is
 * chosen: send on an ID the arm's motors use. Nothing on the page checks it, so it is said, with which IDs those are.
 */
function CanWarning({ arm }: { arm: ArmWire }) {
  const joints = arm.description.joints
  return (
    <p className="flex items-start gap-2 rounded-md border border-bad-line bg-bad-bg px-3.5 py-2.5 text-sm text-bad-ink">
      <TriangleAlert className="mt-0.5 size-4 shrink-0" />
      <span>
        <b>On the arm&apos;s CAN interface? Never send on a CAN ID the arm&apos;s motors use:</b> the motor would move.{' '}
        <InfoTip label="Which IDs" className="text-bad-ink hover:text-bad-ink">
          This arm&apos;s motors use {idRuns(joints.map((joint) => joint.slave_id))} and{' '}
          {idRuns(joints.map((joint) => joint.master_id))}. Off limits too: the first of those plus 0x100, 0x200 or
          0x300, and 0x7ff.
        </InfoTip>
      </span>
    </p>
  )
}

/**
 * Every end effector uploaded of one kind, in a list no taller than a few rows however many there are, the chosen one
 * marked; each set up again, downloaded or removed from its row, and a new one added at the top.
 */
function Uploads({
  kind,
  all,
  chosen,
  onChoose,
  onEdit,
  onUpload,
  onRemoved,
}: {
  kind: 'motor' | 'code'
  all: UploadedEndEffector[] | null
  chosen: string | null | undefined
  onChoose: (gripper: NonNullable<UploadedEndEffector['imported']>['gripper']) => void
  onEdit: (uploaded: UploadedEndEffector) => void
  onUpload: () => void
  onRemoved: (uploaded: UploadedEndEffector) => void
}) {
  // One that no longer reads is of no kind, and is listed under both so it can be removed.
  const listed = (all ?? []).filter((one) => one.imported == null || endKindOfGripper(one.imported.gripper) === kind)
  const unlisted =
    typeof chosen === 'string' &&
    all !== null &&
    !all.some((one) => one.imported && urdfOf(one.imported.gripper) === chosen)
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h4 className="flex items-center gap-1.5 text-sm font-semibold">
          Uploaded
          {listed.length > 0 && <span className="font-normal text-muted">· {listed.length}</span>}
        </h4>
        <Button size="sm" variant={listed.length === 0 ? 'dark' : 'quiet'} onClick={onUpload}>
          <Plus className="size-4" />
          Upload a URDF
        </Button>
      </div>
      {all === null ? (
        <p className="flex items-center gap-2 text-sm text-muted">
          <Spinner className="size-4" />
          Reading what was uploaded…
        </p>
      ) : listed.length === 0 ? (
        <p className="text-sm text-muted">Nothing uploaded yet.</p>
      ) : (
        <ul className="flex max-h-44 flex-col divide-y divide-line overflow-y-auto rounded-md border border-line">
          {listed.map((one) => (
            <UploadRow
              key={one.name}
              uploaded={one}
              chosen={one.imported != null && urdfOf(one.imported.gripper) === chosen}
              onChoose={onChoose}
              onEdit={() => onEdit(one)}
              onRemoved={() => onRemoved(one)}
            />
          ))}
        </ul>
      )}
      {unlisted && <p className="text-[13px] leading-5 text-muted">The arm carries one that is not in this list.</p>}
    </div>
  )
}

/** One line of what an uploaded end effector is. */
function summary(uploaded: UploadedEndEffector): string {
  const imported = uploaded.imported
  if (imported == null) return uploaded.error ?? 'It no longer reads.'
  const gripper = imported.gripper
  const weight = `${imported.mass_kg.toFixed(2)} kg`
  if ('external' in gripper) {
    const own = imported.joints.filter((joint) => joint.mimics == null).length
    return `${own} ${own === 1 ? 'joint' : 'joints'} · ${weight}`
  }
  return `Opens ${(gripper.opening_m * 1000).toFixed(0)} mm · ${weight} · ${gripper.joint.model}`
}

/** One uploaded end effector on one line: chosen by clicking it, then set up again, downloaded, or removed. */
function UploadRow({
  uploaded,
  chosen,
  onChoose,
  onEdit,
  onRemoved,
}: {
  uploaded: UploadedEndEffector
  chosen: boolean
  onChoose: (gripper: NonNullable<UploadedEndEffector['imported']>['gripper']) => void
  onEdit: () => void
  onRemoved: () => void
}) {
  const { name, imported, in_use: inUse } = uploaded
  return (
    <li className={cn('flex items-center gap-0.5 py-0.5 pr-1 pl-3', chosen && 'bg-surface/60')}>
      <button
        type="button"
        aria-pressed={chosen}
        disabled={imported == null}
        className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 py-1.5 text-left disabled:cursor-not-allowed"
        onClick={() => imported && onChoose(imported.gripper)}
      >
        {imported ? (
          <span
            className={cn(
              'size-3.5 shrink-0 rounded-full border-2',
              chosen ? 'border-ink bg-ink' : 'border-line-strong bg-card'
            )}
          />
        ) : (
          <TriangleAlert className="size-4 shrink-0 text-warn" />
        )}
        <span className="flex min-w-0 flex-col">
          <span className="flex items-center gap-2 text-sm font-semibold">
            <span className="truncate">{name}</span>
            {inUse && <span className="rounded-sm bg-surface px-1.5 text-[12px] font-medium text-muted">Saved</span>}
            {imported && weightEstimated(imported) && (
              <span
                className="rounded-sm bg-warn-bg px-1.5 text-[12px] font-medium text-warn"
                title="Its URDF has no masses, so its weight is our estimate. Set it up to enter what it weighs."
              >
                Weight estimated
              </span>
            )}
          </span>
          <span className={cn('truncate text-[13px]', imported ? 'text-muted' : 'text-warn')}>{summary(uploaded)}</span>
        </span>
      </button>
      {imported && (
        <Button
          size="icon"
          variant="ghost"
          aria-label={`Set up ${name}`}
          title="Where it sits, what it weighs, how it opens"
          onClick={onEdit}
        >
          <SlidersHorizontal className="size-4" />
        </Button>
      )}
      <a
        href={endEffectorDownloadUrl(name)}
        download
        aria-label={`Download ${name}`}
        title={`Download ${name} as a zip`}
        className={buttonVariants({ variant: 'ghost', size: 'icon' })}
      >
        <Download className="size-4" />
      </a>
      <Remove name={name} inUse={inUse} onRemoved={onRemoved} />
    </li>
  )
}

/** The trash on a row: removes the end effector once confirmed, refused while the saved workcell carries it. */
function Remove({ name, inUse, onRemoved }: { name: string; inUse: boolean; onRemoved: () => void }) {
  const [confirming, setConfirming] = useState(false)
  const remove = useAction()
  return (
    <Dialog open={confirming} onOpenChange={setConfirming}>
      <Button
        size="icon"
        variant="ghost"
        aria-label={`Remove ${name}`}
        title={inUse ? 'The saved robot carries it: choose another end effector and save first' : `Remove ${name}`}
        disabled={inUse}
        onClick={() => {
          remove.clearError()
          setConfirming(true)
        }}
      >
        <Trash2 className="size-4" />
      </Button>
      {confirming && (
        <DialogContent
          title={`Remove ${name}?`}
          description="This permanently deletes its URDF, meshes and settings from the robot’s computer. It can’t be undone: download it first to keep a copy."
          className="max-w-110"
        >
          <ErrorNote error={remove.error} />
          <div className="flex justify-end gap-2.5">
            <DialogClose asChild>
              <Button variant="quiet">Cancel</Button>
            </DialogClose>
            <Button
              variant="danger"
              disabled={remove.pending !== null}
              onClick={async () => {
                if (!(await remove.run('remove', () => removeEndEffector(name)))) return
                setConfirming(false)
                onRemoved()
              }}
            >
              {remove.pending !== null ? <Spinner /> : <Trash2 className="size-4" />}
              Remove permanently
            </Button>
          </div>
        </DialogContent>
      )}
    </Dialog>
  )
}
