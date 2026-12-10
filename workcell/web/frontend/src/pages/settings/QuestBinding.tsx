import { Check, Pencil } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import type { TuningProfile } from '@/api/tuning'
import { Button } from '@/components/ui/Button'
import { Dialog, DialogClose, DialogContent } from '@/components/ui/Dialog'
import { cn } from '@/lib/utils'

import type { AnnotationPreset } from './Annotations'
import { NumberField } from './NumberField'
import {
  bindingOf,
  boundOf,
  firstArgument,
  lockedArms,
  summaryOf,
  type Control,
  type ControlGroup,
  type Named,
  type Way,
} from './questActions'

const selectClass =
  'h-11 min-w-0 cursor-pointer rounded-sm border border-line-strong bg-card px-2.5 text-sm outline-none focus-visible:border-ink disabled:cursor-not-allowed disabled:opacity-40'

const HANDS = [
  { id: 'left', label: 'Left' },
  { id: 'right', label: 'Right' },
]
const ARMS = [
  { id: 'left', label: 'Left arm' },
  { id: 'right', label: 'Right arm' },
  { id: 'both', label: 'Both arms' },
]
const OUTCOMES = [
  { id: 'unlabeled', label: 'Unlabeled' },
  { id: 'success', label: 'Success' },
  { id: 'failure', label: 'Failure' },
]

/** What a control cannot be bound for yet, and where to mend that; `null` for one that can. */
function missing(control: Control, named: Named): string | null {
  if (control.ways.every((way) => way.asks === 'profile') && named.profiles.length === 0) {
    return 'Save a profile under Gains first.'
  }
  if (control.ways.every((way) => way.asks === 'annotation') && named.presets.length === 0) {
    return 'Define an annotation under Settings › Data first.'
  }
  return null
}

/**
 * One button's press or hold: what it is bound to, in a few words, and behind it the picker, every control a button
 * can work by what it is for, each said in a line, with the ways to work the chosen one, a switch flipped or set on
 * or off, and what that way still asks: whose controller, which arms, the outcome, the profile.
 */
