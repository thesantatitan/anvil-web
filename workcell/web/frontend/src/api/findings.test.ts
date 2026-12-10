import { describe, expect, it } from 'vitest'

import { summarize } from './findings'

const motor = (arm: string, joint: string, detail: string) => ({ subject: `${arm} ${joint}`, detail, arm, joint })

describe('summarize', () => {
  it('counts the motors of each arm a line is about rather than listing them, and names a lone one', () => {
    const notAnvil = 'runs firmware that is not Anvil firmware'
    const findings = [
      ...['left', 'right'].flatMap((arm) =>
        ['joint_1', 'joint_2', 'gripper'].map((joint) => motor(arm, joint, notAnvil))
      ),
      motor('left', 'joint_3', 'did not answer'),
      { subject: 'can1', detail: 'did not answer', arm: null, joint: null },
    ]
    expect(summarize(findings)).toEqual([
      `6 motors on the left and right arms: ${notAnvil}`,
      'left joint_3, can1: did not answer',
    ])
  })
})
