import { TriangleAlert } from 'lucide-react'
import { useCallback, useState, type PointerEvent } from 'react'

import { call, client } from '@/api/client'
import { armsOf, canStateLabel, isLive, type Motor } from '@/api/motors'
import { ErrorNote } from '@/components/ErrorNote'
import { Dot, type Tone } from '@/components/ui/Dot'
import { usePoll } from '@/lib/usePoll'
import { cn } from '@/lib/utils'
import { jointLabel, jointShort, type Glance } from '@/pages/control/glance'
import { CanReading } from '@/pages/mode/CanReading'
import { armLabel, type CanLink } from '@/pages/robot-info/data'

import { CARD_TONES, whole } from './cards'
import { Stat } from './Stat'
import { SPANS_KEPT, type CanTraffic, type FrameRates } from './canTraffic'
import { LINK_BAD, LINK_WARN, pctText, WINDOW_TEXT } from './categories'

// How often the kernel's listing of the CAN interfaces is read while the details are open.
const LINKS_PERIOD_MS = 1000
// The chart's drawing, in its own units: a slot per second kept, a bar in each, sent above the middle and answered below.
const SLOT = 5
const BAR = 3
const CHART_WIDTH = SPANS_KEPT * SLOT
const CHART_HEIGHT = 64

/** Every CAN interface the box has, as the kernel has it, read again each second; `undefined` before the first read. */
function useCanLinks(): { links: CanLink[] | undefined; error: unknown } {
  const [read, setRead] = useState<{ links: CanLink[] | undefined; error: unknown }>({ links: undefined, error: null })
  const poll = useCallback(() => {
    call(client.GET('/api/v1/hardware/can')).then(
      (links) => setRead({ links, error: null }),
      (error: unknown) => setRead((last) => ({ ...last, error }))
    )
  }, [])
  usePoll(poll, LINKS_PERIOD_MS)
  return read
}

/** How a link stands, in a word: red gone, down under an arm or off the bus, amber erroring, green up, gray down. */
function standingOf(link: CanLink): { tone: Tone; text: string } {
  if (link.present === false) return { tone: 'bad', text: 'unplugged' }
  if (link.replugged === true) return { tone: 'bad', text: 'replugged' }
  if (link.up === null) return { tone: 'off', text: 'not found' }
  if (!link.up) return { tone: link.arm === null ? 'off' : 'bad', text: 'down' }
  if (link.state !== null && LINK_BAD.has(link.state)) return { tone: 'bad', text: canStateLabel(link.state) }
  if (link.state !== null && LINK_WARN.has(link.state)) return { tone: 'warn', text: canStateLabel(link.state) }
  return { tone: 'ok', text: link.state === null ? 'up' : canStateLabel(link.state) }
}

/** What a link is, as far as the kernel says: what its adapter is plugged into and its bitrate. */
function kindOf(link: CanLink): string {
  const adapter = link.bus === 'usb' ? 'USB adapter' : link.bus === 'pci' ? 'PCIe card' : link.bus
  const bitrate = link.bitrate === null ? null : `${link.bitrate / 1e6} Mbit/s`
  return [adapter, bitrate].filter((part) => part !== null).join(' · ')
}

/**
 * The CAN details: each arm's interface with the frames its motors are sent and answer, as they count up and as a
 * minute of frames a second; every other interface the box has, small; and the counts of the whole.
 */
