import * as DropdownMenu from '@radix-ui/react-dropdown-menu'
import { Check, ChevronDown, CircleCheck, CircleDashed, CircleX, Pencil, type LucideIcon } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { call, client, type Schemas } from '@/api/client'
import { episodeLabel } from '@/api/teleop'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Spinner } from '@/components/ui/Spinner'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'

const OUTCOMES: Record<Schemas['Outcome'], { label: string; tone: string; Icon: LucideIcon }> = {
  success: { label: 'Success', tone: 'bg-[#e7f4ec] text-ok-ink', Icon: CircleCheck },
  failure: { label: 'Failure', tone: 'bg-[#fde7e5] text-bad-ink', Icon: CircleX },
  unlabeled: { label: 'Unlabeled', tone: 'bg-surface text-muted', Icon: CircleDashed },
}

/**
 * How a finished episode went, and the menu that relabels it, written into its file; its note is kept. An episode
 * never stopped has no outcome to change and shows none.
 */
export function EpisodeOutcome({ episode, onChanged }: { episode: Schemas['Episode']; onChanged: () => void }) {
  if (episode.outcome === null) return null
  const shown = OUTCOMES[episode.outcome]
  return (
    <OutcomeMenu episode={episode} onChanged={onChanged}>
      {(pending) => (
        <button
          type="button"
          aria-label={`Outcome of episode ${episodeLabel(episode.index)}: ${shown.label}`}
          title={episode.note ?? 'Change how it went'}
          className={cn(
            'flex cursor-pointer items-center gap-1 rounded-[7px] px-[7px] py-px text-xs font-semibold',
            shown.tone
          )}
        >
          {shown.label}
          {pending ? <Spinner className="size-3" /> : <ChevronDown className="size-3" />}
        </button>
      )}
    </OutcomeMenu>
  )
}

/**
 * How a finished episode went, as Inspect heads it: large, with the note saying why, and the menus that write the note
 * and relabel it, both into its file.
 */
export function OutcomeBanner({ episode, onChanged }: { episode: Schemas['Episode']; onChanged: () => void }) {
  const [draft, setDraft] = useState<string | null>(null)
  const save = useAction()
  if (episode.outcome === null) return null
  const { label, tone, Icon } = OUTCOMES[episode.outcome]
  const outcome = episode.outcome
  const write = () => {
    const note = (draft ?? '').trim()
    void save
      .run('note', () =>
        call(
          client.PUT('/api/v1/episodes/{session}/{index}/outcome', {
            params: { path: { session: episode.session, index: episode.index } },
            body: { outcome, note: note === '' ? null : note },
          })
        )
      )
      .then((done) => {
        if (!done) return
        setDraft(null)
        onChanged()
      })
  }
  return (
    <div
      className={cn('flex flex-wrap items-center gap-3 rounded-lg px-4 py-3', tone)}
      data-testid="episode-outcome"
      aria-label={`Outcome: ${label}`}
    >
      <Icon className="size-6 shrink-0" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="text-lg font-semibold">{label}</span>
        {draft === null ? (
          <span className="text-sm text-ink-2">
            {episode.note ??
              (episode.relabeled
                ? 'Relabeled since it was stopped.'
                : episode.outcome === 'unlabeled'
                  ? 'Not marked Success or Failure.'
                  : 'Marked when it was stopped.')}
          </span>
        ) : (
          <input
            aria-label="Note"
            placeholder="Why it went as it did"
            autoFocus
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') write()
              if (event.key === 'Escape') setDraft(null)
            }}
            className="mt-1 h-11 min-w-0 rounded-sm border border-line-strong bg-card px-3 text-[15px] text-ink outline-none placeholder:text-subtle focus:border-ink"
          />
        )}
      </span>
      {draft === null ? (
        <Button size="sm" onClick={() => setDraft(episode.note ?? '')}>
          <Pencil />
          {episode.note === null ? 'Add note' : 'Edit note'}
        </Button>
      ) : (
        <>
          <Button size="sm" variant="quiet" onClick={() => setDraft(null)}>
            Cancel
          </Button>
          <Button size="sm" variant="primary" disabled={save.pending !== null} onClick={write}>
            {save.pending !== null && <Spinner />}
            Save
          </Button>
        </>
      )}
      <OutcomeMenu episode={episode} onChanged={onChanged}>
        {(pending) => (
          <Button size="sm" aria-label={`Change the outcome of episode ${episodeLabel(episode.index)}`}>
            {pending ? <Spinner /> : <ChevronDown />}
            Change
          </Button>
        )}
      </OutcomeMenu>
      <ErrorNote error={save.error} className="w-full" />
    </div>
  )
}

/** How a finished episode went at a glance, for a row that opens Inspect when tapped and so holds no menu. */
export function OutcomeMark({ outcome }: { outcome: Schemas['Outcome'] | null }) {
  if (outcome === null) return null
  const { label, tone, Icon } = OUTCOMES[outcome]
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cn('flex size-6 shrink-0 items-center justify-center rounded-[7px]', tone)}
    >
      <Icon className="size-4" />
    </span>
  )
}

/** The menu relabeling `episode`, opened by the element `children` makes of whether a relabel is under way. */
function OutcomeMenu({
  episode,
  onChanged,
  children,
}: {
  episode: Schemas['Episode']
  onChanged: () => void
  children: (pending: boolean) => ReactNode
}) {
  const relabel = useAction()
  return (
    <>
      <DropdownMenu.Root modal={false}>
        <DropdownMenu.Trigger asChild>{children(relabel.pending !== null)}</DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content
            align="start"
            sideOffset={6}
            className="z-50 flex w-44 flex-col rounded-lg border border-line bg-card p-1.5 shadow-xl"
          >
            <DropdownMenu.RadioGroup
              value={episode.outcome ?? undefined}
              onValueChange={(outcome) =>
                void relabel
                  .run('relabel', () =>
                    call(
                      client.PUT('/api/v1/episodes/{session}/{index}/outcome', {
                        params: { path: { session: episode.session, index: episode.index } },
                        body: { outcome: outcome as Schemas['Outcome'], note: episode.note },
                      })
                    )
                  )
                  .then((done) => done && onChanged())
              }
            >
              {(Object.keys(OUTCOMES) as Schemas['Outcome'][]).map((outcome) => (
                <DropdownMenu.RadioItem
                  key={outcome}
                  value={outcome}
                  className="flex h-10 cursor-pointer items-center gap-2 rounded-sm px-3 text-sm outline-none data-highlighted:bg-surface"
                >
                  <span className="flex-1">{OUTCOMES[outcome].label}</span>
                  <DropdownMenu.ItemIndicator>
                    <Check className="size-4" />
                  </DropdownMenu.ItemIndicator>
                </DropdownMenu.RadioItem>
              ))}
            </DropdownMenu.RadioGroup>
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
      <ErrorNote error={relabel.error} className="w-full" />
    </>
  )
}
