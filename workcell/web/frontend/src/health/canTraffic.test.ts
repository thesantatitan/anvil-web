import { describe, expect, it } from 'vitest'

import { advance, NO_TRAFFIC, worstOf, type FrameCounts } from './canTraffic'

/** Two motors' counts `s` seconds in at 500 frames a second, the second motor `lost` replies short. */
const counts = (s: number, lost = 0, from = 1000): FrameCounts => ({
  t_ns: 7e12 + s * 1e9,
  sent: [from + s * 500, from + s * 500],
  answered: [from + s * 500, from + s * 500 - lost],
  refused: [0, 0],
})

describe('the CAN traffic', () => {
  it('says each second of the loop’s clock as frames a second, however often the counts are read', () => {
    let traffic = NO_TRAFFIC
    for (const s of [0, 0.5, 1, 1.5, 2.25]) traffic = advance(traffic, counts(s, s > 1 ? 125 : 0))
    expect(traffic.rates).toEqual([
      { sent: [500, 500], answered: [500, 500] },
      { sent: [500, 500], answered: [500, 400] },
    ])
    expect(traffic.counts?.sent).toEqual([2125, 2125])
    expect(worstOf(traffic.rates[1]!, [0, 1])).toEqual({ sent: 500, answered: 400 })
  })

  it('keeps what led up to a loop that stopped, and starts over with a robot that came up again', () => {
    let traffic = NO_TRAFFIC
    for (const s of [0, 1, 2]) traffic = advance(traffic, counts(s))
    expect(advance(traffic, counts(2))).toBe(traffic)
    expect(advance(traffic, counts(9, 0, -4400)).rates).toEqual([])
    expect(advance(traffic, null)).toBe(NO_TRAFFIC)
  })
})