export function CanDetails({
  glance,
  canDrops,
  lostPct,
}: {
  glance: Glance
  canDrops: number | null
  lostPct: number | undefined
}) {
  const { links, error } = useCanLinks()
  const { robot, canTraffic, motors, saved } = glance
  const sim = robot?.sim === true
  if (links === undefined) return error === null ? <CanReading /> : <ErrorNote error={error} />
  const arms = armsOf(motors)
  // The sim's arms are on no interface, whatever their buses are named.
  const driven = sim
    ? []
    : links.filter((link) => link.arm !== null).sort((a, b) => arms.indexOf(a.arm ?? '') - arms.indexOf(b.arm ?? ''))
  // A bus the box has no interface for is no interface to list.
  const others = links.filter((link) => !driven.includes(link) && link.up !== null)
  const refused = canTraffic.counts?.refused.reduce((sum, count) => sum + count, 0)
  const card = glance.canCard
  const aliased = glance.hardware.report?.aliased ?? []
  const answeredPct = glance.shares?.can_good_pct ?? null
  const lossy = answeredPct !== null && lostPct !== undefined && answeredPct < 100 - lostPct
  return (
    <>
      <ErrorNote error={error} />
      <p className="text-sm text-muted">
        {sim
          ? 'The sim has no CAN interfaces: the arms answer the loop directly.'
          : driven.length === 0
            ? 'No interface carries an arm while the robot is inactive.'
            : `Every tick, each motor is sent one frame (TX) and answers with one (RX): ${robot?.rate_hz ?? '—'} a second each way, per motor.`}
      </p>
      {driven.length > 0 && (
        <div className={cn('grid gap-3', driven.length > 1 && 'lg:grid-cols-2')}>
          {driven.map((link) => (
            <DrivenLink
              key={link.interface}
              link={link}
              label={armLabel(saved, link.arm ?? '')}
              motors={motors.filter((motor) => motor.arm === link.arm)}
              traffic={canTraffic}
              rateHz={isLive(robot) ? (robot?.rate_hz ?? null) : null}
              lostPct={lostPct}
              stopped={robot?.phase === 'failed'}
            />
          ))}
        </div>
      )}
      {others.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold text-muted">
            {driven.length > 0 ? 'Not in use' : 'Interfaces on this computer'}
          </span>
          {others.map((link) => {
            const standing = standingOf(link)
            return (
              <span
                key={link.interface}
                title={[kindOf(link), `tx ${link.tx_packets ?? '—'} · rx ${link.rx_packets ?? '—'} packets`].join(
                  ' · '
                )}
                className="flex items-center gap-1.5 rounded-full border border-line px-2.5 py-1 font-mono text-xs"
              >
                <Dot tone={standing.tone} className="size-2" />
                {link.interface}
                <span className="text-muted">{standing.tone === 'ok' ? 'up' : standing.text}</span>
              </span>
            )
          })}
        </div>
      )}
      {!sim && links.length === 0 && <p className="text-sm text-muted">This computer has no CAN interface.</p>}
      {(driven.length > 0 || card) && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {driven.length > 0 && (
            <>
              <Stat
                label="Motor messages received"
                value={answeredPct === null ? '—' : `${answeredPct.toFixed(1)}%`}
                sub={
                  answeredPct === null
                    ? pctText(glance.shares, answeredPct)
                    : WINDOW_TEXT[glance.shares?.window ?? 'episode']
                }
                tone={answeredPct === null ? 'plain' : lossy ? 'bad' : 'ok'}
              />
              <Stat
                label="Dropped by the kernel"
                value={canDrops === null ? '—' : whole(canDrops)}
                sub="frames since Activate"
                tone={canDrops === null ? 'plain' : canDrops > 0 ? 'warn' : 'ok'}
              />
              <Stat
                label="Refused by a full send queue"
                value={refused === undefined ? '—' : whole(refused)}
                sub="frames since Activate"
                tone={refused === undefined ? 'plain' : refused > 0 ? 'warn' : 'ok'}
              />
            </>
          )}
          {card && (
            <Stat
              label="PCIe CAN card"
              value={card.lost === null ? 'Answering' : 'Lost'}
              sub={card.address}
              tone={card.lost === null ? 'ok' : 'bad'}
            />
          )}
          {aliased.length > 0 && (
            <Stat label="Interfaces standing in" value={aliased.length} sub={aliased.join(', ')} tone="plain" />
          )}
        </div>
      )}
    </>
  )
}

/** One arm's interface: how it stands, what its motors are sent and answer with a minute of both, and beside them how
 * its controller and the kernel's counts say the link itself is doing. */
