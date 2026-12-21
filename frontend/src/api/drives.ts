import type {
  CustomDriveRequest, DriveSchema, DriveSubscribed, DriveUnsubscribed, DriveUpdateRequest, DrivesReloadFailed, DrivesReloaded, NewDriveEntry,
  NewDrives,
} from './generated/apiTypes'
import { api } from './typedApi'

// A poster drive, as the backend answers it
export type Drive = DriveSchema

export const getDrives = async (): Promise<Drive[]> => {
  return api('GET /api/drives/')
}

export const subscribeDrive = async (driveId: number, addToPriority = false): Promise<DriveSubscribed> => {
  return api('POST /api/drives/{drive_id}/subscribe', { path: { drive_id: driveId }, query: { add_to_priority: addToPriority } })
}

export const unsubscribeDrive = async (driveId: number, deleteFiles: boolean = false): Promise<DriveUnsubscribed> => {
  return api('POST /api/drives/{drive_id}/unsubscribe', { path: { drive_id: driveId }, query: { delete_files: deleteFiles } })
}

export const updateDrive = async (driveId: number, updates: DriveUpdateRequest) => {
  return api('PATCH /api/drives/{drive_id}', { path: { drive_id: driveId }, body: updates })
}

export const createCustomDrive = async (drive: CustomDriveRequest) => {
  return api('POST /api/drives/custom', { body: drive })
}

export const deleteDrive = async (driveId: number, deleteFiles: boolean = false) => {
  return api('DELETE /api/drives/{drive_id}', { path: { drive_id: driveId }, query: { delete_files: deleteFiles, confirm: true } })
}

export const reloadDrives = async (): Promise<DrivesReloaded | DrivesReloadFailed> => {
  return api('POST /api/drives/reload')
}

// Preset drives that recently joined the community list (poster + artwork). The sidebar
// badge counts the unseen ones; the GDrives page tags all of them until they expire.
export type { NewDriveEntry, NewDrives }

export const EMPTY_NEW_DRIVES: NewDrives = { poster: [], artwork: [], unseen_count: 0 }

export const getNewDrives = async (): Promise<NewDrives> => {
  return api('GET /api/drives/new')
}

export const markNewDrivesSeen = async (): Promise<void> => {
  await api('POST /api/drives/new/seen')
}

export const dismissNewDrives = async (): Promise<void> => {
  await api('POST /api/drives/new/dismiss')
}
