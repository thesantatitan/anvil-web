import { CircleHelp } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import {
  arrangementLabel,
  CONTROLS,
  familyLabel,
  OPENYAM_MOUNTS,
  REMOTE_CONTROLLERS,
  POLICY,
  SOURCES,
  versionLabel,
  type Control,
  type Mode,
  type RemoteController,
} from '@/api/workcell'
import { Dialog, DialogContent, DialogTrigger } from '@/components/ui/Dialog'
import { Select } from '@/components/ui/Select'
import { Switch } from '@/components/ui/Switch'
import { useHostLimits } from '@/api/robot'
import { sceneCopy, STAND } from '@/api/scenes'
import { cn } from '@/lib/utils'
import { AgentNote, RemoteInstructions, SENDING } from '@/pages/control/RemoteHelp'

import { EndEffectorOptions } from './EndEffectorOptions'
import { levels, pickRobot, type RobotChange } from './robotChoice'
import type { ModeChoice } from './useModeChoice'

function optionClass(selected: boolean) {
  return cn(
    'flex min-h-19 cursor-pointer flex-col gap-1 rounded-md border-2 px-4 py-3 text-left disabled:cursor-not-allowed disabled:opacity-40',
    selected ? 'border-ink bg-card' : 'border-surface bg-surface hover:border-line-strong'
  )
}

/** Whether Activate brings the robot up in the sim, in which scene, or on the hardware: `detectedSim` the sim where no
 * motor answered, the hardware where one did, `null` with no survey read. The hardware is out of reach on a host that
 * cannot drive it, saying why in place of what it is. */
export function SourceOptions({ choice, detectedSim = null }: { choice: ModeChoice; detectedSim?: boolean | null }) {
  const { sim, setSim } = choice
  const noHardware = useHostLimits().hardware
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-semibold text-muted">Runs on</h3>
      <div className="grid grid-cols-2 gap-2.5">
        {SOURCES.map((option) => {
          const unavailable = option.sim ? null : noHardware
          return (
            <div key={option.label} className={cn(optionClass(option.sim === sim), 'relative')}>
              <button
                type="button"
                aria-pressed={option.sim === sim}
                aria-label={option.label}
                className="absolute inset-0 cursor-pointer rounded-md disabled:cursor-not-allowed"
                disabled={unavailable !== null}
                onClick={() => setSim(option.sim)}
              />
              <span
                className={cn(
                  'pointer-events-none flex items-center gap-2 text-[17px] font-semibold',
                  unavailable !== null && 'opacity-40'
                )}
              >
                {option.label}
                {option.sim === detectedSim && (
                  <span
                    className="size-1.5 rounded-full bg-accent"
                    title={option.sim ? 'Nothing answers on CAN' : 'Motors answer on CAN'}
                  />
                )}
              </span>
              <span
                className={cn('pointer-events-none text-[13px]', unavailable === null ? 'text-muted' : 'text-warn')}
              >
                {unavailable ?? option.description}
              </span>
              {option.sim && <SceneSelect choice={choice} />}
            </div>
          )
        })}
      </div>
    </section>
  )
}

/** The robots the presets cover, by family and then its version and arrangement, and what the followers end in. What
 * the buses `detected` is marked at each level while the hardware is chosen; every level stays the operator's to
 * change. */