function DrivenLink({
  link,
  label,
  motors,
  traffic,
  rateHz,
  lostPct,
  stopped,
}: {
  link: CanLink
  label: string
  motors: Motor[]
  traffic: CanTraffic
  /** The loop's rate while it runs, `null` while it does not: nothing is expected of a loop that stopped. */
  rateHz: number | null
  lostPct: number | undefined
  stopped: boolean
}) {
  const standing = standingOf(link)
  const sum = (byActuator: number[]) => motors.reduce((total, motor) => total + (byActuator[motor.actuator] ?? 0), 0)
  const seconds = traffic.rates.map((rates) => ({ sent: sum(rates.sent), answered: sum(rates.answered) }))
  const latest = stopped ? undefined : seconds.at(-1)
  const expected = rateHz === null ? null : motors.length * rateHz
  // Under this share of what it should be, a second or a motor is short, by the bar the header's tile is judged by.
  const kept = lostPct === undefined ? null : 1 - lostPct / 100
  const floor = expected === null || kept === null ? null : expected * kept
  // A link its controller calls healthy still fails its arm while the motors on it go unanswered now.
  const short = latest !== undefined && floor !== null && (latest.sent < floor || latest.answered < floor)
  const overall = standing.tone !== 'bad' && short ? { tone: 'bad' as const, text: 'frames short' } : standing
  return (
    <section
      aria-label={`${label}: ${overall.text}`}
      className={cn('flex min-w-0 flex-col gap-3 rounded-md border p-3.5', CARD_TONES[overall.tone].frame)}
    >
      <header className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col">
          <span className="truncate text-[15px] font-semibold">{label}</span>
          <span className="truncate text-xs text-muted">
            <span className="font-mono">{link.interface}</span>
            {kindOf(link) && ` · ${kindOf(link)}`}
          </span>
        </div>
        <span className={cn('shrink-0 text-xs font-semibold', CARD_TONES[overall.tone].text)}>{overall.text}</span>
      </header>
      <div className="grid gap-x-4 gap-y-3 sm:grid-cols-[minmax(0,1fr)_12rem]">
        <div className="flex min-w-0 flex-col gap-2.5">
          <div className="grid grid-cols-2 gap-3">
            <Flow label="TX" what="sent" perS={latest?.sent} count={traffic.counts && sum(traffic.counts.sent)} />
            <Flow
              label="RX"
              what="answered"
              perS={latest?.answered}
              count={traffic.counts && sum(traffic.counts.answered)}
            />
          </div>
          <TrafficChart seconds={seconds} expected={expected} floor={floor} stopped={stopped} />
          <MotorAnswers label={label} motors={motors} rates={stopped ? undefined : traffic.rates.at(-1)} kept={kept} />
        </div>
        <div className="flex min-w-0 flex-col gap-2 sm:border-l sm:border-line sm:pl-3.5">
          <StateLadder link={link} />
          <ErrorCounters tx={link.tx_error_counter} rx={link.rx_error_counter} />
          <div className="flex flex-col gap-0.5">
            <Counted label="Error frames" tx={link.tx_errors} rx={link.rx_errors} />
            <Counted label="Dropped frames" tx={link.tx_dropped} rx={link.rx_dropped} />
          </div>
        </div>
      </div>
    </section>
  )
}

/** One way of the traffic: its frames a second over the last second, and its count since the robot came up. */
function Flow({
  label,
  what,
  perS,
  count,
}: {
  label: string
  what: string
  perS: number | undefined
  count: number | null
}) {
  return (
    <div className="flex min-w-0 flex-col">
      <span className="text-[11px] font-semibold text-muted">
        {label} <span className="font-normal">· {what}</span>
      </span>
      <span className="font-mono text-[22px] leading-7 font-semibold">
        {perS === undefined ? '—' : whole(perS)}
        <span className="ml-1 text-xs font-normal text-muted">/s</span>
      </span>
      <span className="truncate font-mono text-xs text-muted">{count === null ? '—' : `${whole(count)} frames`}</span>
    </div>
  )
}

/**
 * A minute of an arm's traffic, a bar a second: the frames sent above the middle and the frames answered below it,
 * each green at the rate the loop should keep and red short of it, between the two lines that rate draws. A second
 * under the pointer says its numbers below, where otherwise the minute is summed up in words.
 */
