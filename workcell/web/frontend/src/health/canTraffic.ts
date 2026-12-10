import type { Latest } from '@/api/stream'

// The span the frames are counted over to say a rate, and how many of them are kept for the details to draw.
const SPAN_NS = 1e9
export const SPANS_KEPT = 60

/** The frames the loop sent each actuator's drive and had answered and refused, since the robot came up, as of the hw
 * stamp `t_ns`. */
export interface FrameCounts {
  t_ns: number
  sent: number[]
  answered: number[]
  refused: number[]
}

/** Frames a second by actuator, over one span of the loop's counts. */
export interface FrameRates {
  sent: number[]
  answered: number[]
}

/**
 * The CAN traffic the loop counts, as the `state` topic brings it: the newest `counts`, `null` while there is none to
 * read, the robot down or in the sim; and each finished span's `rates`, a second long or just over, oldest first.
 * `since` is where the span being counted began.
 */
export interface CanTraffic {
  counts: FrameCounts | null
  since: FrameCounts | null
  rates: FrameRates[]
}

export const NO_TRAFFIC: CanTraffic = { counts: null, since: null, rates: [] }

/** The loop's frame counts in a `state` message, `null` for none or one with no hw stamp. */
export function countsOf(message: Latest<'state'> | undefined): FrameCounts | null {
  if (message === undefined || message.t_ns === null) return null
  const { frames_sent: sent, frames_answered: answered, frames_refused: refused } = message.data
  return { t_ns: message.t_ns, sent, answered, refused }
}

/**
 * `traffic` with `counts` read after it: a span closed into its rates once a second of the loop's own clock has gone
 * by. Counts that went back, or of other actuators, are another robot's: the robot came up again, and its traffic
 * starts over. Counts no newer than the last change nothing, so a loop stopped on a fault keeps what led up to it.
 */
export function advance(traffic: CanTraffic, counts: FrameCounts | null): CanTraffic {
  if (counts === null) return NO_TRAFFIC
  const { since } = traffic
  const restarted =
    since === null ||
    counts.sent.length !== since.sent.length ||
    counts.t_ns < since.t_ns ||
    counts.sent.some((sent, actuator) => sent < since.sent[actuator]!)
  if (restarted) return { counts, since: counts, rates: [] }
  if (counts.t_ns === traffic.counts?.t_ns) return traffic
  const span_ns = counts.t_ns - since.t_ns
  if (span_ns < SPAN_NS) return { ...traffic, counts }
  const perS = (now: number[], then: number[]) =>
    now.map((count, actuator) => ((count - then[actuator]!) * 1e9) / span_ns)
  const rates = { sent: perS(counts.sent, since.sent), answered: perS(counts.answered, since.answered) }
  return { counts, since: counts, rates: [...traffic.rates, rates].slice(-SPANS_KEPT) }
}

/** The frames a second sent to and answered by the motor that answered the fewest of `actuators` over a span: every
 * motor's rates while they all answer, and the worst off where one does not. `null` of no actuators. */
export function worstOf(rates: FrameRates, actuators: number[]): { sent: number; answered: number } | null {
  const worst = [...actuators].sort(
    (a, b) => rates.answered[a]! - rates.answered[b]! || rates.sent[a]! - rates.sent[b]!
  )[0]
  return worst === undefined ? null : { sent: rates.sent[worst]!, answered: rates.answered[worst]! }
}
