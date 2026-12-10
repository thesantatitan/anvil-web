import { useState } from 'react'

import { recoverCanCard } from '@/api/canCard'
import { PasswordDialog } from '@/components/PasswordDialog'
import { Button } from '@/components/ui/Button'

/**
 * Recover, for a CAN card off the PCIe bus: says what it does, then brings the card back without a reboot. A computer
 * anvil-web setup set up does it without a password; any other asks for it.
 */
export function RecoverCanCard() {
  const [asking, setAsking] = useState(false)
  return (
    <>
      <Button variant="danger" size="sm" onClick={() => setAsking(true)}>
        Recover
      </Button>
      <PasswordDialog
        open={asking}
        title="Recover CAN communication"
        description="This computer is not set up to do this by itself, as anvil-web setup sets it up, so it takes your password on the robot’s computer. It is handed to sudo and kept nowhere."
        asksPassword={false}
        confirm="Recover"
        confirming="Recovering…"
        onSubmit={recoverCanCard}
        onClose={() => setAsking(false)}
      >
        <p>
          Any recording is saved and stopped. The arms can’t be reached until CAN is back, so Recover leaves them as
          they are. The robot’s computer sleeps for about 10 seconds, and everything on it pauses, cameras included.
          This page reconnects when it wakes; then press Activate.
        </p>
      </PasswordDialog>
    </>
  )
}
