import { Check, Ellipsis, Save, Undo2 } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'

import { call, client, type RobotStatus } from '@/api/client'
import { useEventLog } from '@/api/robot'
import {
  armPresetLine,
  armPresetsOf,
  byUse,
  changedCount,
  controllerOf,
  freeName,
  gripperPresetLine,
  gripperPresetsOf,
  holdsArmPreset,
  holdsGripperPreset,
  jointNames,
  loadProfiles,
  profilesOf,
  readField,
  sameCalibration,
  sameGrippers,
  savedControllers,
  savedTuning,
  settingsPatch,
  savedWith,
  tunedArms,
  withArmPreset,
  withCalibration,
  withField,
  withGripperPreset,
  withRestPosture,
  type ArmPreset,
  type ArmTuning,
  type ControllerSettings,
  type GripperPreset,
  type TuningField,
  type TuningProfile,
  GRIPPER_FIELDS,
} from '@/api/tuning'
import { updateWorkcell, type WorkcellWire } from '@/api/workcell'
import { ErrorNote } from '@/components/ErrorNote'
import { Button } from '@/components/ui/Button'
import { Card, CardLabel } from '@/components/ui/Card'
import { Dialog } from '@/components/ui/Dialog'
import { InfoTip } from '@/components/ui/InfoTip'
import { Spinner } from '@/components/ui/Spinner'
import { useHealth } from '@/health/context'
import { useAction } from '@/lib/useAction'
import { cn } from '@/lib/utils'

import { armLabel, useLoaded } from '../robot-info/data'
import { ManagePresets, Name } from './ManagePresets'
import { NoWorkcell } from './NoWorkcell'
import { NumberField } from './NumberField'
import {
  ConfirmDialog,
  ControllerPicker,
  Menu,
  ProfileTiles,
  SaveAsDialog,
  SharedDialog,
  Slot,
  type MenuAction,
  type SharedPreset,
} from './ProfileBar'
import { jointLabel } from '@/pages/control/glance'

/** Whether the robot has a loop whose controllers take settings. */
function isLive(robot: RobotStatus | undefined): boolean {
  return robot?.phase === 'up' || robot?.phase === 'homing'
}

// What the IK rest posture is, said behind the info dot beside its column.
const REST_HELP =
  "The posture IK leans each arm toward once the gripper is placed: where its elbow swings. While the clutch is held, the arm leans toward it within a second, as far as the gripper's pose allows."
// What sets the gravity and IK columns apart from the rest, said behind their info dots.
const ROBOTS_OWN = 'The robot’s own, the same under every profile: Save keeps it with the workcell.'

const JOINT_GROUPS: {
  label: string
  columns: { key: 'kp' | 'kd' | 'scale' | 'offset_nm' | 'rest_deg'; label: string; unit: string }[]
}[] = [
  {
    label: 'Gains',
    columns: [
      { key: 'kp', label: 'kp', unit: 'N·m/rad' },
      { key: 'kd', label: 'kd', unit: 'N·m·s/rad' },
    ],
  },
  {
    label: 'Gravity',
    columns: [
      { key: 'scale', label: 'Scale', unit: '×' },
      { key: 'offset_nm', label: 'Offset', unit: 'N·m' },
    ],
  },
  {
    label: 'IK',
    columns: [{ key: 'rest_deg', label: 'Rest', unit: '°' }],
  },
]

/** What a dialog over the page is asking, one at a time. */
type Asking =
  | { what: 'save as' }
  | { what: 'shared'; profile: TuningProfile; shared: SharedPreset[] }
  | { what: 'delete'; profile: TuningProfile }
  | { what: 'restore' }
  | { what: 'presets' }

/**
 * Gains: the tuning one controller runs the arms with, and the profiles that hold it. The tables show what the robot
 * runs, or with the robot down what it starts with: every arm's joint gains and gravity corrections and its gripper's
 * settings. How fast the arms move is Settings › Safety's. A profile is a named tuning, the pair of an arm preset and a
 * gripper preset; picking one stages its numbers into the tables as changes, an edit to a number is a change the same
 * way, and nothing reaches the robot until Apply. Save keeps what the tables show in a profile, the one the robot is
 * on or a new one, and the robot's own calibration with the workcell.
 */
