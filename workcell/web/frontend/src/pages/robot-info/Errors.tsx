import { Check, Copy, Download, Square } from 'lucide-react'
import { useCallback, useState, type ReactNode } from 'react'

import { call, client, type Schemas } from '@/api/client'
import { faultOf } from '@/api/robot'
import { statusAdvice, statusLabel } from '@/api/motors'
import { useEvents } from '@/api/stream'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Spinner } from '@/components/ui/Spinner'
import { copyText } from '@/lib/copyText'
import { CARD_LOST_DETAIL, CARD_LOST_TEXT } from '@/health/categories'
import { RecoverCanCard } from '@/health/RecoverCanCard'
import { useAction } from '@/lib/useAction'
import { usePoll } from '@/lib/usePoll'
import { cn } from '@/lib/utils'

import { camerasOf, jointLabel, loopSlow, problemsOf, questProblemOf, type Glance } from '../control/glance'
import { armLabel, useLoaded } from './data'

// The backend's log changes without an event, so it is read again this often while the view is open.
const LOG_PERIOD_MS = 3000
// The logger every event is also logged on, whose lines the log leaves to the events.
const EVENTS_LOGGER = 'anvil_web.events'

const fetchEvents = () => call(client.GET('/api/v1/events'))
const fetchLogs = () => call(client.GET('/api/v1/logs'))

function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
}

/** Events newest first, each run of one said again and again in a row shown once, at its latest, with its count. */
function runsOf(events: Schemas['Event'][]): { event: Schemas['Event']; count: number }[] {
  const runs: { event: Schemas['Event']; count: number }[] = []
  for (const event of [...events].reverse()) {
    const last = runs.at(-1)
    if (last?.event.kind === event.kind && last.event.message === event.message) last.count += 1
    else runs.push({ event, count: 1 })
  }
  return runs
}

/** The error log: the fault the robot is in with what to do, the backend's events and log, and how to get help. */
export function Errors({ glance, onShow }: { glance: Glance; onShow: (actuator: number) => void }) {
  const { robot, motors, saved } = glance
  const events = useLoaded(fetchEvents)
  const logs = useLoaded(fetchLogs)
  const logLines = (logs.value ?? []).filter((line) => line.logger !== EVENTS_LOGGER)
  const reloadEvents = events.reload
  useEvents(useCallback(() => reloadEvents(), [reloadEvents]))
  usePoll(logs.reload, LOG_PERIOD_MS)

  const fault = faultOf(robot)
  const drives = robot?.faults ?? []
  const problems = problemsOf(glance)
  const camera = camerasOf(glance.cameras)
  const quest = questProblemOf(glance.driver)
  const logText = [
    ...[...(events.value ?? [])].map((event) => `${event.at} ${event.kind} ${event.message}`),
    '',
    ...logLines.map((line) => `${line.at} ${line.level} ${line.message}`),
  ].join('\n')

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto px-6 py-5">
      <span className="text-sm text-muted">
        {problems === 0 ? 'Nothing wrong right now' : `${problems} ${problems === 1 ? 'problem' : 'problems'} now`}
        {robot === undefined && ' · not connected to the robot’s computer'}
      </span>
      {fault !== null && <HwFault fault={fault} />}
      {glance.canCard?.lost && (
        <Problem title={CARD_LOST_TEXT} badge="recover">
          <span>{CARD_LOST_DETAIL}</span>
          <span>
            <RecoverCanCard />
          </span>
        </Problem>
      )}
      {drives.map((joint) => {
        const actuator = motors.find((motor) => motor.actuator === joint.actuator)?.actuator
        return (
          <Problem
            key={joint.actuator}
            title={`${armLabel(saved, joint.arm)} ${jointLabel(joint.joint)}: ${statusLabel(joint.status)}`}
            badge={joint.status}
          >
            <span>
              {statusAdvice(joint.status, joint.status === 'CommunicationLoss' ? 'unreachable' : 'fault')} The robot
              stays active and the other motors carry on meanwhile.
            </span>
            {actuator !== undefined && (
              <Button variant="quiet" size="sm" className="self-start" onClick={() => onShow(actuator)}>
                Show in robot view
              </Button>
            )}
          </Problem>
        )
      })}
      {loopSlow(robot) && (
        <Problem
          title="The control loop is running slow"
          badge={`${Math.round(robot?.achieved_hz ?? 0)} of ${robot?.rate_hz ?? '—'} Hz`}
        >
          <span>
            The loop, and so every CAN interface it drives, is ticking below its rate. Data recorded now is sampled less
            often than it should be, and the arms track their commands less tightly.
          </span>
          <Steps
            steps={[
              'Stop recording',
              'Check the CAN cable to each arm, at both ends',
              'Keep the cables away from the power supply',
              'Deactivate, then Activate again',
            ]}
          />
        </Problem>
      )}
      {camera?.slow === true && (
        <Problem
          title={`${camera.worst.name} is dropping frames`}
          badge={`${Math.round(camera.worst.achieved_fps ?? 0)} of ${camera.worst.fps} fps · ${camera.dropped.toLocaleString('en-US')} dropped`}
        >
          <span>
            Frames are being lost between the camera and the robot&apos;s computer. Episodes recorded now have gaps in
            their video.
          </span>
          <Steps
            steps={[
              'Stop recording',
              'Tighten the screw-lock camera cable',
              'Use a USB 3 port on the robot’s computer',
              'Deactivate, then Activate again',
            ]}
          />
        </Problem>
      )}
      {quest !== null && (
        <Problem
          title={quest.stopped ? 'Quest teleop stopped' : 'The Quest headset is not driving the arms'}
          badge="quest"
        >
          <span className="rounded-sm bg-card px-3 py-2 font-mono text-xs leading-[18px] text-bad-ink">
            {quest.text}
          </span>
          {quest.stopped ? (
            <span>The arms hold where they were. To drive again, Deactivate, then Activate again.</span>
          ) : (
            <span>
              Check that the headset is on and plugged in over USB, and that USB debugging is allowed on it. Its checks
              retry by themselves every few seconds.
            </span>
          )}
        </Problem>
      )}
      <Section title="Events">
        <ErrorNote error={events.error} />
        <ul className="flex max-h-64 flex-col overflow-y-auto rounded-[12px] border border-line text-sm">
          {runsOf(events.value ?? []).map(({ event, count }) => (
            <li
              key={`${event.t_ns}-${event.kind}`}
              className={cn(
                'flex gap-3 border-t border-line px-3 py-1.5 first:border-t-0',
                event.kind === 'fault' && 'bg-bad-bg text-bad-ink',
                event.kind === 'refused' && 'bg-warn-bg'
              )}
            >
              <span className="shrink-0 font-mono text-xs leading-5 text-muted">{clock(event.at)}</span>
              <span className="w-16 shrink-0 font-mono text-xs leading-5 text-muted">{event.kind}</span>
              <span className="min-w-0">
                {event.message}
                {count > 1 && <span className="text-muted"> ×{count}</span>}
              </span>
            </li>
          ))}
          {events.value?.length === 0 && <li className="px-3 py-2 text-muted">No events since the backend started.</li>}
        </ul>
      </Section>
      <Help text={logText} />
      <Section title="Backend log">
        <ErrorNote error={logs.error} />
        <pre className="max-h-80 overflow-auto rounded-[12px] bg-ink px-3.5 py-3 font-mono text-xs leading-[19px] whitespace-pre-wrap text-[#d6d6d2]">
          {[...logLines].reverse().map((line) => (
            <span
              key={`${line.at}-${line.message}`}
              className={cn(
                'block',
                line.level === 'ERROR' || line.level === 'CRITICAL'
                  ? 'text-[#ff8a80]'
                  : line.level === 'WARNING' && 'text-[#ffd27a]'
              )}
            >
              {clock(line.at)} {line.level.padEnd(7)} {line.message}
            </span>
          ))}
        </pre>
      </Section>
    </div>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2">
      <span className="text-sm font-semibold text-muted">{title}</span>
      {children}
    </div>
  )
}

