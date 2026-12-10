import { Check, Circle, Gamepad2, Trash2, Video, X } from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router'

import { call, client, type RobotStatus, type Schemas } from '@/api/client'
import { useEvents, type StreamEvent } from '@/api/stream'
import {
  parseBinding,
  buttonLabel,
  episodeLabel,
  episodeOfPath,
  engagedHoldingText,
  holdingText,
  type EpisodeReplayStatus,
  type LeaderFollowerStatus,
} from '@/api/teleop'
import { CONTROLS, controlLabel } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { useRobotRun } from '@/components/robotRunContext'
import { Button } from '@/components/ui/Button'
import { Dialog, DialogClose, DialogContent } from '@/components/ui/Dialog'
import { Spinner } from '@/components/ui/Spinner'
import { useAction } from '@/lib/useAction'
import { cn, sentence } from '@/lib/utils'

import { SessionMenu } from '../TeleopSessions'
import { CameraStage } from './CameraStage'
import { Episodes } from './Episodes'
import { Engage } from './Engage'
import { GlovesPanel } from './GlovesPanel'
import type { Glance } from './glance'
import { armLabel } from '../robot-info/data'
import { KeyboardDrive } from './KeyboardDrive'
import { PinAnnotations } from './PinAnnotations'
import { PolicyStatus } from './RemoteHelp'
import { Takeover } from './Takeover'
import { clockText } from './time'

/** The robot is up for teleop: a recording or a home may start. */
function isUp(robot: RobotStatus | undefined): boolean {
  return robot?.phase === 'up' || robot?.phase === 'homing'
}

/** The views Teleop has under the keyboard on the hardware: the robot it drives, or the cameras. */
const STAGES = [
  { id: 'drive', label: 'Drive', Icon: Gamepad2 },
  { id: 'cameras', label: 'Cameras', Icon: Video },
] as const

/** Control on the hardware, driven by the Quest, leader arms or the keyboard: the cameras, or under the keyboard the
 *  robot it drives as a view of its own beside them, and the session, the record button and its episodes beside. In
 *  full screen, the view chosen alone. */
export function TeleopTab({ glance, fullscreen, idle }: { glance: Glance; fullscreen: boolean; idle: boolean }) {
  const [stage, setStage] = useState<(typeof STAGES)[number]['id']>('drive')
  const keyboard = glance.mode?.control === 'keyboard' && glance.robot?.sim !== true
  if (fullscreen) {
    return keyboard && stage === 'drive' ? (
      <KeyboardDrive glance={glance} fullscreen />
    ) : (
      <CameraStage glance={glance} fullscreen idle={idle} />
    )
  }
  return (
    // Side by side, each column fits the height left and scrolls its own; stacked, in a narrow window, each keeps its own
    // height and the page scrolls, or the view would shrink to nothing under the session panel.
    <div className="flex shrink-0 flex-col gap-2 md:min-h-0 md:flex-1 md:shrink md:flex-row">
      <div className="flex min-w-0 flex-col gap-2.5 md:min-h-0 md:flex-1">
        {keyboard && (
          <div role="tablist" aria-label="View" className="flex shrink-0 gap-1 self-start rounded-md bg-surface p-1">
            {STAGES.map(({ id, label, Icon }) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={id === stage}
                onClick={() => setStage(id)}
                className={cn(
                  'flex h-9 cursor-pointer items-center gap-2 rounded-[11px] px-3.5 text-sm whitespace-nowrap [&_svg]:size-4',
                  id === stage ? 'bg-ink font-semibold text-white' : 'font-medium hover:bg-surface-2'
                )}
              >
                <Icon />
                {label}
              </button>
            ))}
          </div>
        )}
        {keyboard && stage === 'drive' ? <KeyboardDrive glance={glance} /> : <CameraStage glance={glance} />}
      </div>
      <TeleopAside glance={glance} />
    </div>
  )
}

/** Beside a view of the robot: the session, the record button, the annotations it pins and its episodes, and what
 *  drives the robot; `children` right under those, `below` under the episodes. */
