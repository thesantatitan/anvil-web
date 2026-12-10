import { call, client, type Schemas } from '@/api/client'
import { defaultMode, updateWorkcell, type CameraConfig } from '@/api/workcell'

/**
 * One camera the editor offers: a device on this box, one the workcell names, or in the sim one of the robot's camera
 * links with no device at all; and whether it is in the workcell.
 */
export interface CameraPick {
  /** What the editor tells it apart by: its device, or `link:<link>` for one on a link and no device. */
  key: string
  device: string
  deviceName: string | null
  /** The camera's own serial, the same at any port; `null` where its device gives none or it is not plugged in. */
  serial: string | null
  /** The USB link its device came up at; unknown for one not plugged in, or in the sim. */
  usbLink: Schemas['UsbLink']
  name: string
  role: Schemas['CameraRole']
  /** The robot link it rides on, which the sim renders as it; `null` on none. */
  link: string | null
  lens: Schemas['Lens']
  included: boolean
  plugged: boolean
  /** The mode it streams; `null` for a device new to the workcell until someone picks one, so saving takes its default. */
  mode: Schemas['Mode'] | null
  /** The camera's own settings written when it opens. */
  controls: Record<string, number> | undefined
}

/** What tells a pick apart: its device, or its link where it has no device. */
export function keyOf(device: string, link: string | null): string {
  return device !== '' ? device : `link:${link ?? ''}`
}

/** Whether `device` is the one `saved` names, by its own path or another that reaches it now, as `/dev/video2`. */
function reaches(device: Schemas['VideoDevice'], saved: string): boolean {
  return device.device === saved || device.aliases.includes(saved)
}

/**
 * Every camera the workcell names, at its device's path when plugged in so saving moves it onto its port, then every
 * device on this box it does not, out of the workcell until someone adds it, each named `cam0`, `cam1`… in the order
 * the box lists them, then each of `simLinks`, the robot's camera links while the sim is chosen, that no
 * camera of the workcell rides on, named after the link and on no device: the sim renders the link, and needs none.
 */
export function initialPicks(
  devices: Schemas['VideoDevice'][],
  saved: CameraConfig[],
  simLinks: string[] = []
): CameraPick[] {
  const kept: CameraPick[] = saved.map((camera) => {
    const device = devices.find((found) => reaches(found, camera.device))
    return {
      key: keyOf(device?.device ?? camera.device, camera.link),
      device: device?.device ?? camera.device,
      deviceName: device?.name ?? null,
      serial: device?.serial ?? null,
      usbLink: device?.usb_link ?? 'unknown',
      name: camera.name,
      role: camera.role,
      link: camera.link,
      lens: camera.lens,
      included: true,
      plugged: device !== undefined,
      mode: camera.mode,
      controls: camera.controls,
    }
  })
  const names = new Set(saved.map((camera) => camera.name))
  let number = 0
  const added = devices
    .filter((device) => !saved.some((camera) => reaches(device, camera.device)))
    .map((device): CameraPick => {
      while (names.has(`cam${number}`)) number++
      const name = `cam${number}`
      names.add(name)
      return {
        key: device.device,
        device: device.device,
        deviceName: device.name,
        serial: device.serial ?? null,
        usbLink: device.usb_link,
        name,
        role: 'scene',
        link: null,
        lens: 'standard',
        included: false,
        plugged: true,
        mode: null,
        controls: undefined,
      }
    })
  const links = simLinks
    .filter((link) => !saved.some((camera) => camera.link === link))
    .map((link): CameraPick => {
      let name = link
      while (names.has(name)) name = `${link}_${number++}`
      names.add(name)
      return {
        key: keyOf('', link),
        device: '',
        deviceName: null,
        serial: null,
        usbLink: 'unknown',
        name,
        role: roleOf(link),
        link,
        lens: 'standard',
        included: false,
        plugged: false,
        mode: null,
        controls: undefined,
      }
    })
  return [...kept, ...added, ...links]
}

