import { describe, expect, it } from 'vitest'

import { chainOf, debugIds, framesOf } from './errors'

describe('framesOf', () => {
  it('reads the frames of a V8 stack and of a Firefox one, outermost first, passing over what is not a frame', () => {
    const v8 = [
      "TypeError: Cannot read properties of undefined (reading 'q')",
      '    at Tile (http://box/assets/index-a1b2.js:12:345)',
      '    at http://box/assets/index-a1b2.js:40:7',
      '    at async Promise.all (index 0)',
    ].join('\n')
    const firefox = ['Tile@http://box/assets/index-a1b2.js:12:345', '@http://box/assets/index-a1b2.js:40:7', ''].join(
      '\n'
    )
    const expected = [
      { function: '?', file: 'http://box/assets/index-a1b2.js', line: 40, column: 7 },
      { function: 'Tile', file: 'http://box/assets/index-a1b2.js', line: 12, column: 345 },
    ]
    expect(framesOf(v8)).toEqual(expected)
    expect(framesOf(firefox)).toEqual(expected)
  })
})

describe('debugIds', () => {
  it('files each debug ID under the script its stack was taken in, not the one that loaded it', () => {
    const stack = [
      'Error',
      '    at http://box/assets/RobotView-c3d4.js:1:20',
      '    at async http://box/assets/index-a1b2.js:9:10',
    ].join('\n')
    const id = 'c0ffee00-0000-4000-8000-000000000000'
    Object.assign(globalThis, { _sentryDebugIds: { [stack]: id } })
    expect(debugIds()).toEqual(new Map([['http://box/assets/RobotView-c3d4.js', id]]))
  })
})

describe('chainOf', () => {
  it('follows an error to its cause and that one to its own, stopping where the chain loops', () => {
    const root = new TypeError('joints is undefined')
    const wrapper = new Error('React recovered', { cause: root })
    root.cause = wrapper
    expect(chainOf(wrapper)).toEqual([wrapper, root])
  })
})