export function QuestBinding({
  title,
  kind,
  button,
  binding,
  groups,
  profiles,
  presets,
  followers,
  disabled,
  onChange,
}: {
  /** The button and how it is pressed, as the picker is headed: `Left X · press`. */
  title: string
  kind: 'Press' | 'Hold'
  button: string
  binding: string | null
  groups: ControlGroup[]
  profiles: TuningProfile[]
  presets: AnnotationPreset[]
  followers: number
  disabled: boolean
  onChange: (binding: string | null) => void
}) {
  const [open, setOpen] = useState(false)
  const named: Named = { profiles, presets, followers }
  const bound = boundOf(binding, groups)
  const summary = summaryOf(binding, groups, named)
  const pressed = kind === 'Press' ? 'pressed' : 'held'

  const work = (way: Way, kept = bound) => {
    const argument = firstArgument(
      way,
      button,
      named,
      kept ? { asks: kept.way.asks, argument: kept.argument } : undefined
    )
    if (argument !== undefined) onChange(bindingOf(way, argument))
  }
  const give = (argument: string | null) => bound && onChange(bindingOf(bound.way, argument))

  return (
    <div className="flex items-center gap-2">
      <span className="w-10 shrink-0 text-[13px] text-muted">{kind}</span>
      <button
        type="button"
        aria-label={`${title}: ${summary.title}${summary.detail ? `, ${summary.detail}` : ''}. Change`}
        title={bound === null ? `Does nothing when ${pressed}` : `${bound.control.help} ${bound.way.does}`}
        onClick={() => setOpen(true)}
        className="group flex h-11 min-w-0 flex-1 cursor-pointer items-center gap-2 rounded-sm border border-line-strong bg-card px-3 text-left text-sm hover:bg-surface"
      >
        <span className="min-w-0 flex-1 truncate">
          <span className={cn(binding === null ? 'text-muted' : 'font-semibold')}>{summary.title}</span>
          {summary.detail && <span className="text-muted"> · {summary.detail}</span>}
        </span>
        <Pencil className="size-3.5 shrink-0 text-subtle group-hover:text-ink" />
      </button>
      <Dialog open={open} onOpenChange={setOpen}>
        {open && (
          <DialogContent
            title={title}
            description={`What the button does when ${pressed}. Each change is taken as you make it.`}
            className="max-w-4xl"
          >
            <div className="grid grid-cols-1 items-start gap-5 md:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
              <div className="flex flex-col gap-4" role="radiogroup" aria-label={`${title} does`}>
                <Row
                  title="Nothing"
                  help={`The button does nothing when ${pressed}.`}
                  checked={binding === null}
                  disabled={disabled}
                  onPick={() => onChange(null)}
                />
                {groups.map((group) => (
                  <div key={group.title} className="flex flex-col gap-1">
                    <span className="px-1 text-xs font-semibold tracking-wide text-muted uppercase">{group.title}</span>
                    {group.controls.map((control) => {
                      const lacking = missing(control, named)
                      return (
                        <Row
                          key={control.id}
                          title={control.title}
                          help={lacking ?? control.help}
                          checked={bound?.control.id === control.id}
                          disabled={disabled || lacking !== null}
                          // A control already chosen keeps the way it is worked.
                          onPick={() => bound?.control.id !== control.id && work(control.ways[0]!)}
                        />
                      )
                    })}
                  </div>
                ))}
              </div>
              {/* Beside the list and in sight however far it is scrolled: what was chosen, and how it is worked. */}
              <div
                className="flex flex-col gap-4 rounded-md bg-surface p-4 md:sticky md:top-0"
                data-testid="binding-detail"
              >
                {bound === null ? (
                  <p className="text-[15px] text-ink-2">
                    {binding === null
                      ? `Nothing happens when this button is ${pressed}. Pick what it should do from the list.`
                      : `Bound to ${binding}, which this version does not list. Pick what it should do from the list.`}
                  </p>
                ) : (
                  <>
                    <div className="flex flex-col gap-1">
                      <h3 className="text-base font-semibold">{bound.control.title}</h3>
                      {bound.control.help && <p className="text-sm leading-5 text-ink-2">{bound.control.help}</p>}
                    </div>
                    {bound.control.ways.length > 1 && (
                      <Choice
                        label={kind === 'Press' ? 'Each press' : 'Each hold'}
                        options={bound.control.ways.map((way) => ({ id: bindingOf(way, null), label: way.label }))}
                        value={bindingOf(bound.way, null)}
                        disabled={disabled}
                        onChange={(id) => work(bound.control.ways.find((way) => bindingOf(way, null) === id)!)}
                      />
                    )}
                    {bound.way.does && (
                      <p className="text-sm leading-5" data-testid="binding-does">
                        {bound.way.does}
                      </p>
                    )}
                    <Asked bound={bound} named={named} name={title} disabled={disabled} onChange={give} />
                  </>
                )}
                <DialogClose asChild>
                  <Button variant="dark" className="self-end">
                    Done
                  </Button>
                </DialogClose>
              </div>
            </div>
          </DialogContent>
        )}
      </Dialog>
    </div>
  )
}

/** One choice of a list: what it is and, under it, what it is for. */
function Row({
  title,
  help,
  checked,
  disabled,
  onPick,
}: {
  title: string
  help: string
  checked: boolean
  disabled: boolean
  onPick: () => void
}) {
  const row = useRef<HTMLButtonElement>(null)
  // The picker opens on what the button is bound to, however far down the list that is.
  useEffect(() => {
    if (checked) row.current?.scrollIntoView({ block: 'nearest' })
    // eslint-disable-next-line react-hooks/exhaustive-deps -- as the picker opens, not as the choice changes
  }, [])
  return (
    <button
      ref={row}
      type="button"
      role="radio"
      aria-checked={checked}
      disabled={disabled}
      title={help}
      onClick={onPick}
      className={cn(
        'flex cursor-pointer items-start gap-2.5 rounded-sm border px-3 py-2 text-left disabled:cursor-not-allowed disabled:opacity-50',
        checked ? 'border-ink bg-surface' : 'border-transparent hover:bg-surface'
      )}
    >
      <Check className={cn('mt-0.5 size-4 shrink-0', checked ? 'text-ink' : 'invisible')} />
      <span className="flex min-w-0 flex-col gap-0.5">
        <span className="text-[15px] font-semibold">{title}</span>
        {help && <span className="text-[13px] leading-[18px] text-muted">{help}</span>}
      </span>
    </button>
  )
}

