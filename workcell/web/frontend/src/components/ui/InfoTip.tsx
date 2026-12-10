import * as Popover from '@radix-ui/react-popover'
import { Info } from 'lucide-react'
import { useRef, useState, type ReactNode } from 'react'

import { cn } from '@/lib/utils'

// How long a mouse has to get from the dot to the tip it opened before the tip closes.
const REACH_MS = 200

/**
 * The detail a setting's short line leaves out, behind an info dot and `label`, read only by whoever asks for it: shown
 * while a mouse is over the dot or over the tip itself, so its words can be selected, and kept open by a tap or a click,
 * which a touch screen has no hover to do without.
 */
export function InfoTip({ label, children, className }: { label?: string; children: ReactNode; className?: string }) {
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const closing = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const hover = (over: boolean) => {
    clearTimeout(closing.current)
    if (over) setOpen(true)
    else if (!pinned) closing.current = setTimeout(() => setOpen(false), REACH_MS)
  }
  return (
    <Popover.Root
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        setPinned(next)
      }}
    >
      <Popover.Trigger
        className={cn(
          'inline-flex cursor-pointer items-center gap-1 align-middle text-sm font-medium text-muted hover:text-ink',
          className
        )}
        aria-label={label || 'More about this'}
        onPointerEnter={(event) => event.pointerType === 'mouse' && hover(true)}
        onPointerLeave={(event) => event.pointerType === 'mouse' && hover(false)}
        onClick={(event) => {
          // The popover's own toggle would close a tip a hover had opened: a click pins it open, or lets it go.
          event.preventDefault()
          setPinned(!pinned)
          setOpen(!pinned)
        }}
      >
        {label}
        <Info className="size-4" />
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={6}
          // Left where it is, focus keeps moving on with Tab rather than sitting in the tip.
          onOpenAutoFocus={(event) => event.preventDefault()}
          onPointerEnter={(event) => event.pointerType === 'mouse' && hover(true)}
          onPointerLeave={(event) => event.pointerType === 'mouse' && hover(false)}
          className="z-50 max-w-80 rounded-lg border border-line bg-card p-3.5 text-sm leading-5 text-ink-2 shadow-xl select-text"
        >
          {children}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
