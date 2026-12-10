import { call, client, type Schemas } from './client'
import type { ArmGripper, ArmWire, WorkcellWire } from './workcell'

/** An end effector of the customer's own uploaded from the page, by the name its folder was given (`UploadedEndEffector`). */
export type UploadedEndEffector = Schemas['UploadedEndEffector']

/** What an uploaded end effector read as: the gripper an arm carries, its settings, and what reading it assumed. */
export type Imported = Schemas['GripperImportWire']

/** What an end effector's URDF cannot say: where it mounts, who drives it, how wide it opens (`StatedGripper`). */
export type EndEffectorSettings = Schemas['StatedGripper-Input']

/** One thing reading an end effector's URDF assumed or changed. */
export type Assumption = Schemas['Assumption']

/** A robot as a page draws one before it is saved: its URDF, its moving joints and each arm's tool frame link. */
export type DrawnRobot = Schemas['DrawnRobot']

/** The Anvil gripper's own folder, zipped, to start one built on it from, as `GET /workcell/end-effectors/template`
 * hands it over. */
export const TEMPLATE_URL = '/api/v1/workcell/end-effectors/template'

/** Every end effector uploaded, by name. */
export function uploadedEndEffectors(): Promise<UploadedEndEffector[]> {
  return call(client.GET('/api/v1/workcell/end-effectors'))
}

/**
 * Keeps the end effector `files` hold on the robot's computer, under the name of the folder or zip uploaded: a folder's
 * files, each sent by its path in the folder, or one zip of it. One that states nothing of who drives it is taken as
 * `onOurMotor` says.
 */
export function uploadEndEffector(files: UploadFile[], onOurMotor: boolean): Promise<UploadedEndEffector> {
  const form = new FormData()
  for (const { file, path } of files) form.append('files', file, path)
  return call(
    client.POST('/api/v1/workcell/end-effectors', {
      params: { query: { on_our_motor: onOurMotor } },
      // openapi-fetch sends a FormData as it is; the typed body only names its field.
      body: form as unknown as { files: string[] },
    })
  )
}

/** A file of an upload, and its path in the folder it came from. */
export interface UploadFile {
  file: File
  path: string
}

/** Saves what the URDF of the end effector uploaded as `name` cannot say; the end effector as it then reads. */
export function configureEndEffector(name: string, settings: EndEffectorSettings): Promise<UploadedEndEffector> {
  return call(
    client.PUT('/api/v1/workcell/end-effectors/{name}/settings', { params: { path: { name } }, body: settings })
  )
}

/** The folder of the end effector uploaded as `name`, zipped, as `GET /workcell/end-effectors/{name}/download` hands
 * it over. */
export function endEffectorDownloadUrl(name: string): string {
  return `/api/v1/workcell/end-effectors/${encodeURIComponent(name)}/download`
}

/** Removes the end effector uploaded as `name`; refused for the one the saved workcell carries. */
export async function removeEndEffector(name: string): Promise<void> {
  await call(client.DELETE('/api/v1/workcell/end-effectors/{name}', { params: { path: { name } } }))
}

/** `robot` as a page draws it, saved or not. */
export function drawnRobot(robot: WorkcellWire['robot']): Promise<DrawnRobot> {
  return call(client.POST('/api/v1/workcell/drawn', { body: robot }))
}

/** Whether reading `imported` weighed a link from its meshes, which the arms' gravity compensation then carries. */
export function weightEstimated(imported: Imported): boolean {
  return imported.assumptions.some((assumption) => assumption.kind === 'mass_estimated')
}

/** `arm` carrying `gripper`, as drawn before anything is saved. */
export function armCarrying(arm: ArmWire, gripper: ArmGripper): ArmWire {
  return { ...arm, description: { ...arm.description, gripper } }
}
