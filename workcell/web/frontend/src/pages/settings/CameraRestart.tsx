import { useCallback, type ReactNode } from 'react'

import { call, client } from '@/api/client'
import { useEvents, type StreamEvent } from '@/api/stream'
import { ErrorNote } from '@/components/ErrorNote'
import { Switch } from '@/components/ui/Switch'
import { useAction } from '@/lib/useAction'

import { useLoaded } from '../robot-info/data'

const loadPreferences = () => call(client.GET('/api/v1/preferences'))

/**
 * Whether a RealSense D405 found at USB 2 is restarted once before the cameras open, which most often brings it to USB
 * 3; Restart it on a camera's row does so either way.
 */
export function CameraRestart() {
  return (
    <CameraSwitch preference="restart_usb2_cameras" title="Restart a camera found at USB 2 before it opens">
      A RealSense D405 that falls back to USB 2 stays there and offers only its slower modes. Restarted once, it most
      often comes back at USB 3, about a second later.
    </CameraSwitch>
  )
}

/**
 * Whether a USB controller that stopped responding is set up again before the cameras open, which brings the camera on
 * it back without a restart; Bring it back on the camera's card does so either way.
 */
export function UsbControllerRecovery() {
  return (
    <CameraSwitch
      preference="recover_usb_controllers"
      title="Bring back a USB controller that stopped responding before the cameras open"
    >
      A camera unplugged while it streams can leave the USB controller behind its port not responding, and nothing
      plugged into it shows. Set up again, it is back about a second later, with no restart. A computer anvil-web setup
      has not set up asks for your password instead, from Bring it back on the camera’s card.
    </CameraSwitch>
  )
}

/** A switch for one of the preferences that say what is done to a camera before the cameras open. */
function CameraSwitch({
  preference,
  title,
  children,
}: {
  preference: 'restart_usb2_cameras' | 'recover_usb_controllers'
  title: string
  children: ReactNode
}) {
  const preferences = useLoaded(loadPreferences)
  const action = useAction()
  const on = preferences.value?.[preference] ?? true
  const { reload } = preferences
  // Changed from another page, the preference read here is read again.
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'settings') reload()
      },
      [reload]
    )
  )
  const set = (next: boolean) =>
    action.run(preference, async () => {
      await call(client.PATCH('/api/v1/preferences', { body: { [preference]: next } }))
      reload()
    })

  return (
    <div className="flex flex-col gap-1">
      <div className="flex max-w-180 items-start justify-between gap-6">
        <div className="flex flex-col gap-0.5">
          <span className="text-sm font-semibold">{title}</span>
          <p className="text-[13px] leading-[18px] text-muted">{children}</p>
        </div>
        <Switch
          checked={on}
          disabled={preferences.value === undefined || action.pending !== null}
          onCheckedChange={(next) => void set(next)}
          aria-label={title}
        />
      </div>
      <ErrorNote error={preferences.error ?? action.error} />
    </div>
  )
}