export function RobotOptions({ choice, detected }: { choice: ModeChoice; detected?: string | null }) {
  const { robots, chosenRobot, setRobot, control, drives, sim, presetOf } = choice
  const chosen = robots.find((robot) => robot.robot === chosenRobot)
  // What the buses carry says nothing about the robot a sim stands up.
  const found = sim ? undefined : robots.find((robot) => robot.robot === detected)
  // The robot each family was on when it was last left, which its card stands for until it is chosen again.
  const [leftOn, setLeftOn] = useState<Record<string, string>>({})
  const go = (to: Mode) => {
    if (chosen) setLeftOn({ ...leftOn, [chosen.family]: chosen.robot })
    setRobot(to.robot)
  }
  return (
    <>
      <section className="flex flex-col gap-2">
        <h3 className="text-sm font-semibold text-muted">Robot</h3>
        <div className="grid grid-cols-2 gap-2.5">
          {[...new Set(robots.map((robot) => robot.family))].map((name) => {
            const selected = name === chosen?.family
            // The robot this card stands for: the chosen one, else the one it was left on, else where choosing the
            // family would land.
            const shown = selected
              ? chosen
              : (robots.find((robot) => robot.robot === leftOn[name]) ??
                pickRobot(robots, chosen, { family: name }, found))
            if (!shown) return null
            const family = robots.filter((robot) => robot.family === name)
            const pick = (change: RobotChange) => {
              const picked = pickRobot(robots, shown, change, found)
              if (picked) go(picked)
            }
            const versions = levels(family, (robot) => robot.version)
            const arrangements = levels(
              family.filter((robot) => robot.version === shown.version),
              (robot) => robot.followers
            )
            return (
              <div key={name} className={cn(optionClass(selected), 'relative gap-3')}>
                <button
                  type="button"
                  aria-pressed={selected}
                  aria-label={familyLabel(name)}
                  className="absolute inset-0 cursor-pointer rounded-md disabled:cursor-not-allowed"
                  onClick={() => go(shown)}
                />
                <span className="pointer-events-none flex flex-col gap-1">
                  <span className="flex items-center justify-between gap-2">
                    <span className="text-[17px] font-semibold">{familyLabel(name)}</span>
                    {name === found?.family && (
                      <span className="rounded-[6px] bg-ink px-2 py-0.5 text-xs font-semibold text-white">
                        Detected on CAN
                      </span>
                    )}
                  </span>
                  <span className="text-[13px] text-muted">
                    {(presetOf(shown.robot, drives === 'policy' ? null : control) ?? presetOf(shown.robot, 'quest'))
                      ?.mode.robotDescription ?? shown.robotDescription}
                  </span>
                </span>
                {(versions.length > 1 || arrangements.length > 1) && (
                  <span className="relative flex flex-wrap items-end gap-x-4 gap-y-2">
                    {versions.length > 1 && (
                      <Chips
                        label={`${familyLabel(name)} version`}
                        caption={name === 'openyam' ? 'Base plate' : undefined}
                        captionTitle="Mount the base plate whichever way suits your table, then pick that here"
                        selected={selected}
                        options={versions.map((version) => ({
                          id: version,
                          ...chipLabel(name, version),
                          detected: found?.family === name && found.version === version,
                        }))}
                        chosen={shown.version}
                        onChoose={(version) => pick({ version })}
                      />
                    )}
                    {arrangements.length > 1 && (
                      <Chips
                        label={`${familyLabel(name)} arms`}
                        caption="Arms"
                        selected={selected}
                        options={arrangements.map((followers) => ({
                          id: followers,
                          label: arrangementLabel(followers),
                          detected:
                            found?.family === name && found.version === shown.version && found.followers === followers,
                        }))}
                        chosen={shown.followers}
                        onChoose={(followers) => pick({ followers })}
                      />
                    )}
                  </span>
                )}
              </div>
            )
          })}
        </div>
      </section>
      <EndEffectorOptions choice={choice} />
    </>
  )
}

/** The sim's scene, in the Sim card: choosing one chooses the sim too. */
function SceneSelect({ choice }: { choice: ModeChoice }) {
  const { scenes, scene, setScene, setSim } = choice
  const stand = Boolean(choice.preset?.wire.robot.stand)
  return (
    <span className="relative mt-1.5 flex flex-col gap-1">
      <Select
        label="Scene"
        prefix="Scene"
        value={scene ?? STAND}
        options={[null, ...scenes].map((name) => ({ value: name ?? STAND, ...sceneCopy(name, stand) }))}
        onChange={(next) => {
          setSim(true)
          setScene(next === STAND ? null : next)
        }}
      />
      <span className="pointer-events-none text-[13px] text-muted">{sceneCopy(scene, stand).description}</span>
    </span>
  )
}