/** Why the picks cannot be saved: a name left empty or used twice; `null` when they can. */
export function namesProblem(picks: CameraPick[]): string | null {
  const names = picks.filter((pick) => pick.included).map((pick) => pick.name.trim())
  if (names.some((name) => name === '')) return 'Every camera needs a name.'
  const twice = names.find((name, index) => names.indexOf(name) !== index)
  return twice === undefined ? null : `Two cameras are called ${twice}.`
}

/** The workcell's cameras the picks make, a camera whose mode nobody picked taking `modeOf` its device. */
export function camerasOf(picks: CameraPick[], modeOf: (device: string) => Schemas['Mode']): CameraConfig[] {
  return picks
    .filter((pick) => pick.included)
    .map((pick) => ({
      name: pick.name.trim(),
      device: pick.device,
      mode: pick.mode ?? modeOf(pick.device),
      role: pick.role,
      link: pick.link,
      lens: pick.lens,
      controls: pick.controls ?? {},
    }))
}

/** Where a camera can be on the robot: one of its camera links, or the scene camera on a stand of its own. */
export interface CameraLocation {
  /** The link, or `scene` for the one on no link. */
  key: string
  label: string
  link: string | null
  role: Schemas['CameraRole']
}

/** The location for a scene camera on no link of the robot. */
const SCENE = 'scene'

/**
 * Where the robot can carry a camera, from its camera links, `GET /workcell/camera-links`: the wrists first, then the
 * rest of the links, a scene camera each; and, only for a robot with no camera link off its arms, an OpenYAM, a scene
 * camera on no link.
 */
export function cameraLocations(links: string[]): CameraLocation[] {
  const onLinks = links.map(
    (link): CameraLocation => ({
      key: link,
      label: locationLabel(link),
      link,
      role: roleOf(link),
    })
  )
  const ordered = [...onLinks.filter((at) => at.role === 'wrist'), ...onLinks.filter((at) => at.role === 'scene')]
  if (ordered.some((at) => at.role === 'scene')) return ordered
  return [...ordered, { key: SCENE, label: 'Scene', link: null, role: 'scene' }]
}

/** What a camera on `link` looks at: a wrist's sees what its gripper does, any other the scene. */
function roleOf(link: string): Schemas['CameraRole'] {
  return link.endsWith('wrist_cam') ? 'wrist' : 'scene'
}

/** Where a pick is: its link, else the scene. */
export function locationKeyOf(pick: Pick<CameraPick, 'link'>): string {
  return pick.link ?? SCENE
}

/** A camera link as a person reads it: `left_wrist_cam` is Left wrist. */
function locationLabel(link: string): string {
  const words = link.replace(/_cam$/, '').replaceAll('_', ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/** Saves the picks as the workcell's cameras, a device new to it in the mode it starts in. */
export async function saveCameras(picks: CameraPick[]): Promise<void> {
  const modes: Record<string, Schemas['Mode']> = {}
  for (const pick of picks.filter((one) => one.included && one.mode === null && one.device !== '')) {
    const offered = await call(
      client.GET('/api/v1/cameras/devices/modes', { params: { query: { device: pick.device } } })
    )
    modes[pick.device] = defaultMode(offered)
  }
  const cameras = camerasOf(picks, (device) => modes[device] ?? defaultMode([]))
  await updateWorkcell((now) => ({ ...now, cameras }))
}

/** A camera on each of `links`, as the sim renders them: what the robot carries, seen as a real one would be. */
export function simCameras(links: string[]): CameraConfig[] {
  const picks = initialPicks([], [], links).map((pick) => ({ ...pick, included: true }))
  return camerasOf(picks, () => defaultMode([]))
}

/**
 * What a pick is streamed by, live: one the workcell saved by the name it saved it under, which opens the workcell's
 * cameras rather than holding its device apart from them; any other device on this box by its path; `null` for a
 * device not plugged in, or a link the sim renders only once it is saved.
 */
export function streamOf(pick: CameraPick, initial: CameraPick[]): string | null {
  if (pick.device !== '' && !pick.plugged) return null
  const saved = initial.find((was) => was.key === pick.key && was.included)
  if (saved !== undefined) return saved.name
  return pick.device !== '' ? pick.device : null
}
