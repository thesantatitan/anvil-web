import { useState } from 'react'

import { call, client, orAskPassword } from '@/api/client'
import { ErrorNote } from '@/components/ErrorNote'
import { PasswordDialog } from '@/components/PasswordDialog'
import { Button } from '@/components/ui/Button'
import { useAction } from '@/lib/useAction'

const recover = (device: string, password: string | null) =>
  call(client.POST('/api/v1/cameras/usb-controller/recover', { body: { device, password } }))

/**
 * Bring it back, for a camera whose USB controller stopped responding: binds the controller again, which takes about a
 * second and no restart, then the camera opens. A computer anvil-web setup set up does it without a password, and has
 * tried already as the cameras opened; any other asks for the password first.
 */
export function BringBackUsbController({ device }: { device: string }) {
  const action = useAction()
  const [asking, setAsking] = useState(false)
  const bringBack = () =>
    action.run('recover', () =>
      orAskPassword(
        () => recover(device, null),
        () => setAsking(true)
      )
    )
  return (
    <div className="flex flex-col items-start gap-1.5">
      <Button variant="danger" size="sm" disabled={action.pending !== null} onClick={() => void bringBack()}>
        {action.pending === null ? 'Bring it back' : 'Bringing it back…'}
      </Button>
      <ErrorNote error={action.error} />
      <PasswordDialog
        open={asking}
        title="Bring the USB controller back"
        description="This computer is not set up to do this by itself, as anvil-web setup sets it up, so it takes your password on the robot’s computer. It is handed to sudo and kept nowhere."
        confirm="Bring it back"
        confirming="Bringing it back…"
        onSubmit={(password) => recover(device, password)}
        onClose={() => setAsking(false)}
      >
        <p>
          The USB controller is set up again, which takes about a second and touches no other camera. Then this camera
          opens, if it is plugged in.
        </p>
      </PasswordDialog>
    </div>
  )
}