/** How the arms are controlled once the robot is up: a teleop control, or a deployed policy, each a card, the policy's
 * carrying DAgger, a person stepping in to correct it, and while it is on, the teleop they step in with. */
export function ControlOptions({ choice }: { choice: ModeChoice }) {
  const { chosenRobot, control, setControl, drives, setDrives, dagger, presetOf } = choice
  const chosen = drives === 'teleop' ? control : POLICY.id
  const teleops = CONTROLS.filter((option) => presetOf(chosenRobot, option.id) !== undefined)
  const teleopCard = (option: (typeof CONTROLS)[number]) => {
    const exists = presetOf(chosenRobot, option.id) !== undefined
    return (
      <button
        key={option.id}
        type="button"
        aria-pressed={option.id === chosen}
        disabled={!exists}
        title={exists ? undefined : 'No preset drives this robot this way'}
        className={optionClass(option.id === chosen)}
        onClick={() => {
          setControl(option.id)
          setDrives('teleop')
        }}
      >
        <span className="text-[17px] font-semibold">{option.label}</span>
        <span className="text-[13px] text-muted">
          {exists ? option.description : 'No preset drives this robot this way'}
        </span>
      </button>
    )
  }
  return (
    <section className="@container flex flex-col gap-2">
      <h3 className="text-sm font-semibold text-muted">Control</h3>
      <div className="grid grid-cols-2 gap-2.5 @3xl:grid-cols-4">
        {teleopCard(CONTROLS[0]!)}
        {teleopCard(CONTROLS[1]!)}
        <PolicyCard
          selected={chosen === POLICY.id}
          onSelect={() => drives === 'teleop' && setDrives(dagger ? 'both' : 'policy')}
          dagger={dagger}
          onDagger={(on) => {
            if (on && !teleops.some((option) => option.id === control)) setControl(teleops[0]!.id)
            setDrives(on ? 'both' : 'policy')
          }}
          teleops={teleops}
          control={control}
          onControl={setControl}
        />
        {teleopCard(CONTROLS[2]!)}
      </div>
    </section>
  )
}

/** Deploy a policy, as a card, with DAgger switched at its foot, which chooses the policy too, and while it is on the
 * teleop to intervene with. */
function PolicyCard({
  selected,
  onSelect,
  dagger,
  onDagger,
  teleops,
  control,
  onControl,
}: {
  selected: boolean
  onSelect: () => void
  dagger: boolean
  onDagger: (on: boolean) => void
  teleops: (typeof CONTROLS)[number][]
  control: Control
  onControl: (control: Control) => void
}) {
  return (
    <div className={cn(optionClass(selected), 'relative pr-10')}>
      <button
        type="button"
        aria-pressed={selected}
        aria-label={POLICY.label}
        className="absolute inset-0 cursor-pointer rounded-md"
        onClick={onSelect}
      />
      <span className="pointer-events-none text-[17px] font-semibold">{POLICY.label}</span>
      <span className="pointer-events-none text-[13px] text-muted">{POLICY.description}</span>
      <PolicyHelp />
      {teleops.length > 0 && (
        <span className="relative -mr-6 mt-auto flex flex-col gap-1.5 border-t border-line pt-2">
          <label
            className="flex cursor-pointer items-center justify-between gap-2 text-[13px] font-semibold"
            title="Step in to correct the policy whenever it goes wrong; each intervention is marked in the episode"
          >
            DAgger
            <Switch
              checked={dagger}
              onCheckedChange={onDagger}
              aria-label="DAgger"
              className="h-6 w-10 p-0.5 [&>span]:size-5 [&>span[data-state=checked]]:translate-x-4"
            />
          </label>
          {selected && dagger && (
            <span className="flex flex-col gap-1">
              <span className="text-[12px] text-muted">Intervene with</span>
              <Select
                label="Intervene with"
                size="sm"
                value={control}
                options={teleops.map((option) => ({ value: option.id, ...option }))}
                onChange={onControl}
              />
            </span>
          )}
        </span>
      )}
    </div>
  )
}

