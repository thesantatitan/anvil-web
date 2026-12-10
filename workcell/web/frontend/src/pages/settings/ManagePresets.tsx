import { ChevronDown, ChevronRight, Pencil, Trash2 } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { call, client } from '@/api/client'
import {
  armPresetLine,
  controllerLabel,
  gainText,
  GRIPPER_FIELDS,
  gripperPresetLine,
  type ArmPreset,
  type GripperPreset,
  type TuningProfile,
} from '@/api/tuning'
import { gripperLabel, variantLabel } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { DialogContent } from '@/components/ui/Dialog'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'

// The longest name the backend takes for a profile or a preset.
export const NAME_MAX = 64

/**
 * The presets profiles are made of, to rename and to delete: one controller's arm presets, its joint gains,
 * and every gripper preset, a gripper's gains and grip assist. A preset is shared by the profiles that use it, so it
 * goes only once none does; its numbers change where a profile that uses it is saved.
 */
export function ManagePresets({
  controller,
  profiles,
  armPresets,
  gripperPresets,
  onChanged,
}: {
  controller: string
  /** Every profile, of every controller: a gripper preset may be in another controller's. */
  profiles: TuningProfile[]
  armPresets: ArmPreset[]
  gripperPresets: GripperPreset[]
  onChanged: () => void
}) {
  const action = useAction()
  const busy = action.pending !== null
  const nameOf = (id: number) => {
    const found = profiles.find((profile) => profile.id === id)
    if (found === undefined) return `profile ${id}`
    return found.controller === controller ? found.name : `${found.name} (${controllerLabel(found.controller)})`
  }
  const run = (name: string, request: () => Promise<unknown>) =>
    action.run(name, async () => {
      await request()
      onChanged()
    })
  const armPath = (preset: ArmPreset) => ({ params: { path: { preset_id: preset.id } } })
  const gripperPath = (preset: GripperPreset) => ({ params: { path: { preset_id: preset.id } } })

  return (
    <DialogContent
      title="Presets"
      description="What profiles are made of. A preset is shared: saving a profile that uses one changes it for every profile that does."
      className="max-w-[min(920px,calc(100vw-32px))]"
    >
      <ErrorNote error={action.error} />
      <div className="grid gap-5 lg:grid-cols-2">
        <PresetList title={`Arm presets · ${controllerLabel(controller)}`} empty="No arm presets.">
          {armPresets.map((preset) => (
            <PresetRow
              key={preset.id}
              name={preset.name}
              line={armPresetLine(preset)}
              unfit={preset.unfit}
              usedBy={preset.profiles.map(nameOf)}
              busy={busy}
              onRename={(name) =>
                void run(`rename arm ${preset.id}`, () =>
                  call(
                    client.PATCH('/api/v1/tuning/arm-presets/{preset_id}', {
                      ...armPath(preset),
                      body: { name, capture: false },
                    })
                  )
                )
              }
              onDelete={() =>
                void run(`delete arm ${preset.id}`, () =>
                  call(client.DELETE('/api/v1/tuning/arm-presets/{preset_id}', armPath(preset)))
                )
              }
            >
              <ArmDetail preset={preset} />
            </PresetRow>
          ))}
        </PresetList>
        <PresetList title="Gripper presets" empty="No gripper presets.">
          {gripperPresets.map((preset) => (
            <PresetRow
              key={preset.id}
              name={preset.name}
              tag={gripperLabel(preset.gripper)}
              line={gripperPresetLine(preset)}
              unfit={preset.fits !== false ? null : `No arm here carries the ${gripperLabel(preset.gripper)}`}
              usedBy={preset.profiles.map(nameOf)}
              busy={busy}
              onRename={(name) =>
                void run(`rename gripper ${preset.id}`, () =>
                  call(
                    client.PATCH('/api/v1/tuning/gripper-presets/{preset_id}', {
                      ...gripperPath(preset),
                      body: { name },
                    })
                  )
                )
              }
              onDelete={() =>
                void run(`delete gripper ${preset.id}`, () =>
                  call(client.DELETE('/api/v1/tuning/gripper-presets/{preset_id}', gripperPath(preset)))
                )
              }
            >
              <GripperDetail preset={preset} />
            </PresetRow>
          ))}
        </PresetList>
      </div>
    </DialogContent>
  )
}