export function TeleopAside({
  glance,
  children,
  below,
}: {
  glance: Glance
  children?: ReactNode
  /** Under the episodes, sharing the column's height with them. */
  below?: ReactNode
}) {
  const action = useAction()
  const isRecording = glance.recording?.recording === true
  return (
    <aside className="flex min-h-0 w-full shrink-0 flex-col gap-2 md:w-80 md:overflow-y-auto">
      <SessionMenu sessions={glance.sessions} recording={isRecording} action={action} />
      <RecordButton glance={glance} action={action} />
      <PinAnnotations recording={isRecording} action={action} />
      {glance.mode?.policy === true && glance.mode.control !== null && <Takeover glance={glance} />}
      {children}
      <Hint glance={glance} />
      {glance.driver?.kind === 'leader_follower' && <Engage holding={engagedHoldingOf(glance)} />}
      <GlovesPanel />
      <ErrorNote error={action.error ?? glance.sessions.error} />
      {glance.recording?.error && <ErrorNote error={new Error(sentence(glance.recording.error))} />}
      <Episodes glance={glance} />
      {below}
    </aside>
  )
}

/** How the operator says an episode went as they stop it, and how each button shows it. */
const OUTCOMES = [
  { outcome: 'success', label: 'Success', title: 'Stop recording: the task was done', Icon: Check },
  { outcome: 'failure', label: 'Failure', title: 'Stop recording: the task was not done', Icon: X },
] as const

/** Start recording, one big button; while recording, two in its place that stop it and say how it went, so every
 *  episode stopped by them is labeled and a failed one is kept, a note saying why written with it, and under them a
 *  small Discard for one started by mistake. Its state is the backend's, never this page's, but for the note being
 *  typed, which belongs to the episode recording as it was typed and goes with it. */
function RecordButton({ glance, action }: { glance: Glance; action: ReturnType<typeof useAction> }) {
  const isRecording = glance.recording?.recording === true
  const busy = action.pending !== null
  const path = glance.recording?.path ?? null
  const [draft, setDraft] = useState<{ path: string | null; text: string }>({ path: null, text: '' })
  const note = draft.path === path ? draft.text : ''
  if (isRecording) {
    return (
      <div className="flex shrink-0 flex-col gap-1">
        <div className="flex gap-2.5">
          {OUTCOMES.map(({ outcome, label, title, Icon }) => (
            <Button
              key={outcome}
              variant="dark"
              title={title}
              className="h-21 flex-1 rounded-lg text-[21px] [&_svg]:size-6"
              disabled={busy}
              onClick={() =>
                action.run(outcome, () =>
                  call(
                    client.DELETE('/api/v1/recording', {
                      body: { discard: false, outcome, note: note.trim() === '' ? null : note.trim() },
                    })
                  )
                )
              }
            >
              {action.pending === outcome ? <Spinner /> : <Icon />}
              {label}
            </Button>
          ))}
        </div>
        <input
          aria-label="Note"
          placeholder="Note: why it went as it did (optional)"
          value={note}
          onChange={(event) => setDraft({ path, text: event.target.value })}
          className="h-11 min-w-0 rounded-sm border border-line-strong bg-card px-3 text-[15px] outline-none placeholder:text-subtle focus:border-ink"
        />
        <DiscardRecording index={episodeOfPath(glance.recording?.path)} action={action} />
      </div>
    )
  }
  // A start answers before the episode is open; until it is, the backend says it is starting.
  const starting = action.pending === 'start' || glance.recording?.starting === true
  return (
    <Button
      variant="primary"
      className="h-21 shrink-0 rounded-lg text-[21px] [&_svg]:size-6"
      title={isUp(glance.robot) ? undefined : 'Activate to record'}
      disabled={busy || starting || !isUp(glance.robot)}
      onClick={() => action.run('start', () => call(client.POST('/api/v1/recording', { body: {} })))}
    >
      {starting ? <Spinner /> : <Circle className="fill-ink" />}
      Start recording
    </Button>
  )
}

/** Stop recording and delete the episode, for one started by mistake: small and apart from the stop buttons, and only
 *  once confirmed in a dialog, so neither a slip nor a double tap throws an episode away. */