export function Tuning({
  robot,
  saved,
  onSaved,
}: {
  robot: RobotStatus | undefined
  saved: WorkcellWire | null | undefined
  onSaved: () => void
}) {
  const up = isLive(robot)
  const { mode } = useHealth().glance
  const [chosen, setChosen] = useState<string | null>(null)
  const [asking, setAsking] = useState<Asking | null>(null)
  const action = useAction()

  // The controllers the robot holds while it is up, then any other the workcell states a tuning for, which no robot
  // holds now, leader–follower without leader arms: its saved tuning is still there to change.
  const controllers = useMemo(() => {
    const held = up ? (robot?.controllers ?? []) : []
    const stated = saved ? savedControllers(saved) : []
    return byUse([...held, ...stated.filter((name) => !held.includes(name))])
  }, [up, robot?.controllers, saved])
  // The page opens on what the workcell is driven through, which is what an operator tunes.
  const driven = controllerOf(mode?.control)
  const controller =
    chosen !== null && controllers.includes(chosen)
      ? chosen
      : controllers.includes(driven)
        ? driven
        : (controllers[0] ?? null)
  // Whether the chosen controller is one the robot runs now, retuned live; one it does not is set in the workcell.
  const live = up && controller !== null && (robot?.controllers ?? []).includes(controller)
  const upSince = live ? robot?.up_since : null
  // A controller no robot of this workcell holds, leader–follower without leader arms: it has a tuning and no profiles.
  const unheld = !!saved && controller === 'leader_follower' && !saved.robot.arms.some((arm) => arm.role === 'leader')

  // What was read, edited and picked belongs to one controller of one bring-up, which builds the controllers anew:
  // each is kept with the key it was for, and reads as nothing under another.
  const key = `${controller ?? ''}|${upSince ?? ''}`
  // What the controller runs, and whether the workcell holds its calibration, which only the backend can tell: an
  // arm's IK rests where its side puts it, not where its description says.
  const [read, setRead] = useState<{ key: string; settings: ControllerSettings; calibrated: boolean } | null>(null)
  const [edited, setEdited] = useState<{ key: string; tuning: (ArmTuning | null)[] } | null>(null)
  const [pickedProfile, setPickedProfile] = useState<{ key: string; id: number } | null>(null)
  const [noted, setNoted] = useState<{ key: string; note: string } | null>(null)
  const [loadError, setLoadError] = useState<unknown>(null)
  const settings = read?.key === key ? read.settings : null
  const draft = edited?.key === key ? edited.tuning : null
  const picked = pickedProfile?.key === key ? pickedProfile.id : null
  const savedNote = noted?.key === key ? noted.note : null
  const setDraft = (next: (ArmTuning | null)[] | null) => setEdited(next === null ? null : { key, tuning: next })
  const setPicked = (id: number | null) => setPickedProfile(id === null ? null : { key, id })
  const setSavedNote = (note: string | null) => setNoted(note === null ? null : { key, note })

  const running = useCallback(async () => {
    const asked = { params: { path: { controller: controller ?? '' } } }
    const [reply, calibration] = await Promise.all([
      call(client.GET('/api/v1/controllers/{controller}/settings', asked)),
      call(client.GET('/api/v1/controllers/{controller}/settings/calibration', asked)),
    ])
    return { key, settings: reply, calibrated: calibration.saved }
  }, [controller, key])
  const load = useCallback(() => {
    if (!live || controller === null) return
    running().then(
      (next) => {
        setRead(next)
        setLoadError(null)
      },
      (refused: unknown) => setLoadError(refused)
    )
  }, [live, controller, running])
  useEffect(load, [load])

  const loaded = useLoaded(loadProfiles)
  const { reload: reloadProfiles } = loaded
  // Retuned or saved from elsewhere, another page, another operator or a headset button: the profiles are read again,
  // and what runs too, unless this page has changes of its own over it.
  const lastSettingsEvent = useEventLog().find((event) => event.kind === 'settings')
  useEffect(() => {
    reloadProfiles()
    if (lastSettingsEvent !== undefined && draft === null) load()
    // Only a new event asks again; an edit starting or ending does not.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastSettingsEvent, reloadProfiles])

  const profiles = controller === null || unheld ? [] : profilesOf(loaded.value, controller)
  const armPresets = controller === null ? [] : armPresetsOf(loaded.value, controller)
  const gripperPresets = gripperPresetsOf(loaded.value)
  const fitArms = armPresets.filter((preset) => preset.unfit === null)
  const fitGrips = gripperPresets.filter((preset) => preset.fits !== false)
  const active = profiles.find((profile) => profile.active) ?? null
  const armsOf = (profile: TuningProfile | null) => armPresets.find((preset) => preset.id === profile?.arm_preset)
  const gripOf = (profile: TuningProfile | null) =>
    gripperPresets.find((preset) => preset.id === profile?.gripper_preset)
  /** `tuning` with `profile`'s two presets written over it, as a switch to the profile leaves a controller. */
  const over = (tuning: (ArmTuning | null)[], profile: TuningProfile) => {
    const arms = armsOf(profile)
    const grip = gripOf(profile)
    const withArms = arms ? withArmPreset(tuning, arms) : tuning
    return grip ? withGripperPreset(withArms, grip) : withArms
  }

  // What the tables show under any change: what the controller runs, or with it not running what the next Activate
  // starts it with, the workcell's own tuning under the profile it is on.
  const workcellTuning = saved && controller ? savedTuning(saved, controller) : null
  const current = live
    ? settings && withRestPosture(settings)
    : workcellTuning && active?.unfit === null
      ? over(workcellTuning, active)
      : workcellTuning
  const shown = draft ?? current
  const changes = current && draft ? changedCount(current, draft) : 0
  // The profile the page is about: the one picked, staged over what runs, else the one the controller is on.
  const profile = profiles.find((one) => one.id === picked) ?? active
  const switching = profile !== null && profile.id !== active?.id && profile.unfit === null
  // Whether the tables hold more than the picked profile as saved: a number changed over it, or a preset swapped.
  const beyondProfile =
    switching && current !== null && draft !== null && changedCount(over(current, profile), draft) > 0
  const editable = action.pending === null && (live || !up)

  // The two halves of the profile as the tables hold them: the preset whose numbers they are, its own first.
  const ownArms = armsOf(profile)
  const ownGrip = gripOf(profile)
  const hasGripper = (shown ?? []).some((arm) => arm !== null && arm.gripper !== null)
  const heldArms = (tuning: (ArmTuning | null)[]) =>
    ownArms && holdsArmPreset(tuning, ownArms) ? ownArms : fitArms.find((preset) => holdsArmPreset(tuning, preset))
  const heldGrip = (tuning: (ArmTuning | null)[]) =>
    ownGrip && holdsGripperPreset(tuning, ownGrip)
      ? ownGrip
      : fitGrips.find((preset) => holdsGripperPreset(tuning, preset))
  const shownArms = shown ? heldArms(shown) : undefined
  const shownGrip = shown ? heldGrip(shown) : undefined
  /** Whether `tuning` is other than `one` as saved: a half no longer its preset's. A profile with no gripper preset
   * leaves the grippers as the workcell has them, so it is other once they are not. */
  const differsFrom = (tuning: (ArmTuning | null)[], one: TuningProfile) => {
    const arms = armsOf(one)
    const grip = gripOf(one)
    if (arms === undefined || !holdsArmPreset(tuning, arms)) return true
    if (!tuning.some((arm) => arm !== null && arm.gripper !== null)) return false
    return grip ? !holdsGripperPreset(tuning, grip) : workcellTuning !== null && !sameGrippers(tuning, workcellTuning)
  }
  // What Save would keep: with the robot running the controller, what it runs, so changes are applied first.
  const kept = live ? (draft === null && !switching ? current : null) : shown
  const unsaved = kept !== null && profile !== null && profile.unfit === null && differsFrom(kept, profile)
  // The robot's own calibration, no profile's, as the tables hold it and the workcell does not.
  const uncalibrated =
    kept !== null &&
    (live ? read?.calibrated === false : workcellTuning !== null && !sameCalibration(kept, workcellTuning))
  const applyFirst =
    live && (draft !== null || switching) ? 'Apply or discard the changes first: Save keeps what the robot runs' : null

  // A gain past its ceiling is refused here, as Apply would refuse it: the ceiling comes with the robot's bring-up.
  const [pastCeiling, setPastCeiling] = useState<string | null>(null)
  const edit = (armIndex: number, field: TuningField, value: number) => {
    if (current === null) return
    setSavedNote(null)
    const guards = (draft ?? current)[armIndex]?.guards
    const gain = 'joint' in field && (field.key === 'kp' || field.key === 'kd') ? field.key : null
    const ceiling = gain === null || !('joint' in field) ? undefined : guards?.[`max_${gain}`]?.[field.joint]
    if (ceiling !== undefined && value > ceiling) {
      setPastCeiling(
        `${value} is past this ${gain}'s ceiling of ${ceiling}, the most the tick lets it be, set from the gains the robot was activated with; keep it at or under that.`
      )
      return
    }
    setPastCeiling(null)
    stage(withField(draft ?? current, armIndex, field, value))
  }
  /** Shows `next` in the tables as changes over what runs; none, once it is what runs. */
  const stage = (next: (ArmTuning | null)[]) =>
    setDraft(current !== null && changedCount(current, next) === 0 ? null : next)
  const pick = (one: TuningProfile) => {
    if (current === null) return
    setSavedNote(null)
    setPastCeiling(null)
    setPicked(one.id === active?.id ? null : one.id)
    // The profile the controller is on, picked again, is that profile as saved: the way back from a change to it.
    if (one.unfit === null) stage(over(current, one))
    else setDraft(null)
  }
  const discard = () => {
    setDraft(null)
    setPicked(null)
    setPastCeiling(null)
  }
  const done = (note: string | null) => {
    setDraft(null)
    setPicked(null)
    setSavedNote(note)
    setAsking(null)
    reloadProfiles()
  }

  const path = { params: { path: { controller: controller ?? '' } } }
  const switchTo = (id: number) =>
    call(client.POST('/api/v1/tuning/profiles/{profile_id}/apply', { params: { path: { profile_id: id } } }))
  const apply = () =>
    action.run('apply', async () => {
      if (!live) {
        // Nothing runs to retune: the picked profile is the one the next Activate starts on.
        if (profile !== null) await switchTo(profile.id)
        return done(null)
      }
      if (settings === null) return
      if (switching) await switchTo(profile.id)
      if (draft !== null && (!switching || beyondProfile)) {
        const body = settingsPatch(draft, settings)
        await call(client.PATCH('/api/v1/controllers/{controller}/settings', { ...path, body }))
      }
      setRead(await running())
      done(null)
    })

  /** The presets a save to `one` would change that other profiles are made of too. */
  const sharedBy = (one: TuningProfile, tuning: (ArmTuning | null)[]): SharedPreset[] => {
    const nameOf = (id: number) => loaded.value?.profiles.find((other) => other.id === id)?.name ?? `profile ${id}`
    const others = (preset: ArmPreset | GripperPreset) => preset.profiles.filter((id) => id !== one.id).map(nameOf)
    const shared: SharedPreset[] = []
    if (ownArms && heldArms(tuning) === undefined && others(ownArms).length > 0) {
      shared.push({ kind: 'arm', name: ownArms.name, others: others(ownArms) })
    }
    if (hasGripper && ownGrip && heldGrip(tuning) === undefined && others(ownGrip).length > 0) {
      shared.push({ kind: 'gripper', name: ownGrip.name, others: others(ownGrip) })
    }
    return shared
  }

  /**
   * Keeps what the tables show as a profile: in `into`, or in a new one called `name`. Each half that is a preset's
   * numbers already takes that preset; one that is not goes into the profile's own preset, or with `how` `new`, or for
   * a new profile, into a new preset named after the profile. The robot is then on the profile, and its calibration,
   * no profile's, goes into the workcell.
   */
  const keep = (into: TuningProfile | null, name: string, how: 'all' | 'new') =>
    action.run('save', async () => {
      if (kept === null || controller === null) return
      const tuning = tunedArms(kept)
      const own = how === 'all' && into !== null
      let arms = heldArms(kept)?.id
      if (arms === undefined && own && ownArms) {
        const preset = { params: { path: { preset_id: ownArms.id } }, body: { capture: false, tuning } }
        arms = (await call(client.PATCH('/api/v1/tuning/arm-presets/{preset_id}', preset))).id
      }
      if (arms === undefined) {
        const called = freeName(
          armPresets.map((preset) => preset.name),
          name
        )
        arms = (await call(client.POST('/api/v1/tuning/arm-presets', { body: { name: called, controller, tuning } })))
          .id
      }
      let grip = heldGrip(kept)?.id ?? null
      const gripsKept = into !== null && !ownGrip && workcellTuning !== null && sameGrippers(kept, workcellTuning)
      if (!hasGripper || gripsKept) grip = into?.gripper_preset ?? null
      else if (grip === null && own && ownGrip) {
        const preset = { params: { path: { preset_id: ownGrip.id } }, body: { tuning } }
        grip = (await call(client.PATCH('/api/v1/tuning/gripper-presets/{preset_id}', preset))).id
      } else if (grip === null) {
        const called = freeName(
          gripperPresets.map((preset) => preset.name),
          name
        )
        const body = { name: called, controller, tuning }
        grip = (await call(client.POST('/api/v1/tuning/gripper-presets', { body }))).id
      }
      let on = into
      if (into === null) {
        const body = { name, controller, arm_preset: arms, gripper_preset: grip }
        on = await call(client.POST('/api/v1/tuning/profiles', { body }))
      } else if (into.arm_preset !== arms || (into.gripper_preset ?? null) !== grip) {
        const body = { arm_preset: arms, gripper_preset: grip }
        await call(
          client.PATCH('/api/v1/tuning/profiles/{profile_id}', { params: { path: { profile_id: into.id } }, body })
        )
      }
      if (on !== null && !on.active) await switchTo(on.id)
      if (uncalibrated) {
        if (live) await call(client.POST('/api/v1/controllers/{controller}/settings/save-calibration', path))
        else
          await updateWorkcell((now) => savedWith(now, controller, withCalibration(savedTuning(now, controller), kept)))
        onSaved()
      }
      if (live) setRead(await running())
      done(`Saved to ${name}: the robot starts on it at every Activate.`)
    })
  const save = (into: TuningProfile) => {
    const shared = kept === null ? [] : sharedBy(into, kept)
    if (shared.length > 0) setAsking({ what: 'shared', profile: into, shared })
    else void keep(into, into.name, 'all')
  }
  const writeToWorkcell = () =>
    action.run('write', async () => {
      if (controller === null || kept === null) return
      if (live) await call(client.POST('/api/v1/controllers/{controller}/settings/save', path))
      else await updateWorkcell((now) => savedWith(now, controller, kept))
      onSaved()
      done('Written to the workcell: what a program using the SDK starts with, and the robot with no profile.')
    })
  const run = (name: string, request: () => Promise<unknown>) =>
    action.run(name, async () => {
      await request()
      setAsking(null)
      reloadProfiles()
    })

  /**
   * Deletes `one`, and with it each preset it is made of that no other profile is: such a preset was made for it, and
   * left behind would be offered under its name with no profile to go with it. A shipped preset stays.
   */
  const remove = (one: TuningProfile) =>
    run('delete', async () => {
      const own = (preset: ArmPreset | GripperPreset | undefined) =>
        preset !== undefined && !preset.shipped && preset.profiles.every((id) => id === one.id) ? preset : null
      const [arms, grip] = [own(armsOf(one)), own(gripOf(one))]
      await call(client.DELETE('/api/v1/tuning/profiles/{profile_id}', { params: { path: { profile_id: one.id } } }))
      if (arms !== null) {
        await call(
          client.DELETE('/api/v1/tuning/arm-presets/{preset_id}', { params: { path: { preset_id: arms.id } } })
        )
      }
      if (grip !== null) {
        await call(
          client.DELETE('/api/v1/tuning/gripper-presets/{preset_id}', { params: { path: { preset_id: grip.id } } })
        )
      }
      discard()
    })

  if (saved === null) {
    return <NoWorkcell />
  }

  const names = profiles.map((one) => one.name)
  const applyLabel = !live
    ? switching && !beyondProfile
      ? `Start on ${profile.name}`
      : null
    : switching
      ? `Switch to ${profile.name}`
      : `Apply${changes > 0 ? ` ${changes} ${changes === 1 ? 'change' : 'changes'}` : ''}`
  const applyable = live ? changes > 0 || switching : switching && !beyondProfile
  const busy = action.pending !== null
  const standing = (one: TuningProfile) => {
    if (one.id === picked && one.id !== active?.id) return { text: 'Staged', on: false }
    if (one.id !== active?.id) return null
    const changed = current !== null && one.unfit === null && differsFrom(current, one)
    return { text: `${live ? 'Running' : 'Starts here'}${changed ? ', changed' : ''}`, on: true }
  }
  const where = live ? 'runs' : 'is what the next Activate starts with'
  const state =
    profile === null
      ? `On no profile: the workcell’s own tuning ${where}. Pick a profile, or save these numbers as one.`
      : profile.unfit !== null
        ? `Not for this robot: ${profile.unfit}.`
        : switching
          ? live
            ? 'Staged: its numbers are below as changes, and nothing reaches the robot until you switch.'
            : 'Staged: its numbers are below. The robot starts on it once you say so.'
          : current !== null && differsFrom(current, profile)
            ? live
              ? 'Running, with changes not saved to it: Save keeps them, else the next Activate starts without them.'
              : 'The next Activate starts on it.'
            : live
              ? 'Running on the robot, and what every Activate starts on.'
              : 'The next Activate starts on it.'
  const menu: MenuAction[] = [
    ...(profile === null
      ? []
      : [
          {
            label: 'Duplicate',
            about: 'Another profile made of the same two presets.',
            onPick: () =>
              void run('duplicate', () => {
                const body = {
                  name: freeName(names, `${profile.name} copy`),
                  controller: profile.controller,
                  arm_preset: profile.arm_preset,
                  gripper_preset: profile.gripper_preset ?? null,
                }
                return call(client.POST('/api/v1/tuning/profiles', { body }))
              }),
          },
        ]),
    {
      label: 'Write to workcell',
      about: 'What a program using the SDK starts with, and the robot when it is on no profile.',
      why: kept === null ? applyFirst : null,
      onPick: () => void writeToWorkcell(),
    },
    {
      label: 'Manage presets…',
      about: 'Rename and delete what profiles are made of.',
      onPick: () => setAsking({ what: 'presets' }),
    },
    {
      label: 'Restore shipped profiles',
      about: 'Low, Medium and High, back as they shipped.',
      onPick: () => setAsking({ what: 'restore' }),
    },
    ...(profile === null
      ? []
      : [{ label: `Delete ${profile.name}`, danger: true, onPick: () => setAsking({ what: 'delete', profile }) }]),
  ]
  const errorNote = <ErrorNote error={action.error} />

  return (
    <div className="flex flex-col gap-4">
      <Card className="gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <CardLabel>Profile</CardLabel>
          <ControllerPicker
            controllers={controllers}
            controller={controller}
            driving={up ? (robot?.active ?? null) : null}
            blocked={changes > 0 ? 'Apply or discard the changes first' : null}
            onPick={(name) => {
              setChosen(name)
              setAsking(null)
            }}
          />
        </div>
        {unheld ? (
          <p className="max-w-[110ch] text-sm leading-5 text-muted">
            This workcell has no leader arms, so no robot of it runs this controller and it has no profiles: what is set
            here is the workcell’s, kept for one that does.{' '}
            {up ? 'Deactivate to change it: the workcell takes a change to it only while the robot is down.' : ''}
          </p>
        ) : (
          <>
            <ProfileTiles
              profiles={profiles}
              shown={profile?.id ?? null}
              standing={standing}
              disabled={busy || current === null}
              onPick={pick}
              onNew={() => setAsking({ what: 'save as' })}
            />
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              {profile === null ? (
                <span className="font-semibold">No profile</span>
              ) : (
                <Name
                  name={profile.name}
                  disabled={busy}
                  onRename={(name) =>
                    void run('rename', () =>
                      call(
                        client.PATCH('/api/v1/tuning/profiles/{profile_id}', {
                          params: { path: { profile_id: profile.id } },
                          body: { name },
                        })
                      )
                    )
                  }
                />
              )}
              <span className={cn('min-w-0 flex-1 text-sm', profile?.unfit ? 'text-bad-ink' : 'text-muted')}>
                {state}
              </span>
              <Menu
                label="More for this profile"
                trigger={
                  <Button variant="ghost" size="icon" disabled={busy}>
                    <Ellipsis className="size-5" />
                  </Button>
                }
                actions={menu}
              />
            </div>
            {profile !== null && profile.unfit === null && shown !== null && (
              <div className="grid gap-2 md:grid-cols-2">
                <Slot
                  label="Arms"
                  name={`${profile.name} arm preset`}
                  value={shownArms?.id ?? null}
                  options={fitArms}
                  unheld={ownArms ? `${ownArms.name}, changed` : 'No preset'}
                  line={shownArms ? armPresetLine(shownArms) : 'Numbers of no preset yet: Save keeps them.'}
                  disabled={!editable}
                  onPick={(id) => {
                    const preset = fitArms.find((one) => one.id === id)
                    if (preset) stage(withArmPreset(shown, preset))
                  }}
                />
                {hasGripper && (
                  <Slot
                    label="Gripper"
                    name={`${profile.name} gripper preset`}
                    value={shownGrip?.id ?? null}
                    options={fitGrips}
                    unheld={ownGrip ? `${ownGrip.name}, changed` : 'No preset'}
                    line={shownGrip ? gripperPresetLine(shownGrip) : 'Numbers of no preset yet: Save keeps them.'}
                    disabled={!editable}
                    onPick={(id) => {
                      const preset = fitGrips.find((one) => one.id === id)
                      if (preset) stage(withGripperPreset(shown, preset))
                    }}
                  />
                )}
              </div>
            )}
          </>
        )}
        <div
          className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-line pt-4 md:flex-nowrap"
          data-testid="tuning-actions"
        >
          <span className={cn('min-w-0 flex-1 text-sm', changes > 0 ? 'font-semibold' : 'text-muted')}>
            {changes > 0
              ? `${changes} ${changes === 1 ? 'change' : 'changes'}${live ? ', not on the robot yet' : ''}`
              : live
                ? 'Nothing reaches the robot until Apply.'
                : up
                  ? ''
                  : 'What the next Activate starts with.'}
          </span>
          <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
            <Button variant="quiet" size="sm" disabled={(changes === 0 && picked === null) || busy} onClick={discard}>
              <Undo2 className="size-4" />
              Discard
            </Button>
            {unheld ? (
              <Button
                variant="dark"
                size="sm"
                disabled={changes === 0 || up || busy}
                onClick={() => void writeToWorkcell()}
              >
                {action.pending === 'write' ? <Spinner className="size-4" /> : <Save className="size-4" />}
                Save{changes > 0 ? ` ${changes} ${changes === 1 ? 'change' : 'changes'}` : ''} to workcell
              </Button>
            ) : (
              <>
                {applyLabel !== null && (
                  <Button variant="primary" size="sm" disabled={!applyable || busy} onClick={() => void apply()}>
                    {action.pending === 'apply' ? <Spinner className="size-4" /> : <Check className="size-4" />}
                    {applyLabel}
                  </Button>
                )}
                {profile !== null && profile.unfit === null && (
                  <Button
                    variant="dark"
                    size="sm"
                    disabled={kept === null || !(unsaved || uncalibrated) || busy}
                    title={
                      applyFirst ??
                      (unsaved || uncalibrated ? undefined : `${profile.name} holds these numbers already`)
                    }
                    onClick={() => save(profile)}
                  >
                    {action.pending === 'save' ? <Spinner className="size-4" /> : <Save className="size-4" />}
                    Save to {profile.name}
                  </Button>
                )}
                <Button
                  variant="quiet"
                  size="sm"
                  disabled={kept === null || busy}
                  title={applyFirst ?? undefined}
                  onClick={() => setAsking({ what: 'save as' })}
                >
                  Save as new profile…
                </Button>
              </>
            )}
          </div>
        </div>
        {savedNote && (
          <p className="flex items-center gap-2 text-sm font-medium text-ok-ink">
            <Check className="size-4" />
            {savedNote}
          </p>
        )}
        {pastCeiling !== null && <p className="text-sm text-warn">{pastCeiling}</p>}
        {asking === null && <ErrorNote error={action.error ?? loadError ?? loaded.error} />}
      </Card>
      <Dialog open={asking !== null} onOpenChange={(open) => !open && setAsking(null)}>
        {asking?.what === 'save as' && (
          <SaveAsDialog
            taken={names}
            suggested={profile === null ? '' : freeName(names, `${profile.name} copy`)}
            about={
              kept === null
                ? (applyFirst ?? '')
                : 'The numbers below, under a name of their own. A half that is an existing preset’s numbers uses that preset; the rest is saved as a new one.'
            }
            pending={busy || kept === null}
            error={errorNote}
            onSave={(name) => void keep(null, name, 'new')}
          />
        )}
        {asking?.what === 'shared' && (
          <SharedDialog
            profile={asking.profile.name}
            shared={asking.shared}
            pending={busy}
            error={errorNote}
            onSave={(how) => void keep(asking.profile, asking.profile.name, how)}
          />
        )}
        {asking?.what === 'delete' && (
          <ConfirmDialog
            title={`Delete ${asking.profile.name}?`}
            about={`The profile goes, and with it any preset only it is made of; one another profile uses stays.${asking.profile.active ? ' The robot stays tuned as it is, on no profile.' : ''}${asking.profile.shipped ? ' Restore shipped profiles brings it back.' : ''}`}
            confirm="Delete"
            danger
            pending={busy}
            error={errorNote}
            onConfirm={() => void remove(asking.profile)}
          />
        )}
        {asking?.what === 'restore' && (
          <ConfirmDialog
            title="Restore the shipped profiles?"
            about="Low, Medium and High, and the presets they are made of, go back to what ships, for every controller: any change made to them is lost. Your own profiles and presets are left alone."
            confirm="Restore"
            pending={busy}
            error={errorNote}
            onConfirm={() => void run('restore', () => call(client.POST('/api/v1/tuning/shipped/restore')))}
          />
        )}
        {asking?.what === 'presets' && controller !== null && (
          <ManagePresets
            controller={controller}
            profiles={loaded.value?.profiles ?? []}
            armPresets={armPresets}
            gripperPresets={gripperPresets}
            onChanged={reloadProfiles}
          />
        )}
      </Dialog>
      {shown === null && live && loadError === null && <p className="px-1 text-muted">Reading the settings…</p>}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,560px),1fr))] gap-4">
        {shown?.map((arm, armIndex) =>
          arm === null ? null : (
            <ArmCard
              key={armIndex}
              title={saved ? armLabel(saved, saved.robot.arms[armIndex]?.name ?? '') : `Arm ${armIndex + 1}`}
              arm={arm}
              leader={saved?.robot.arms[armIndex]?.role === 'leader'}
              before={current?.[armIndex] ?? null}
              names={jointNames(saved, armIndex, arm.joints.length)}
              editable={editable}
              onEdit={(field, value) => edit(armIndex, field, value)}
            />
          )
        )}
      </div>
    </div>
  )
}