function TrafficChart({
  seconds,
  expected,
  floor,
  stopped,
}: {
  seconds: { sent: number; answered: number }[]
  expected: number | null
  floor: number | null
  stopped: boolean
}) {
  const [pointed, setPointed] = useState<number | null>(null)
  const middle = CHART_HEIGHT / 2
  // Room above the rate the loop should keep, so its two lines stand clear of the chart's edges.
  const top = Math.max((expected ?? 0) * 1.15, ...seconds.flatMap((second) => [second.sent, second.answered]), 1)
  const tall = (perS: number) => (perS / top) * (middle - 3)
  // The newest second sits at the right edge, whatever is kept so far.
  const first = SPANS_KEPT - seconds.length
  const fill = (perS: number) => (floor === null ? 'fill-faint' : perS < floor ? 'fill-bad' : 'fill-ok/55')
  const short = floor === null ? 0 : seconds.filter((second) => second.sent < floor || second.answered < floor).length
  const at = pointed === null ? undefined : seconds[pointed]
  const point = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const slot = Math.floor(((event.clientX - box.left) / box.width) * SPANS_KEPT) - first
    setPointed(slot >= 0 && slot < seconds.length ? slot : null)
  }
  const summary =
    seconds.length === 0
      ? 'Counting the first second'
      : stopped
        ? 'The loop stopped: the minute before it'
        : expected === null || floor === null
          ? 'Frames a second'
          : short === 0
            ? `On rate: ${whole(expected)} /s each way`
            : `${short} of ${seconds.length} s under ${whole(expected)} /s`
  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-stretch gap-2">
        <div className="flex flex-col justify-between py-1 text-[10px] font-semibold text-subtle">
          <span>TX</span>
          <span>RX</span>
        </div>
        <svg
          viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`Frames a second over the last minute. ${summary}.`}
          className="h-16 min-w-0 flex-1 touch-none rounded-xs bg-card"
          onPointerMove={point}
          onPointerDown={point}
          onPointerLeave={() => setPointed(null)}
        >
          {pointed !== null && (
            <rect x={(first + pointed) * SLOT} y={0} width={SLOT} height={CHART_HEIGHT} className="fill-line-strong" />
          )}
          {expected !== null &&
            [-1, 1].map((side) => (
              <line
                key={side}
                x1={0}
                x2={CHART_WIDTH}
                y1={middle + side * (tall(expected) + 1)}
                y2={middle + side * (tall(expected) + 1)}
                vectorEffect="non-scaling-stroke"
                className="stroke-line-strong"
              />
            ))}
          {seconds.map((second, index) => (
            // Keyed by its slot: each second moves one slot left as the next comes in.
            <g key={index}>
              <rect
                x={(first + index) * SLOT + 1}
                y={middle - 1 - tall(second.sent)}
                width={BAR}
                height={tall(second.sent)}
                className={fill(second.sent)}
              />
              <rect
                x={(first + index) * SLOT + 1}
                y={middle + 1}
                width={BAR}
                height={tall(second.answered)}
                className={fill(second.answered)}
              />
            </g>
          ))}
        </svg>
      </div>
      <div className="flex h-4 items-center justify-between gap-2 pl-6 text-[11px] whitespace-nowrap text-muted">
        {at === undefined ? (
          <>
            <span>1 min ago</span>
            <span className={cn('flex items-center gap-1', short > 0 && !stopped && 'font-semibold text-bad-ink')}>
              {short > 0 && !stopped && <TriangleAlert className="size-3 shrink-0" />}
              {summary}
            </span>
            <span>now</span>
          </>
        ) : (
          <span className="w-full text-center text-ink tabular-nums">
            {seconds.length - (pointed ?? 0)} s ago · TX {whole(at.sent)} · RX {whole(at.answered)} /s
          </span>
        )}
      </div>
    </div>
  )
}

/** Each motor of an arm by how much of what it was sent over the last second it answered: named alone while it
 * answers, red with its share where it falls short. */
function MotorAnswers({
  label,
  motors,
  rates,
  kept,
}: {
  label: string
  motors: Motor[]
  rates: FrameRates | undefined
  kept: number | null
}) {
  return (
    <div className="flex items-center gap-1">
      {motors.map((motor) => {
        const sent = rates?.sent[motor.actuator]
        const answered = rates?.answered[motor.actuator]
        const share = sent === undefined || answered === undefined || sent <= 0 ? null : answered / sent
        const lossy = share !== null && kept !== null && share < kept
        const said =
          share === null || sent === undefined || answered === undefined
            ? 'no frames counted'
            : `answered ${whole(answered)} of ${whole(sent)} frames over the last second`
        return (
          <span
            key={motor.actuator}
            title={`${label} ${jointLabel(motor.joint)}: ${said}`}
            aria-label={`${label} ${jointLabel(motor.joint)}: ${said}`}
            className={cn(
              'flex h-6 items-center justify-center gap-1 rounded-[7px] text-[11px] font-semibold',
              lossy ? 'px-1.5' : 'min-w-0 flex-1',
              share === null ? 'bg-card text-muted' : lossy ? 'bg-bad text-white' : 'bg-card text-ok-ink'
            )}
          >
            {jointShort(motor.joint)}
            {lossy && <span className="font-mono font-normal">{Math.floor(share * 100)}%</span>}
          </span>
        )
      })}
    </div>
  )
}

// The states a CAN controller steps through as its error counters climb, the healthy one first, and how the one it
// is in now is drawn.
const LADDER = [
  { state: 'ERROR-ACTIVE', label: 'Healthy', now: 'bg-[#e9f5ee] text-ok-ink' },
  { state: 'ERROR-WARNING', label: 'Warning', now: 'bg-warn-dot/30 text-warn' },
  { state: 'ERROR-PASSIVE', label: 'Passive', now: 'bg-bad text-white' },
  { state: 'BUS-OFF', label: 'Bus-off', now: 'bg-bad text-white' },
]

