import { Dot, type Tone } from '@/components/ui/Dot'
import { useHealth } from '@/health/context'

const MEASURES = [
  { label: 'Joint data', key: 'can_good_pct' },
  { label: 'Image data', key: 'frames_good_pct' },
] as const

// A loss this small, percent, is a handful of frames in an episode's hundreds of thousands: nothing an operator acts on.
const NEGLIGIBLE_LOST_PCT = 0.1

type Shares = Record<(typeof MEASURES)[number]['key'], number | null>

function shareText(pct: number | null): string {
  return pct === null ? 'not measured' : `${pct.toFixed(1)}%`
}

/** `lostPct` is the share lost past which it is red, percent; never red until it is known. */
function shareTone(pct: number | null, lostPct: number | undefined): Tone {
  if (pct === null) return 'off'
  if (lostPct !== undefined && pct < 100 - lostPct) return 'bad'
  return pct >= 100 - NEGLIGIBLE_LOST_PCT ? 'ok' : 'warn'
}

/**
 * How much of an episode's joint and image data got through, a dot each: green for all of it but a negligible share,
 * amber for more lost, red past the share lost the `episode_lost_pct` preference allows, grey where it was not
 * measured. Hovering says the numbers. In the sim it is what a healthy robot's episode shows, everything measured
 * through, as the sim stands in for one; the episode's own numbers are untouched.
 */
export function DataHealth({ shares: measured }: { shares: Shares }) {
  const { glance, preferences } = useHealth()
  const sim = glance.sim === true
  const shares: Shares = sim
    ? { can_good_pct: 100, frames_good_pct: measured.frames_good_pct === null ? null : 100 }
    : measured
  const said = MEASURES.map(({ label, key }) => `${label} ${shareText(shares[key])}`).join(' · ')
  return (
    <span role="img" title={said} aria-label={said} className="flex h-4 items-center gap-1">
      {MEASURES.map(({ key }) => (
        <Dot key={key} tone={shareTone(shares[key], preferences?.episode_lost_pct)} className="size-2" />
      ))}
    </span>
  )
}
