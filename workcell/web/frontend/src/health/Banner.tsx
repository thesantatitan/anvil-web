import { ChevronRight, TriangleAlert } from 'lucide-react'

import { CARD_LOST, raisedOn } from './categories'
import { useHealth } from './context'
import { RecoverCanCard } from './RecoverCanCard'

/**
 * What stopped the robot or leaves it undrivable, across the command center: one banner however many there are, the
 * worst in full and the rest in a line under it. Tapped, it opens the details that explain it; a CAN card off the bus
 * has Recover in their place, its details having nothing to add. Everything else off-nominal is said by its tile or in
 * the bell, never here.
 */
export function Banner() {
  const { categories, open } = useHealth()
  const [worst, ...rest] = raisedOn(categories, 'banner')
  if (worst === undefined) return null
  const { problem } = worst
  const cardLost = problem.key === CARD_LOST
  const said = (
    <>
      <TriangleAlert className="mt-0.5 size-5 shrink-0" />
      <span className="flex min-w-0 flex-1 flex-col gap-0.5 text-sm">
        <span className="font-semibold">{problem.text}</span>
        {problem.detail && <span className="line-clamp-2">{problem.detail}</span>}
        {rest.length > 0 && (
          <span className="truncate text-ink-2">Also: {rest.map((other) => other.problem.text).join(' · ')}</span>
        )}
      </span>
    </>
  )
  return (
    <div
      role="alert"
      data-testid="banner"
      className="flex shrink-0 items-center rounded-lg border border-bad-line bg-bad-bg text-bad-ink"
    >
      {cardLost ? (
        <div className="flex min-w-0 flex-1 items-start gap-3 px-5 py-3">{said}</div>
      ) : (
        <button
          type="button"
          onClick={() => open(worst.category)}
          className="flex min-w-0 flex-1 cursor-pointer items-start gap-3 px-5 py-3 text-left"
        >
          {said}
          <span className="flex shrink-0 items-center gap-0.5 self-center text-sm font-medium">
            Details
            <ChevronRight className="size-4" />
          </span>
        </button>
      )}
      {cardLost && (
        <span className="shrink-0 pr-5">
          <RecoverCanCard />
        </span>
      )}
    </div>
  )
}
