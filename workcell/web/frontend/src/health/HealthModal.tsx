import { CircleAlert, TriangleAlert } from 'lucide-react'
import type { ReactNode } from 'react'
import { useNavigate } from 'react-router'

import { isLive } from '@/api/motors'
import { PHASE_LABELS } from '@/api/phases'
import { episodeLabel } from '@/api/teleop'
import { Button } from '@/components/ui/Button'
import { Dialog, DialogContent } from '@/components/ui/Dialog'
import { cn } from '@/lib/utils'
import { episodeNow, type Glance } from '@/pages/control/glance'
import { armLabel } from '@/pages/robot-info/data'
import { QuestControllers } from '@/pages/control/QuestControllers'
import { HeadsetHealth } from '@/quest/QuestHealth'

import { CameraDetails } from './CameraDetails'
import { CanDetails } from './CanDetails'
import { type CategoryId, type Problem } from './categories'
import { useHealth } from './context'
import { Facts } from './Facts'
import { MotorDetails } from './MotorDetails'

/** One category's details over the page, opened from its tile or from a notification: what is wrong, then the rest. */
export function HealthModal() {
  const { opened, open, categories, glance, joints, canDrops, camerasDropping, preferences } = useHealth()
  const navigate = useNavigate()
  const leaders = opened === 'leaders'
  const category = categories.find((candidate) => candidate.id === (leaders ? 'motors' : opened))
  const deepDive = (to: string) => {
    open(null)
    void navigate(to)
  }

  return (
    <Dialog open={category !== undefined} onOpenChange={(next) => !next && open(null)}>
      {category && (
        <DialogContent
          title={leaders ? 'Leaders' : category.label}
          description={
            leaders
              ? leadersText(glance)
              : // The motors' details say how every motor stands, off a scan too, which the category does not judge.
                category.problems.length === 0 && category.id !== 'motors'
                ? 'Everything is working.'
                : undefined
          }
          className={WIDE.has(category.id) ? 'max-w-260' : 'max-w-200'}
        >
          {!IN_PLACE.has(category.id) && <Problems problems={category.problems} />}
          {category.id === 'control' && <ControlDetails glance={glance} />}
          {category.id === 'can' && (
            <CanDetails glance={glance} canDrops={canDrops} lostPct={preferences?.health_lost_pct} />
          )}
          {category.id === 'motors' && (
            <MotorDetails glance={glance} joints={joints} onJoint={(actuator) => deepDive(`/info?joint=${actuator}`)} />
          )}
          {(category.id === 'quest' || leaders) && glance.driver?.kind === 'float' && (
            <FloatHolds teleop={leaders ? 'leader arms' : 'Quest'} onOpen={() => deepDive(FLOAT_SETTINGS)} />
          )}
          {category.id === 'quest' && <QuestDetails glance={glance} />}
          {category.id === 'cameras' && (
            <CameraDetails glance={glance} dropping={camerasDropping} lostPct={preferences?.health_lost_pct} />
          )}
          {category.id === 'episode' && <EpisodeDetails glance={glance} />}
        </DialogContent>
      )}
    </Dialog>
  )
}

// The details that take the width: the CAN and camera details stand each arm's or camera's cards side by side, and
// the motors' give every motor of an arm a column.
const WIDE = new Set<CategoryId>(['can', 'cameras', 'motors'])
// The details whose every problem is on the card or the tile it is about, which says it in place.
const IN_PLACE = new Set<CategoryId>(['can', 'cameras'])

// Where the Float switch is.
const FLOAT_SETTINGS = '/settings?tab=tuning'

/** How to hand the arms back to `teleop` from the Float setting holding them, and the way to its switch. */
function FloatHolds({ teleop, onOpen }: { teleop: string; onOpen: () => void }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <p className="text-sm">Switch Float off, in Settings › Gains, to hand the arms back to the {teleop}.</p>
      <Button variant="dark" size="sm" onClick={onOpen}>
        Open Float in Settings
      </Button>
    </div>
  )
}