// The gripper's motor gains, set apart from its grip settings: a last resort, where the grip settings are the first.
const MOTOR_GAINS = new Set(['kp', 'kd'])

function ArmCard({
  title,
  arm,
  leader,
  before,
  names,
  editable,
  onEdit,
}: {
  title: string
  arm: ArmTuning
  /** A leader arm, whose handle is held by hand: no gripper to tune. */
  leader: boolean
  before: ArmTuning | null
  names: string[]
  editable: boolean
  onEdit: (field: TuningField, value: number) => void
}) {
  const changed = (field: TuningField) => before !== null && readField(before, field) !== readField(arm, field)
  // The IK group only where the controller solves IK for an arm with a joint to spare, whose elbow can swing.
  const groups = JOINT_GROUPS.filter(
    (group) => group.label !== 'IK' || (arm.rest_deg !== undefined && arm.joints.length > 6)
  )
  const columns = groups.flatMap((group) => group.columns)
  const gripperField = (entry: (typeof GRIPPER_FIELDS)[number]) => {
    const field: TuningField = { gripper: entry.key }
    return (
      <div key={entry.key} className="flex flex-col gap-1">
        <span className="flex items-center gap-1 text-[13px] font-semibold whitespace-nowrap">
          {entry.label} <span className="font-normal text-muted">{entry.unit}</span>
          <InfoTip>{entry.help}</InfoTip>
        </span>
        <NumberField
          label={`gripper ${entry.label}`}
          value={readField(arm, field)}
          changed={changed(field)}
          disabled={!editable}
          onCommit={(value) => onEdit(field, value)}
        />
      </div>
    )
  }
  return (
    <Card className="gap-4">
      <span className="text-lg font-semibold">{title}</span>
      <table className="w-full table-fixed border-separate border-spacing-x-1.5 border-spacing-y-1 text-sm">
        <colgroup>
          <col className="w-[4.5rem]" />
          {columns.map((column) => (
            <col key={column.key} />
          ))}
        </colgroup>
        <thead>
          <tr className="text-[13px] text-muted">
            <th />
            {groups.map((group) => (
              <th
                key={group.label}
                colSpan={group.columns.length}
                className="border-b border-line pb-1 text-center font-semibold text-ink"
              >
                <span className="inline-flex items-center gap-1">
                  {group.label}
                  {group.label === 'IK' && (
                    <InfoTip>
                      {REST_HELP} {ROBOTS_OWN}
                    </InfoTip>
                  )}
                  {group.label === 'Gravity' && <InfoTip>{ROBOTS_OWN}</InfoTip>}
                </span>
              </th>
            ))}
          </tr>
          <tr className="text-[13px] text-muted">
            <th className="text-left font-semibold">Joint</th>
            {columns.map((column) => (
              <th key={column.key} className="text-right font-semibold whitespace-nowrap">
                {column.label} <span className="font-normal">{column.unit}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {arm.joints.map((_, joint) => (
            <tr key={joint}>
              <td className="truncate font-mono text-[13px]" title={names[joint]}>
                {jointLabel(names[joint] ?? '')}
              </td>
              {columns.map((column) => {
                const field: TuningField = { joint, key: column.key }
                const ceiling =
                  column.key === 'kp'
                    ? arm.guards?.max_kp?.[joint]
                    : column.key === 'kd'
                      ? arm.guards?.max_kd?.[joint]
                      : undefined
                const capped = ceiling !== undefined && Number.isFinite(ceiling)
                return (
                  <td key={column.key} className="relative">
                    <NumberField
                      label={`${names[joint]} ${column.label}`}
                      value={readField(arm, field)}
                      changed={changed(field)}
                      disabled={!editable}
                      onCommit={(value) => onEdit(field, value)}
                      className={capped ? 'pl-14' : undefined}
                    />
                    {capped && (
                      <span
                        className="pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-[11px] text-subtle"
                        title="The ceiling the tick clamps this gain to"
                      >
                        ≤ {ceiling}
                      </span>
                    )}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {!leader && arm.gripper !== null && (
        <div className="flex flex-col gap-2 border-t border-line pt-3">
          <span className="text-[13px] font-semibold text-ink">Gripper</span>
          <div className="grid grid-cols-2 gap-x-3 gap-y-2.5 sm:grid-cols-4">
            {GRIPPER_FIELDS.filter((entry) => !MOTOR_GAINS.has(entry.key)).map((entry) => gripperField(entry))}
          </div>
          <div className="mt-1 flex flex-col gap-2 rounded-md border border-dashed border-line-strong bg-surface/50 px-3 py-2.5">
            <span className="text-[12px] font-semibold tracking-wide text-muted uppercase">Motor gains</span>
            {/* Two fields of the four columns the settings above fill, and beside them why to leave them be. */}
            <div className="grid grid-cols-2 items-end gap-x-3 gap-y-2.5 sm:grid-cols-4">
              {GRIPPER_FIELDS.filter((entry) => MOTOR_GAINS.has(entry.key)).map((entry) => gripperField(entry))}
              <p className="col-span-2 text-[13px] leading-[18px] text-ink-2">
                The gripper motor&rsquo;s own gains. The defaults suit nearly every gripper: change the settings above
                first, and these only as a last resort.
              </p>
            </div>
          </div>
        </div>
      )}
    </Card>
  )
}
