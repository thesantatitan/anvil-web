import type { Tone } from '@/components/ui/Dot'

// A card in the health details, tinted by how its subject is doing, and the word that says it.
export const CARD_TONES: Record<Tone, { frame: string; text: string }> = {
  ok: { frame: 'border-ok-line bg-ok-bg', text: 'text-ok-ink' },
  off: { frame: 'border-line bg-card', text: 'text-muted' },
  warn: { frame: 'border-warn/30 bg-warn-bg', text: 'text-warn' },
  bad: { frame: 'border-bad-line bg-bad-bg', text: 'text-bad-ink' },
  busy: { frame: 'border-line bg-card', text: 'text-accent' },
}

/** A count as a whole number, its thousands grouped. */
export const whole = (count: number) => Math.round(count).toLocaleString('en-US')