function Problem({ title, badge, children }: { title: string; badge: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-bad-line bg-bad-bg px-5 py-4 text-sm leading-5 text-ink-2">
      <div className="flex items-center gap-3">
        <span className="size-3.5 shrink-0 animate-pulse rounded-full bg-bad" />
        <span className="flex-1 text-lg font-semibold text-ink">{title}</span>
        <span className="font-mono text-xs text-muted">{badge}</span>
      </div>
      {children}
    </div>
  )
}

function Steps({ steps }: { steps: string[] }) {
  return (
    <ol className="grid grid-cols-1 gap-2 sm:grid-cols-4">
      {steps.map((step, index) => (
        <li key={step} className="flex flex-col gap-1 rounded-[12px] bg-card px-3 py-2.5 text-[13px] leading-[18px]">
          <b>{index + 1}</b>
          {step}
        </li>
      ))}
    </ol>
  )
}

/** The robot stopped on a fault: what it means and the steps back, with the one button the first step needs. */
function HwFault({ fault }: { fault: string }) {
  const action = useAction()
  const steps = [
    'Support the arms: bringing the robot down after a fault turns the torque off where they stand, with no dehome.',
    'Deactivate.',
    'Fix what the message names: a cable, a CAN interface, the power to the motors.',
    'Activate again: the readiness check names what still does not answer.',
  ]
  return (
    <Problem title="The robot stopped on a hardware fault" badge="failed">
      <span>
        The loop lost the hardware, so control stopped and the drives hold their last command. Nothing moves until you
        bring it down.
      </span>
      <span className="rounded-sm bg-card px-3 py-2 font-mono text-xs leading-[18px] text-bad-ink">{fault}</span>
      <Steps steps={steps} />
      <Button
        variant="dark"
        size="sm"
        className="self-start"
        disabled={action.pending !== null}
        onClick={() => action.run('deactivate', () => call(client.DELETE('/api/v1/robot', { body: { dehome: true } })))}
      >
        {action.pending ? <Spinner className="size-4" /> : <Square className="size-4 fill-current" />}
        Deactivate
      </Button>
      <ErrorNote error={action.error} />
    </Problem>
  )
}

/** The way to help: the events and the log copied as text for a message to support, or the whole diagnostics file. */
function Help({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-[12px] bg-surface px-4 py-3 text-sm">
      <span className="min-w-0 flex-1 text-ink-2">
        Stuck? Send support the diagnostics file, or copy the log into a message.
      </span>
      <Button variant="quiet" size="sm" onClick={() => void copyText(text).then(() => setCopied(true))}>
        {copied ? <Check className="size-4 text-ok" /> : <Copy className="size-4" />}
        {copied ? 'Copied' : 'Copy the log'}
      </Button>
      <Button asChild variant="quiet" size="sm">
        <a href="/api/v1/system/diagnostics" download>
          <Download className="size-4" />
          Download diagnostics
        </a>
      </Button>
    </div>
  )
}