function PresetList({ title, empty, children }: { title: string; empty: string; children: ReactNode[] }) {
  return (
    <section className="flex min-w-0 flex-col gap-2">
      <h3 className="text-[13px] font-semibold">{title}</h3>
      {children.length === 0 ? (
        <p className="text-sm text-muted">{empty}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-line rounded-md border border-line">{children}</ul>
      )}
    </section>
  )
}

/** One preset: its name, its numbers in a line, the profiles made with it, and its full numbers a tap away. */
function PresetRow({
  name,
  tag,
  line,
  unfit,
  usedBy,
  busy,
  onRename,
  onDelete,
  children,
}: {
  name: string
  tag?: string
  line: string
  unfit: string | null
  usedBy: string[]
  busy: boolean
  onRename: (name: string) => void
  onDelete: () => void
  children: ReactNode
}) {
  const [open, setOpen] = useState(false)
  const used = usedBy.length > 0
  return (
    <li className={cn('flex flex-col gap-1.5 px-3 py-2.5', unfit !== null && 'opacity-60')}>
      <div className="flex items-center gap-x-2">
        <button
          type="button"
          aria-label={open ? `Hide ${name}'s numbers` : `Show ${name}'s numbers`}
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex size-7 cursor-pointer items-center justify-center rounded-sm text-muted hover:bg-surface hover:text-ink"
        >
          {open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
        </button>
        <Name name={name} disabled={busy} onRename={onRename} />
        {tag && <span className="truncate font-mono text-[11px] text-muted">{tag}</span>}
        <span className="flex-1" />
        <DeleteButton
          what={name}
          disabled={busy || used}
          title={
            used ? `In ${usedBy.join(', ')}: change or delete ${usedBy.length > 1 ? 'those' : 'it'} first` : undefined
          }
          onDelete={onDelete}
        />
      </div>
      <span className="pl-9 font-mono text-xs text-ink-2">{line}</span>
      <span className="pl-9 text-xs text-muted" title={unfit ?? undefined}>
        {unfit !== null ? 'Not for this robot' : used ? `In ${usedBy.join(', ')}` : 'In no profile'}
      </span>
      {open && <div className="pl-9">{children}</div>}
    </li>
  )
}

/** Every joint's gains an arm preset holds, a table per kind of arm and per arm tuned apart from its kind. */
function ArmDetail({ preset }: { preset: ArmPreset }) {
  const apartOf = (kind: ArmPreset['arms'][number]) =>
    preset.arms.filter((arm) => arm.arm && arm.variant === kind.variant && arm.role === kind.role).map((arm) => arm.arm)
  return (
    <div className="flex flex-col gap-3 pt-1">
      {preset.arms.map((arm) => (
        <table key={`${arm.role} ${arm.variant} ${arm.arm ?? ''}`} className="w-full max-w-md font-mono text-xs">
          <caption className="pb-1 text-left font-sans text-[11px] font-semibold text-muted">
            {arm.role} {variantLabel(arm.variant)}
            {arm.arm ? ` · ${arm.arm} arm` : apartOf(arm).length > 0 && ` · every arm but ${apartOf(arm).join(', ')}`}
          </caption>
          <thead>
            <tr className="text-muted">
              <th className="py-0.5 text-left font-normal">joint</th>
              <th className="py-0.5 text-right font-normal">kp</th>
              <th className="py-0.5 text-right font-normal">kd</th>
            </tr>
          </thead>
          <tbody>
            {arm.joints.map((joint, index) => (
              <tr key={index} className="border-t border-line">
                <td className="py-0.5">J{index + 1}</td>
                <td className="py-0.5 text-right">{gainText(joint.kp)}</td>
                <td className="py-0.5 text-right">{gainText(joint.kd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
    </div>
  )
}

/** Every setting a gripper preset holds, each with its unit, and those of each arm it holds apart. */
function GripperDetail({ preset }: { preset: GripperPreset }) {
  const apart = Object.keys(preset.arms)
  const groups = [
    { caption: apart.length > 0 ? `every arm but ${apart.join(', ')}` : null, settings: preset },
    ...Object.entries(preset.arms).map(([arm, settings]) => ({ caption: `${arm} arm`, settings })),
  ]
  return (
    <div className="flex flex-col gap-3 pt-1">
      {groups.map(({ caption, settings }) => {
        const values: Record<string, number | undefined> = { kp: settings.kp, kd: settings.kd, ...settings.assist }
        return (
          <div key={caption ?? ''} className="flex flex-col gap-1">
            {caption && <span className="text-[11px] font-semibold text-muted">{caption}</span>}
            <dl className="grid max-w-md grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-xs">
              {GRIPPER_FIELDS.map(({ key, label, unit }) =>
                values[key] === undefined ? null : (
                  <div key={key} className="contents">
                    <dt className="text-muted">{label}</dt>
                    <dd className="font-mono">
                      {gainText(values[key])} {unit}
                    </dd>
                  </div>
                )
              )}
            </dl>
          </div>
        )
      })}
    </div>
  )
}

/** A name, renamed in place from its pencil: Enter takes the new one, Escape or an empty one leaves it. */
export function Name({
  name,
  disabled,
  onRename,
}: {
  name: string
  disabled: boolean
  onRename: (name: string) => void
}) {
  const [typed, setTyped] = useState<string | null>(null)
  if (typed === null) {
    return (
      <span className="flex items-center gap-1">
        <span className="font-semibold">{name}</span>
        <button
          type="button"
          aria-label={`Rename ${name}`}
          title="Rename"
          disabled={disabled}
          className="flex size-7 cursor-pointer items-center justify-center rounded-sm text-muted hover:bg-surface hover:text-ink disabled:cursor-not-allowed disabled:opacity-40"
          onClick={() => setTyped(name)}
        >
          <Pencil className="size-3.5" />
        </button>
      </span>
    )
  }
  const commit = () => {
    const next = typed.trim()
    setTyped(null)
    if (next !== '' && next !== name) onRename(next)
  }
  return (
    <input
      autoFocus
      aria-label={`New name for ${name}`}
      value={typed}
      maxLength={NAME_MAX}
      onChange={(event) => setTyped(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === 'Enter') commit()
        if (event.key === 'Escape') setTyped(null)
      }}
      className="h-9 w-40 rounded-sm border border-line-strong bg-card px-2 text-sm font-semibold outline-none focus-visible:border-ink"
    />
  )
}

/** Delete in two taps: the first asks, on the row itself, the second does it. */
export function DeleteButton({
  what,
  disabled,
  title,
  onDelete,
}: {
  what: string
  disabled: boolean
  title?: string
  onDelete: () => void
}) {
  const [asking, setAsking] = useState(false)
  if (!asking) {
    return (
      <Button
        size="sm"
        variant="ghost"
        className="text-bad-ink"
        aria-label={`Delete ${what}`}
        title={title ?? 'Delete'}
        disabled={disabled}
        onClick={() => setAsking(true)}
      >
        <Trash2 className="size-4" />
      </Button>
    )
  }
  return (
    <span className="flex items-center gap-1.5 text-[13px]">
      Delete {what}?
      <Button size="sm" variant="danger" disabled={disabled} onClick={onDelete}>
        Delete
      </Button>
      <Button size="sm" variant="quiet" onClick={() => setAsking(false)}>
        Keep
      </Button>
    </span>
  )
}
