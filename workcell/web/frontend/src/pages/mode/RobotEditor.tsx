import { Lock, Square } from 'lucide-react'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { call, client, type RobotStatus, type Schemas } from '@/api/client'
import { useRobot } from '@/api/robot'
import { presetControl, type Control, type Mode, type Preset, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Spinner } from '@/components/ui/Spinner'
import { cn } from '@/lib/utils'
import { YourBuild } from '@/pages/setup/YourBuild'
import { useRobotRun } from '@/components/robotRunContext'
import { Button } from '@/components/ui/Button'

import { ArmMap } from './ArmMap'
import { CanReading } from './CanReading'
import {
  armLinks,
  assignAndInfer,
  confirmGuesses,
  placedArms,
  ruleOut,
  savedEdits,
  UNMATCHED,
  type Matching,
} from './armLinks'
import { ControlOptions, RobotOptions, SourceOptions } from './ModePicker'
import { ProofOfLife } from './ProofOfLife'
import { armsAlive } from './armsAlive'
import { pickRobot } from './robotChoice'
import { sharedPresets, useModeChoice } from './useModeChoice'

type HardwareReport = Schemas['HardwareReport']

/** What the survey of the CAN ports came to: the report, and the robot and control it points at, if any. */
interface Probe {
  hardware: HardwareReport | null
  detected: { robot: string; control: Control | null; policy?: boolean } | null
}

/** The sim where no motor answers on any CAN port, the hardware where one does; `null` without a survey. */
function detectedSimOf(hardware: HardwareReport | null): boolean | null {
  if (!hardware?.interfaces) return null
  return !hardware.interfaces.some((link) => link.motors.length > 0)
}

/** The robot chosen, as its preset, beside every preset and every robot the survey found the buses could be. */
export interface Chosen {
  preset: Preset
  presets: Preset[]
  found: Mode[]
  /** Chooses the same robot built as `version` of its family. */
  pickVersion: (version: number) => void
}

/** What a host lays out around the editor: what to say first, the editor itself, the same wherever it shows, and its
 * save as the host words it. */
export interface EditorParts {
  /** What to say first; while the survey runs, that the CAN interfaces are being read. */
  lead: ReactNode
  /** Where it runs, the robot and its gripper, what it should look like, its arms as the hardware answers for them, and
   * how it is driven; greyed and not to be touched while the robot is active, saying why. */
  body: ReactNode
  save: {
    /** The choice is the saved workcell, ports and all. */
    unchanged: boolean
    /** The CAN interfaces are being read, by the survey or the check of the arms chosen, which holds the save. */
    reading: boolean
    /** The fit check failed, so saving is saving anyway. */
    failed: boolean
    /** A motor of an arm did not answer the fit check. */
    silent: boolean
    /** The survey only guessed which arm is on which interface, and nobody has said yet: nothing is saved until then. */
    unconfirmed: boolean
    pending: boolean
    /** Nothing can be saved: the robot is up, nothing is chosen yet, or a save is under way. */
    blocked: boolean
    /** Saves the choice, unless it is the saved one, then tells the host; nothing when saving was refused. */
    run: () => void
    /** Saves the choice, unless it is the saved one, telling no one; whether it is saved now. */
    apply: () => Promise<boolean>
  }
}

/**
 * The robot, how it is driven and whether in the sim or on the hardware, as saved, or with the hardware saved as the
 * survey of the CAN ports detected, which runs once the hardware is chosen: each arm on the port it was found on,
 * checked against the hardware, and saved as the workcell with the control as the driver offered first and the sim or the
 * hardware as what Activate brings it up on.
 * `children` lays it out: the setup guide as a step, Settings as a card, the command center as a dialog. `onConverted`
 * is told an OpenYAM's arms were converted to the other mount, which saved the workcell.
 */