/** How to deploy a policy, from a question mark on its card: each controller's command, and how to send them. */
function PolicyHelp() {
  const [remote, setRemote] = useState<RemoteController>('ee_pose')
  return (
    <Dialog>
      <DialogTrigger asChild>
        <button
          type="button"
          aria-label="How to deploy a policy"
          title="How to deploy a policy"
          className="absolute top-2 right-2 flex size-8 cursor-pointer items-center justify-center rounded-sm text-muted hover:bg-surface-2 hover:text-ink"
        >
          <CircleHelp className="size-4.5" />
        </button>
      </DialogTrigger>
      <DialogContent title="Deploying a policy" description={SENDING} className="max-w-160">
        <AgentNote />
        <section className="flex flex-col gap-2">
          <h3 className="text-sm font-semibold text-muted">What your model commands</h3>
          <div className="grid grid-cols-3 gap-2.5">
            {REMOTE_CONTROLLERS.map((option) => (
              <button
                key={option.id}
                type="button"
                aria-pressed={option.id === remote}
                className={optionClass(option.id === remote)}
                onClick={() => setRemote(option.id)}
              >
                <span className="text-[15px] font-semibold">{option.label}</span>
                <span className="text-[13px] text-muted">{option.description}</span>
              </button>
            ))}
          </div>
        </section>
        <RemoteInstructions controller={remote} />
        <span className="text-[14px] text-muted">
          The Control tab shows the same under the view once this mode is saved, with a box to send one command by hand.
        </span>
      </DialogContent>
    </Dialog>
  )
}

/** A version as its chip says it: by its mount, where the family's versions are mounts, which the preview shows. */
function chipLabel(family: string, version: number): { label: string } {
  const mount = family === 'openyam' ? OPENYAM_MOUNTS.find((found) => found.version === version) : undefined
  return { label: mount ? mount.short : (versionLabel(family, version) ?? String(version)) }
}

/** One level of a robot card's choice as a compact segmented control, sized to its options; a dot marks the one the
 *  buses detected. On a card not chosen, a click chooses that family with it. */
function Chips({
  label,
  caption,
  captionTitle,
  selected,
  options,
  chosen,
  onChoose,
}: {
  label: string
  /** What the options choose, said above them where their own words leave it unclear. */
  caption?: string
  captionTitle?: string
  selected: boolean
  options: { id: number; label: string; icon?: ReactNode; detected: boolean }[]
  chosen: number
  onChoose: (id: number) => void
}) {
  const group = (
    <span
      role="group"
      aria-label={label}
      className={cn('inline-flex gap-0.5 rounded-[9px] p-0.5', selected ? 'bg-surface' : 'bg-line/60')}
    >
      {options.map((option) => {
        const on = option.id === chosen
        return (
          <button
            key={option.id}
            type="button"
            aria-pressed={selected && on}
            onClick={() => onChoose(option.id)}
            title={option.detected ? 'Detected on CAN' : undefined}
            className={cn(
              'flex h-7 cursor-pointer items-center gap-1.5 rounded-[7px] px-2.5 text-[13px] whitespace-nowrap disabled:cursor-not-allowed',
              on
                ? 'bg-card font-semibold text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08),0_0_0_0.5px_rgb(0_0_0/0.05)]'
                : 'font-medium text-muted hover:text-ink'
            )}
          >
            {option.icon}
            {option.label}
            {option.detected && <span className="size-1.5 rounded-full bg-accent" />}
          </button>
        )
      })}
    </span>
  )
  if (caption === undefined) return group
  return (
    <span className="flex flex-col items-start gap-1">
      <span title={captionTitle} className="px-1 text-[11px] font-semibold tracking-wide text-muted uppercase">
        {caption}
      </span>
      {group}
    </span>
  )
}