/** One of a few, all in sight. */
function Choice({
  label,
  options,
  value,
  disabled,
  onChange,
}: {
  label: string
  options: { id: string; label: string }[]
  value: string
  disabled: boolean
  onChange: (id: string) => void
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-[13px] font-semibold text-muted">{label}</span>
      <div
        role="radiogroup"
        aria-label={label}
        className="grid auto-cols-fr grid-flow-col gap-1 rounded-md bg-card p-1"
      >
        {options.map((option) => (
          <button
            key={option.id}
            type="button"
            role="radio"
            aria-checked={option.id === value}
            disabled={disabled}
            onClick={() => option.id !== value && onChange(option.id)}
            className={cn(
              'h-10 cursor-pointer rounded-[11px] px-2 text-sm disabled:cursor-not-allowed',
              option.id === value ? 'bg-ink font-semibold text-white' : 'hover:bg-surface-2'
            )}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  )
}

/** What the way a control is worked still asks for: whose controller, which arms, the outcome, a number, a profile. */
function Asked({
  bound,
  named,
  name,
  disabled,
  onChange,
}: {
  bound: { way: Way; argument: string | null }
  named: Named
  name: string
  disabled: boolean
  onChange: (argument: string | null) => void
}) {
  const { way, argument } = bound
  switch (way.asks) {
    case 'hand':
      return (
        <Choice
          label={way.verb === 'recenter' ? 'Where this controller points' : 'Which controller'}
          options={HANDS}
          value={argument ?? 'left'}
          disabled={disabled}
          onChange={onChange}
        />
      )
    case 'arms':
      return named.followers > 1 ? (
        <Choice
          label="Which arms"
          options={ARMS}
          value={lockedArms(argument)}
          disabled={disabled}
          onChange={onChange}
        />
      ) : null
    case 'outcome':
      return (
        <Choice
          label="A stopped episode is marked"
          options={OUTCOMES}
          value={argument ?? 'unlabeled'}
          disabled={disabled}
          // Unlabeled is the bare action, which every release reads.
          onChange={(outcome) => onChange(outcome === 'unlabeled' ? null : outcome)}
        />
      )
    case 'factor':
    case 'reach':
      return (
        <label className="flex items-center justify-between gap-3 text-sm">
          <span className="font-semibold text-muted">{way.asks === 'factor' ? 'Multiply by' : 'Reach scale'}</span>
          <NumberField
            label={way.asks === 'factor' ? `${name} scale factor` : `${name} reach scale`}
            className="w-24"
            value={argument === null ? undefined : Number(argument)}
            disabled={disabled}
            onCommit={(value) => onChange(String(value))}
          />
        </label>
      )
    case 'profile':
      return (
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-semibold text-muted">Profile</span>
          <select
            className={selectClass}
            value={argument ?? ''}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
          >
            {argument !== null && !named.profiles.some((profile) => String(profile.id) === argument) && (
              <option value={argument}>Profile {argument} (deleted)</option>
            )}
            {named.profiles.map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.name}
                {profile.unfit === null ? '' : ' (not for this robot)'}
              </option>
            ))}
          </select>
        </label>
      )
    case 'annotation':
      return (
        <label className="flex flex-col gap-1.5">
          <span className="text-[13px] font-semibold text-muted">Annotation</span>
          <select
            className={selectClass}
            value={argument ?? ''}
            disabled={disabled}
            onChange={(event) => onChange(event.target.value)}
          >
            {argument !== null && !named.presets.some((preset) => String(preset.id) === argument) && (
              <option value={argument}>Annotation {argument} (deleted)</option>
            )}
            {named.presets.map((preset) => (
              <option key={preset.id} value={preset.id}>
                {preset.value ? `${preset.key}: ${preset.value}` : preset.key}
              </option>
            ))}
          </select>
        </label>
      )
    default:
      return null
  }
}