function DiscardRecording({ index, action }: { index: number | null; action: ReturnType<typeof useAction> }) {
  const [confirming, setConfirming] = useState(false)
  const episode = index === null ? 'this episode' : `episode ${episodeLabel(index)}`
  return (
    <Dialog open={confirming} onOpenChange={setConfirming}>
      <Button
        variant="ghost"
        size="sm"
        className="self-center text-bad-ink"
        disabled={action.pending !== null}
        onClick={() => setConfirming(true)}
      >
        <Trash2 className="size-4" />
        Discard
      </Button>
      {confirming && (
        <DialogContent
          title={`Discard ${episode}?`}
          description="This stops recording and deletes everything recorded in it so far. It can’t be undone."
          className="max-w-110"
        >
          <div className="flex justify-end gap-2.5">
            <DialogClose asChild>
              <Button variant="quiet">Keep recording</Button>
            </DialogClose>
            <Button
              variant="danger"
              disabled={action.pending !== null}
              onClick={async () => {
                await action.run('discard', () =>
                  call(client.DELETE('/api/v1/recording', { body: { discard: true, outcome: 'unlabeled' } }))
                )
                setConfirming(false)
              }}
            >
              {action.pending === 'discard' ? <Spinner /> : <Trash2 className="size-4" />}
              Discard episode
            </Button>
          </div>
        </DialogContent>
      )}
    </Dialog>
  )
}

/** The Quest's configuration, the attached driver's or the next attach's, read again when a driver comes or goes;
 * `null` while `read` is false. */
function useQuestConfig(read: boolean): Schemas['QuestConfigView'] | null {
  const [view, setView] = useState<Schemas['QuestConfigView'] | null>(null)
  const reload = useCallback(() => {
    if (!read) return
    call(client.GET('/api/v1/quest/config')).then(setView, () => setView(null))
  }, [read])
  useEffect(reload, [reload])
  useEvents(
    useCallback(
      (event: StreamEvent) => {
        if (event.kind === 'driver' || event.kind === 'settings') reload()
      },
      [reload]
    )
  )
  return read ? view : null
}

// What the hint calls the bindings that drive a recording, in the order it says them.
const HINTED: [string, string][] = [
  ['record_start', 'start'],
  ['record_stop', 'stop'],
  ['toggle_recording', 'start / stop'],
  ['mark_success', 'success'],
  ['mark_failure', 'failure'],
  ['rehome', 'home pose'],
  ['take_arms', 'take over'],
  ['hand_back', 'hand back'],
  ['take_over', 'take over / hand back'],
]

/** An arm's name as the page says it inside a sentence. */
const armNameIn = (glance: Glance) => (arm: string) => armLabel(glance.saved, arm).toLowerCase()

/** The leader-follower driver's status, `null` while another drives, or while the CAN card is off the bus: every leader
 * joint is silent then, and its banner says why, so a leader joint out is not said as well. */
function leaderFollowerOf(glance: Glance): LeaderFollowerStatus | null {
  if (glance.driver?.kind !== 'leader_follower' || glance.canCard?.lost) return null
  return glance.driver.status
}

/** Why followers hold, naming them, `null` while none does. */
function holdingOf(glance: Glance): string | null {
  const status = leaderFollowerOf(glance)
  return status === null ? null : holdingText(status, glance.motors, armNameIn(glance))
}

/** Which followers hold still while engaged, `null` while every one mirrors. */
function engagedHoldingOf(glance: Glance): string | null {
  const status = leaderFollowerOf(glance)
  return status === null ? null : engagedHoldingText(status, glance.motors, armNameIn(glance))
}

/** Why the followers hold, while they do. */
function HoldingNote({ glance }: { glance: Glance }) {
  const text = holdingOf(glance)
  if (text === null) return null
  return (
    <span
      role="status"
      className="block rounded-sm bg-warn-bg px-2 py-1 text-center text-[13px] font-semibold text-warn"
    >
      {text}
    </span>
  )
}