const HEADING = 'text-[10.5px] font-semibold text-muted'

/**
 * Where a link's controller stands on its way from healthy down to off the bus, the step it is on lit, and beside
 * each step past healthy how many times it has been there since the link came up: a link healthy now that has been to
 * warning and back says so.
 */
function StateLadder({ link }: { link: CanLink }) {
  const entered = [null, link.entered_warning, link.entered_passive, link.entered_bus_off]
  return (
    <div className="flex flex-col gap-1">
      <span className={HEADING}>Controller state</span>
      <ol className="flex flex-col gap-0.5">
        {LADDER.map((step, index) => {
          const times = entered[index] ?? 0
          const now = link.up === true && link.state === step.state
          return (
            <li
              key={step.state}
              aria-current={now ? 'step' : undefined}
              className={cn(
                'flex h-4.5 items-center justify-between gap-2 rounded-[6px] px-2 text-[11px]',
                now ? cn('font-semibold', step.now) : 'bg-card text-muted'
              )}
            >
              <span className="flex items-center gap-1.5">
                <span className={cn('size-1.5 rounded-full', now ? 'bg-current' : 'bg-faint')} />
                {step.label}
              </span>
              <span className={cn(!now && times > 0 && 'font-semibold text-warn')}>
                {[now ? 'now' : null, times > 0 ? `${times}×${now ? '' : ' before'}` : null]
                  .filter((part) => part !== null)
                  .join(' · ')}
              </span>
            </li>
          )
        })}
      </ol>
    </div>
  )
}

// A CAN controller's error counters: it warns from this count, goes error-passive from the next, and takes itself off
// the bus at the last.
const COUNTER_WARNING = 96
const COUNTER_PASSIVE = 128
const COUNTER_BUS_OFF = 256

/** A link's transmit and receive error counters, each a meter toward bus-off: green under the warning level, amber
 * from it, red from error-passive. An adapter whose driver states none says so. */
function ErrorCounters({ tx, rx }: { tx: number | null; rx: number | null }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className={cn('flex justify-between', HEADING)}>
        Error counters <span className="font-normal">bus-off at {COUNTER_BUS_OFF}</span>
      </span>
      {tx === null && rx === null ? (
        <span className="text-[11px] leading-4.5 text-muted">Not reported by this adapter</span>
      ) : (
        (
          [
            ['TX', tx ?? 0],
            ['RX', rx ?? 0],
          ] as const
        ).map(([way, count]) => {
          const level = count >= COUNTER_PASSIVE ? 'bad' : count >= COUNTER_WARNING ? 'warn' : 'ok'
          return (
            <span key={way} className="flex h-4.5 items-center gap-1.5">
              <span className="w-4 text-[10px] font-semibold text-subtle">{way}</span>
              <span className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-card">
                <span
                  style={{ width: `${(100 * Math.min(count, COUNTER_BUS_OFF)) / COUNTER_BUS_OFF}%` }}
                  className={cn(
                    'block h-full rounded-full',
                    { ok: 'bg-ok', warn: 'bg-warn-dot', bad: 'bg-bad' }[level]
                  )}
                />
              </span>
              <span
                className={cn(
                  'w-7 text-right font-mono text-[11px] font-semibold',
                  { ok: 'text-ink', warn: 'text-warn', bad: 'text-bad-ink' }[level]
                )}
              >
                {count}
              </span>
            </span>
          )
        })
      )}
    </div>
  )
}

/** One of the kernel's counts of a link, sent and received: quiet at none, amber at any, a dash where its driver
 * states none. */
function Counted({ label, tx, rx }: { label: string; tx: number | null; rx: number | null }) {
  return (
    <div className="flex items-center justify-between gap-2 text-[11px]">
      <span className="truncate text-muted">{label}</span>
      <span className="flex shrink-0 gap-1 font-mono">
        {(
          [
            ['tx', tx],
            ['rx', rx],
          ] as const
        ).map(([way, count]) => (
          <span
            key={way}
            className={cn(
              'rounded-[5px] px-1',
              (count ?? 0) > 0 ? 'bg-warn-dot/30 font-semibold text-warn' : 'bg-card text-muted'
            )}
          >
            {way} {count === null ? '—' : whole(count)}
          </span>
        ))}
      </span>
    </div>
  )
}
