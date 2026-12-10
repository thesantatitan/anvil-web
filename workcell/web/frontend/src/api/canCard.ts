import { call, client } from './client'
import { robotWhen } from './teleop'

// A stop the lost card cuts short fails the robot, and the Deactivate after that one brings it down.
const DEACTIVATIONS = 2

/**
 * The PCIe CAN card brought back from off the bus: the robot deactivated where the arms stand, since the card it would
 * dehome through is gone, then the robot's computer suspended for about ten seconds, which cuts the card's power.
 * `password` is the user's on the robot's computer, for sudo, `null` to do it without one, which a computer anvil-web
 * setup set up does.
 */
export async function recoverCanCard(password: string | null): Promise<void> {
  for (let tried = 0; tried < DEACTIVATIONS; tried++) {
    if ((await call(client.GET('/api/v1/robot'))).phase === 'down') break
    await call(client.DELETE('/api/v1/robot', { body: { dehome: false } }))
    await robotWhen((robot) => robot.phase === 'down' || robot.phase === 'failed', 'deactivating')
  }
  await call(client.POST('/api/v1/system/can-card/recover', { body: { password } }))
}