/** Under the button: what else starts and stops an episode, as the Quest's bindings have it. */
function Hint({ glance }: { glance: Glance }) {
  const questConfig = useQuestConfig(glance.mode?.control === 'quest')
  const { run } = useRobotRun()
  // Not while Activate runs, which is handing the arms to the mode's driver.
  const undriven = run === null || run.failed !== null ? undrivenText(glance) : null
  const note = undriven !== null && (
    <span role="status" className="rounded-sm bg-warn-bg px-2 py-1 text-center text-[13px] font-semibold text-warn">
      {undriven}
    </span>
  )
  // Before Activate too: the program can be written while the robot is down.
  if (glance.mode?.control === null && glance.driver?.kind !== 'episode_replay') {
    return (
      <>
        {note}
        <PolicyStatus status={glance.robot?.policy ?? null} />
      </>
    )
  }
  if (note) return note
  let text: string
  if (!isUp(glance.robot) || glance.driver === null) return null
  else if (glance.driver.kind === 'episode_replay') text = replayText(glance.driver.status, homeLabel(glance.robot))
  else if (glance.driver?.kind === 'leader_follower') return <HoldingNote glance={glance} />
  else if (glance.mode?.control === 'keyboard') {
    text = glance.robot?.sim
      ? 'The controls over the view and the keys move the arms'
      : 'The controls and the keys on Drive move the arms'
  } else {
    const bindings = (questConfig?.config.bindings ?? {}) as Record<string, string>
    const holds = (questConfig?.config.holds ?? {}) as Record<string, string>
    const said = HINTED.flatMap(([verb, what]) =>
      [
        ...Object.entries(bindings).map(([button, binding]): [string, string] => [buttonLabel(button), binding]),
        ...Object.entries(holds).map(([button, binding]): [string, string] => [`hold ${buttonLabel(button)}`, binding]),
      ]
        .filter(([, binding]) => parseBinding(binding).verb === verb)
        .map(([pressed]) => `${pressed} ${what}`)
    )
    text = said.length > 0 ? `Quest: ${said.join(' · ')}` : 'No Quest button records: use the button above'
    return (
      <span className="px-1 text-center text-[13px] text-muted">
        {text} ·{' '}
        <Link to="/settings?tab=quest" className="underline hover:text-ink">
          Change buttons
        </Link>
      </span>
    )
  }
  return <span className="px-1 text-center text-[13px] text-muted">{text}</span>
}

/** What Activate reads as on a robot up: `homed` or not. */
function homeLabel(robot: RobotStatus | undefined): string {
  return robot?.homed === false ? 'Home the robot' : 'Return to home pose'
}

/** What has the arms on a robot up where the mode's driver has not, and what hands them back; `null` while it has. */
function undrivenText(glance: Glance): string | null {
  const { robot, driver, mode } = glance
  if (robot?.phase !== 'up' || mode === null) return null
  const back = `${homeLabel(robot)} to hand them to ${mode.policy ? 'the policy' : controlLabel(mode)}`
  if (driver?.kind === 'float') {
    // Switched off on a robot homed, the float hands the arms to the mode's teleop, as Activate would.
    const teleop = CONTROLS.find((control) => control.id === mode.control)?.label
    if (robot.homed && teleop !== undefined) {
      return `The arms float under the hand. Switch Float off, in Settings › Gains, to hand them to ${teleop}`
    }
    return `The arms float under the hand. ${back}`
  }
  if (driver === null && robot.policy?.driving !== 'policy') return `Nothing is driving the arms. ${back}`
  return null
}

/** Where an episode replaying on the robot is, in a line; `home` what Activate reads as. */
function replayText(replay: EpisodeReplayStatus, home: string): string {
  const episode = `Episode ${episodeLabel(replay.index)}`
  if (replay.error !== null) return `${episode} stopped: ${replay.error}`
  if (replay.phase === 'interrupted') return `${episode}: the arms were moved under the replay, which holds there`
  if (replay.phase === 'holding') return `${episode} replayed: holding where it ended. ${home} to drive again`
  if (replay.phase === 'playing' && replay.episode_s !== null) {
    return `Replaying episode ${episodeLabel(replay.index)} at ${replay.speed}x: ${clockText(replay.episode_s)} of ${clockText(replay.duration_s)}`
  }
  return `${episode}: easing the arms to where it began`
}
