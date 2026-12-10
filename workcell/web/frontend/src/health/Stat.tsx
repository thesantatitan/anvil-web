import { Check, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'

import { cn } from '@/lib/utils'

type StatTone = 'plain' | 'ok' | 'warn' | 'bad'

const STAT_TONES: Record<StatTone, { frame: string; value: string }> = {
  plain: { frame: 'bg-surface', value: 'text-ink' },
  ok: { frame: 'bg-surface', value: 'text-ink' },
  warn: { frame: 'bg-warn-bg ring-1 ring-warn/25', value: 'text-warn' },
  bad: { frame: 'bg-bad-bg ring-1 ring-bad-line', value: 'text-bad-ink' },
}

/** One number with what it counts above it and what it is made of below: checked green where it is as it should be,
 * amber or red with a warning sign where it is not. */
export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub: string; tone: StatTone }) {
  return (
    <div className={cn('flex min-w-0 flex-col rounded-sm px-2.5 py-1.5', STAT_TONES[tone].frame)}>
      <span className="truncate text-[10.5px] font-semibold text-muted">{label}</span>
      <span className={cn('flex items-center gap-1 font-mono text-[15px] font-semibold', STAT_TONES[tone].value)}>
        {tone === 'ok' && <Check className="size-3.5 shrink-0 text-ok" />}
        {(tone === 'warn' || tone === 'bad') && <TriangleAlert className="size-3.5 shrink-0" />}
        {value}
      </span>
      <span className="truncate text-[10.5px] text-muted">{sub}</span>
    </div>
  )
}
