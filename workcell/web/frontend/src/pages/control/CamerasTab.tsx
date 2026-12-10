import { Settings } from 'lucide-react'
import { Link } from 'react-router'

import type { CameraConfig } from '@/api/workcell'
import { Serial } from '@/components/Serial'
import { buttonVariants } from '@/components/ui/Button'
import { cn } from '@/lib/utils'

import { CameraStage } from './CameraStage'
import { shownCameras, type Glance } from './glance'

/**
 * Cameras, whatever drives the robot: every camera big, and beside them each one as the workcell sets it up and as it
 * streams now, with the way to its settings. In full screen, the cameras alone.
 */
export function CamerasTab({ glance, fullscreen, idle }: { glance: Glance; fullscreen: boolean; idle: boolean }) {
  if (fullscreen) return <CameraStage glance={glance} fullscreen idle={idle} />
  const configs = (glance.saved?.cameras ?? []) as CameraConfig[]
  const streaming = shownCameras(glance.cameras)
  return (
    <div className="flex shrink-0 flex-col gap-2 md:min-h-0 md:flex-1 md:shrink md:flex-row">
      <div className="flex min-w-0 flex-col md:min-h-0 md:flex-1">
        <CameraStage glance={glance} />
      </div>
      <aside className="flex w-full shrink-0 flex-col gap-2 overflow-y-auto md:w-80" data-testid="camera-info">
        {configs.map((config) => {
          const live = streaming.find((camera) => camera.name === config.name)
          return (
            <div key={config.name} className="flex flex-col gap-1.5 rounded-lg bg-card px-4 py-3">
              <span className="flex items-center justify-between gap-2">
                <span className="font-mono text-[15px] font-semibold">{config.name}</span>
                <span className="text-xs text-muted capitalize">{config.role}</span>
              </span>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-[13px]">
                <dt className="text-muted">Mode</dt>
                <dd>
                  {config.mode.width_px}×{config.mode.height_px} @ {config.mode.fps} fps
                </dd>
                <dt className="text-muted">Now</dt>
                <dd className={cn(live?.error && 'text-warn')}>
                  {live === undefined
                    ? 'Not open'
                    : live.error !== null
                      ? live.error
                      : `${live.achieved_fps === null ? '–' : Math.round(live.achieved_fps)} fps · ${live.frames_dropped} dropped`}
                </dd>
                {config.link !== null && (
                  <>
                    <dt className="text-muted">On</dt>
                    <dd className="font-mono">{config.link}</dd>
                  </>
                )}
                {live?.serial != null && (
                  <>
                    <dt className="text-muted">Serial</dt>
                    <dd>
                      <Serial serial={live.serial} />
                    </dd>
                  </>
                )}
                {config.device !== '' && (
                  <>
                    <dt className="text-muted">Device</dt>
                    <dd className="truncate font-mono">{config.device}</dd>
                  </>
                )}
              </dl>
            </div>
          )
        })}
        <Link to="/settings?tab=cameras" className={cn(buttonVariants({ variant: 'quiet', size: 'sm' }), 'self-start')}>
          <Settings />
          Camera settings
        </Link>
      </aside>
    </div>
  )
}