export function RobotEditor({
  robot,
  saved,
  mode,
  guideLink,
  onSaved,
  onConverted,
  children,
}: {
  robot: RobotStatus | undefined
  saved: WorkcellWire | null
  mode: Mode | null
  guideLink: boolean
  onSaved: () => void
  onConverted: () => void
  children: (parts: EditorParts) => ReactNode
}) {
  const robotDown = robot?.phase === 'down'
  // `undefined` until a survey answers. One holds the robot down and configures every bus, though it moves nothing, so it
  // runs only once the hardware is chosen.
  const [probe, setProbe] = useState<Probe | undefined>(undefined)
  const [probeError, setProbeError] = useState<unknown>(null)
  const [surveying, setSurveying] = useState(false)

  const read = useCallback(() => {
    setSurveying(true)
    Promise.all([call(client.POST('/api/v1/hardware/probe')), sharedPresets()])
      .then(
        ([hardware, presets]) => setProbe({ hardware, detected: detectedMode(hardware, presets, mode) }),
        (refused: unknown) => {
          setProbeError(refused)
          setProbe({ hardware: null, detected: null })
        }
      )
      .finally(() => setSurveying(false))
  }, [mode])
  /** Surveys the CAN ports once a visit; never while the robot is active, which holds them. */
  const survey = useCallback(() => {
    if (robotDown && !surveying && probe === undefined) read()
  }, [robotDown, surveying, probe, read])
  /** Reads the ports again, for an arm plugged in or powered since; what the last survey found stays up meanwhile. */
  function reread() {
    setProbeError(null)
    read()
  }

  if (robot === undefined) {
    return children({
      lead: '',
      body: (
        <p className="text-muted">
          Not connected to the robot’s computer: its CAN interfaces are read once it is back.
        </p>
      ),
      save: {
        unchanged: false,
        reading: false,
        failed: false,
        silent: false,
        unconfirmed: false,
        pending: false,
        blocked: true,
        run: () => {},
        apply: () => Promise.resolve(false),
      },
    })
  }
  return (
    <Choice
      probe={probe}
      probeError={probeError}
      surveying={surveying}
      onSurvey={survey}
      robot={robot}
      robotDown={robotDown}
      currentSim={robot?.sim === true}
      saved={saved}
      mode={mode}
      guideLink={guideLink}
      onSaved={onSaved}
      onConverted={onConverted}
      onReread={reread}
    >
      {children}
    </Choice>
  )
}

/** The presets the survey found the ports could be, those driving every port with motors only where `pluggedIn`. */
function foundPresets(hardware: HardwareReport | null, presets: Preset[] | null, pluggedIn: boolean): Preset[] {
  return (hardware?.presets ?? [])
    .filter((detected) => !pluggedIn || detected.undriven.length === 0)
    .flatMap((detected) => presets?.find((preset) => preset.name === detected.name) ?? [])
}

/** The saved mode where the survey found the ports could drive it, as the followers of a leader and follower pair drive
 * the Quest's, else the first preset driving every port. */
function detectedMode(hardware: HardwareReport, presets: Preset[], saved: Mode | null) {
  if (
    saved &&
    foundPresets(hardware, presets, false).some(
      (preset) => preset.mode.robot === saved.robot && preset.mode.control === presetControl(saved.control)
    )
  ) {
    return { robot: saved.robot, control: saved.control, policy: saved.policy }
  }
  const first = foundPresets(hardware, presets, true)[0]
  return first ? { robot: first.mode.robot, control: first.mode.control } : null
}