/** Whether the leader arms drive the followers now, and if not, why. */
function leadersText(glance: Glance): string {
  if (glance.driver?.kind === 'leader_follower') return 'Connected: each follower follows its leader.'
  if (glance.driver?.kind === 'float') return 'Floating: the followers do not follow the leaders now.'
  if (isLive(glance.robot)) return 'Not attached: the followers do not follow the leaders now.'
  return 'Not connected: Activate brings the leaders up with the followers.'
}

function Problems({ problems }: { problems: Problem[] }) {
  if (problems.length === 0) return null
  return (
    <ul className="flex flex-col gap-1.5">
      {problems.map((problem) => (
        <li
          key={problem.key}
          className={cn(
            'flex items-start gap-2.5 rounded-sm px-3 py-2 text-[15px]',
            problem.tone === 'bad' ? 'bg-bad-bg text-bad-ink' : 'bg-warn-bg text-warn'
          )}
        >
          {problem.tone === 'bad' ? (
            <CircleAlert className="mt-0.5 size-4 shrink-0" />
          ) : (
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
          )}
          <span className="flex min-w-0 flex-col gap-0.5">
            <span className="font-medium">{problem.text}</span>
            {problem.detail && <span className="text-sm break-words">{problem.detail}</span>}
          </span>
        </li>
      ))}
    </ul>
  )
}

function ControlDetails({ glance }: { glance: Glance }) {
  const { robot, state } = glance
  if (robot === undefined)
    return <p className="text-sm text-muted">The page is not connected to the robot&apos;s computer.</p>
  return (
    <Facts
      rows={[
        [
          'Phase',
          `${PHASE_LABELS[robot.phase]}${robot.phase === 'up' ? (robot.homed ? ', homed' : ', not homed') : ''}`,
        ],
        ['Controller', robot.active ?? state?.active ?? '—'],
        ['Loop', robot.achieved_hz ? `${Math.round(robot.achieved_hz)} of ${robot.rate_hz} Hz` : '—'],
        ['Late ticks', robot.late_us == null ? '—' : `${robot.late_us} µs late, at most ${robot.most_late_us ?? 0} µs`],
        ['Active since', robot.up_since ? new Date(robot.up_since).toLocaleTimeString() : '—'],
        ['In the sim', robot.sim ? 'yes' : 'no'],
      ]}
    />
  )
}

function QuestDetails({ glance }: { glance: Glance }) {
  const { driver } = glance
  if (driver?.kind !== 'quest') {
    return (
      <>
        <QuestControllers />
        {driver?.kind !== 'float' && (
          <p className="text-sm text-muted">Quest teleop is not on: Activate turns it on.</p>
        )}
        <HeadsetHealth />
      </>
    )
  }
  const status = driver.status
  return (
    <>
      <QuestControllers />
      <Facts
        rows={[
          ['Headset', status.connected ? 'tracking' : status.ready ? 'ready, no poses yet' : 'checking'],
          ['Pose rate', status.frame_hz === null ? '—' : `${Math.round(status.frame_hz)} Hz`],
          ['Paused', status.paused ? 'yes' : 'no'],
          ...status.arms.map((arm): [string, ReactNode] => [armLabel(glance.saved, arm.name), arm.state ?? '—']),
        ]}
      />
      <HeadsetHealth />
    </>
  )
}

function EpisodeDetails({ glance }: { glance: Glance }) {
  const { episode, last } = episodeNow(glance)
  const recording = glance.recording
  return (
    <Facts
      rows={[
        ['Session', glance.sessions.pinned?.name ?? '—'],
        [recording?.recording ? 'Recording' : 'Next', episode === null ? '—' : episodeLabel(episode)],
        ['Last saved', last > 0 ? episodeLabel(last) : '—'],
      ]}
    />
  )
}