function Choice({
  probe,
  probeError,
  surveying,
  onSurvey,
  robot,
  robotDown,
  currentSim,
  saved,
  mode,
  guideLink,
  onSaved,
  onConverted,
  onReread,
  children,
}: {
  /** What a survey found; `undefined` until one answers. */
  probe: Probe | undefined
  probeError: unknown
  surveying: boolean
  /** Asks for a survey of the ports, once a visit. */
  onSurvey: () => void
  robot: RobotStatus | undefined
  robotDown: boolean
  currentSim: boolean
  saved: WorkcellWire | null
  mode: Mode | null
  guideLink: boolean
  onSaved: () => void
  onConverted: () => void
  onReread: () => void
  children: (parts: EditorParts) => ReactNode
}) {
  const hardware = probe?.hardware ?? null
  const detected = probe?.detected ?? null
  const detectedSim = detectedSimOf(hardware)
  const isSaved = (preset: Preset) =>
    mode !== null && preset.mode.robot === mode.robot && preset.mode.control === presetControl(mode.control)
  // Someone's matching of arms to ports, by preset, over where the saved workcell has them, and the port lit up to tell
  // which arm it is.
  const [matching, setMatching] = useState<Record<string, Matching>>({})
  const matchingOf = (preset: Preset) => matching[preset.name] ?? UNMATCHED
  const [lit, setLit] = useState<string | null>(null)
  const linksOf = (preset: Preset) => {
    if (!hardware) return []
    const savedLinks = saved && isSaved(preset) ? savedEdits(preset.name, saved, hardware) : {}
    return armLinks(preset.name, preset.wire, hardware, savedLinks, matchingOf(preset))
  }
  const ports = (hardware?.interfaces ?? []).filter((port) => port.motors.length > 0).map((port) => port.interface)
  const choice = useModeChoice({
    current: mode,
    // What was saved, until a survey says otherwise of the hardware saved.
    initial: mode,
    currentSim,
    initialSim: currentSim,
    saved,
    robotDown,
    armsOf: hardware ? (preset) => placedArms(preset.wire, linksOf(preset), hardware) : undefined,
    // Held while a port is lit, whose motors the lighting holds, and while the survey runs, which places the arms; the
    // check is of the arms as matched once both are done.
    heldFor: () => lit !== null || surveying,
  })
  // The ports are read once the hardware is chosen, whether saved or picked here.
  useEffect(() => {
    if (!choice.sim) onSurvey()
  }, [choice.sim, onSurvey])
  // With the hardware saved, what the survey found is pre-selected once it answers, unless the sim was picked meanwhile:
  // with nothing on the ports, the sim, and most likely no headset either, so the keyboard drives.
  const preselected = useRef(false)
  useEffect(() => {
    if (probe === undefined || currentSim || choice.sim || preselected.current) return
    preselected.current = true
    if (detectedSim === true) {
      choice.setSim(true)
      choice.preselect({ robot: mode?.robot ?? null, control: 'keyboard' })
    } else if (detected) {
      choice.preselect(detected)
    }
    // Once, as the survey answers; what was chosen meanwhile is the operator's.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [probe])
  const { presets, loadError, preset, unchanged, checking, failed, result, apply } = choice
  // A survey blocks the hardware's choices only: picking the sim again does not wait for it.
  const reading = surveying && !choice.sim
  const links = preset ? linksOf(preset) : []
  const lives =
    !choice.sim && preset !== undefined && result !== undefined && 'report' in result
      ? armsAlive(preset.wire, result.report.findings)
      : null
  const silent = lives?.some((life) => life.silent.length > 0) ?? false
  // On the hardware, the arms are matched to the ports surveyed whatever the survey made of them: someone may change it.
  const mapped = preset !== undefined && hardware?.source === 'probe' && !choice.sim

  /** Puts `arm` on `port`, said by someone, and each arm left with one port it could be on there: returns the port to
   * ask about next, `null` for none. */
  function assignArm(chosen: Preset, arm: string, port: string): string | null {
    const { matching: matched, next } = assignAndInfer(links, matchingOf(chosen), ports, arm, port)
    setMatching((all) => ({ ...all, [chosen.name]: matched }))
    return next
  }

  /** Says `port` carries none of the arms, moving any shown there off it: returns the port to ask about next, `null`
   * for none. */
  function ruleOutPort(chosen: Preset, port: string): string | null {
    const { matching: matched, next } = ruleOut(links, matchingOf(chosen), ports, port)
    setMatching((all) => ({ ...all, [chosen.name]: matched }))
    return next
  }

  /** Keeps every arm the survey only guessed where it is, said by someone. */
  function confirmArms(chosen: Preset) {
    setMatching((all) => ({ ...all, [chosen.name]: confirmGuesses(links, matchingOf(chosen)) }))
  }
  // A guess saved is a guess driven: someone says which arm is which first.
  const unconfirmed = mapped && links.some((link) => link.link !== null && link.placedBy === 'guess')

  const saveChoice = async () => unchanged || (await choice.applyMode())
  async function run() {
    if (await saveChoice()) onSaved()
  }
  const found = foundPresets(hardware, presets, true).map((candidate) => candidate.mode)
  const chosenMode = choice.robots.find((candidate) => candidate.robot === choice.chosenRobot)

  // A save refused says why at the end of the editor, which a long one has scrolled out of sight of its save button.
  const refusal = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (apply.error !== null) refusal.current?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [apply.error])

  // Of where it is chosen to run now, which a press of Sim or Hardware changes, not only of where it was saved to.
  const whatIsChosen = choice.sim
    ? detectedSim && !currentSim
      ? 'Nothing answers on the CAN interfaces, so the sim is pre-selected. Pick the robot to stand in it and how you will drive it.'
      : mode && currentSim
        ? 'This is the robot and control saved for the sim. Change it if it looks wrong.'
        : 'Pick the robot to stand in the sim and how you will drive it.'
    : detected
      ? 'We read the CAN interfaces and pre-selected what we found. Change anything that looks wrong.'
      : mode && !currentSim
        ? 'Nothing on the CAN interfaces made a robot we ship, so this is the robot and control saved on the robot’s computer. Change it if it looks wrong.'
        : 'Nothing on the CAN interfaces made a robot we ship. Pick the one you have and how you will drive it.'
  const lead = !robotDown ? '' : reading ? <CanReading /> : whatIsChosen

  const chosen: Chosen | null =
    preset && presets
      ? {
          preset,
          presets,
          found,
          pickVersion: (version) => {
            const picked = pickRobot(choice.robots, chosenMode, { version }, undefined)
            if (picked) choice.setRobot(picked.robot)
          },
        }
      : null

  // One editor wherever it shows, in one order; while the robot is active, all of it greyed alike and out of reach.
  const body = (
    <>
      {!robotDown && <Locked />}
      <ErrorNote error={probeError} />
      <ErrorNote error={loadError} />
      {presets === null && loadError === null && (
        <p className="flex items-center gap-2 text-muted">
          <Spinner className="size-4" />
          Reading the presets…
        </p>
      )}
      {presets !== null && (
        <div inert={!robotDown} className={cn('flex flex-col gap-5', !robotDown && 'opacity-50')}>
          <SourceOptions choice={choice} detectedSim={detectedSim} />
          {/* Out of reach while the survey runs, which may change them; where the robot runs stays a choice. The arm
              map greys itself, but for the line that says what it waits on. */}
          <div inert={reading} className={cn('flex flex-col gap-5', reading && '[&>*:not([data-reading])]:opacity-50')}>
            <RobotOptions choice={choice} detected={detected?.robot} />
            {chosen && <YourBuild chosen={chosen} robot={robot} apply={saveChoice} onConverted={onConverted} />}
            <ControlOptions choice={choice} />
            {mapped && hardware && (
              <ArmMap
                wire={preset.wire}
                links={links}
                hardware={hardware}
                lives={lives}
                checking={choice.checking}
                reading={reading}
                lit={lit}
                onLit={setLit}
                onAssign={(arm, port) => assignArm(preset, arm, port)}
                onRuleOut={(port) => ruleOutPort(preset, port)}
                onConfirm={() => confirmArms(preset)}
                onReread={onReread}
              />
            )}
            <ProofOfLife choice={choice} robotDown={robotDown} guideLink={guideLink} perArm={!mapped} />
            <div ref={refusal}>
              <ErrorNote error={apply.error} />
            </div>
          </div>
        </div>
      )}
    </>
  )

  return children({
    lead,
    body,
    save: {
      unchanged,
      reading: reading || checking,
      failed,
      silent,
      unconfirmed,
      pending: apply.pending !== null,
      blocked:
        !preset ||
        checking ||
        choice.held ||
        choice.endMissing ||
        unconfirmed ||
        apply.pending !== null ||
        (!unchanged && !robotDown),
      run: () => void run(),
      apply: saveChoice,
    },
  })
}

/**
 * Why the robot cannot be changed while it is active, and the way to deactivate it from here: while it runs it holds
 * the CAN interfaces and drives the arms this choice describes, so neither can be read or swapped under it.
 */
function Locked() {
  const robot = useRobot()
  const { stop, stopping } = useRobotRun()
  const phase = robot?.phase
  const canStop = phase === 'up' || phase === 'estopped' || phase === 'failed'
  return (
    <div className="flex flex-wrap items-center gap-4 rounded-md border border-warn bg-warn-bg px-4 py-3" role="status">
      <Lock className="size-5 shrink-0 text-warn" />
      <p className="min-w-0 flex-1 text-sm text-ink">
        <b>Locked while the robot is active.</b> A running robot holds the CAN interfaces and drives the arms chosen
        here, so they can&apos;t be read or changed under it. Deactivate it to change anything here.
      </p>
      <Button variant="dark" size="sm" disabled={!canStop || stopping} onClick={stop}>
        {stopping || phase === 'stopping' ? <Spinner /> : <Square className="size-4 fill-current" />}
        Deactivate
      </Button>
    </div>
  )
}

/** The editor's save, worded alike in the command center's dialog and in Settings. */
export function SaveButton({ save }: { save: EditorParts['save'] }) {
  return (
    <Button variant="dark" size="md" disabled={save.blocked || save.unchanged} onClick={save.run}>
      {save.pending && <Spinner />}
      {save.unconfirmed
        ? 'Confirm the arms to save'
        : save.unchanged
          ? 'Saved'
          : save.failed || save.silent
            ? 'Save anyway'
            : 'Save'}
    </Button>
  )
}
