import type {
  ArtworkDriveDeleted, ArtworkDrivePriority, ArtworkDrivePrioritySaved, ArtworkDriveSchema, ArtworkDriveSubscribed, ArtworkDriveUnsubscribed,
  ArtworkDriveUpdateRequest, ArtworkDrivesReloadFailed, ArtworkDrivesReloaded, ArtworkSyncStarted, CustomArtworkDriveRequest,
} from './generated/apiTypes'
import { api } from './typedApi'
import type { ArtworkType } from './artwork_unmatched'

export type { ArtworkType }

// What a drive can sync: the three per-title artwork types, plus episode cards (one per episode).
export type DriveArtworkType = ArtworkType | 'card'

// Artwork drives hold logos / backdrops / square art / episode cards. Unlike poster drives
// they have no style_type (no MM2K/CL2K), but they DO carry a priority so users can order
// them across makers.
// The artwork types a drive can sync, one per drive subfolder.
export const ARTWORK_TYPES: readonly DriveArtworkType[] = ['logo', 'background', 'squareart', 'card']

// What a drive syncs until episode cards are switched on for it.
export const DEFAULT_SYNCED_TYPES: readonly DriveArtworkType[] = ['logo', 'background', 'squareart']

export const ARTWORK_TYPE_LABELS: Record<DriveArtworkType, string> = {
  logo: 'Logos',
  background: 'Backdrops',
  squareart: 'Square Art',
  card: 'Episode Cards',
}

export const ARTWORK_TYPE_FOLDERS: Record<DriveArtworkType, string> = {
  logo: 'logos/',
  background: 'backgrounds/',
  squareart: 'squareart/',
  card: 'cards/',
}

// An artwork drive, as the backend answers it
export type ArtworkDrive = ArtworkDriveSchema

export const getArtworkDrives = async (): Promise<ArtworkDrive[]> => {
  return api('GET /api/artwork-drives/')
}

export const subscribeArtworkDrive = async (
  driveId: number,
  addToPriority = false,
  syncedTypes?: DriveArtworkType[],
): Promise<ArtworkDriveSubscribed> => {
  return api('POST /api/artwork-drives/{drive_id}/subscribe', {
    path: { drive_id: driveId },
    query: { add_to_priority: addToPriority },
    body: { synced_types: syncedTypes ?? null },
  })
}

export const unsubscribeArtworkDrive = async (driveId: number): Promise<ArtworkDriveUnsubscribed> => {
  return api('POST /api/artwork-drives/{drive_id}/unsubscribe', { path: { drive_id: driveId } })
}

export const updateArtworkDrive = async (driveId: number, updates: ArtworkDriveUpdateRequest) => {
  return api('PATCH /api/artwork-drives/{drive_id}', { path: { drive_id: driveId }, body: updates })
}

export const createCustomArtworkDrive = async (drive: CustomArtworkDriveRequest) => {
  return api('POST /api/artwork-drives/custom', { body: drive })
}

export const deleteArtworkDrive = async (driveId: number, deleteFiles: boolean = false): Promise<ArtworkDriveDeleted> => {
  return api('DELETE /api/artwork-drives/{drive_id}', { path: { drive_id: driveId }, query: { delete_files: deleteFiles, confirm: true } })
}

export const reloadArtworkDrives = async (): Promise<ArtworkDrivesReloaded | ArtworkDrivesReloadFailed> => {
  return api('POST /api/artwork-drives/reload')
}

export const syncArtworkDrive = async (driveId: number): Promise<ArtworkSyncStarted> => {
  return api('POST /api/artwork-drives/{drive_id}/sync', { path: { drive_id: driveId } })
}

export const syncAllArtworkDrives = async (): Promise<ArtworkSyncStarted> => {
  return api('POST /api/artwork-drives/sync-all')
}

export type { ArtworkDrivePriority }

export const getArtworkDrivePriority = async (): Promise<ArtworkDrivePriority> => {
  return api('GET /api/artwork-drives/priority')
}

export const saveArtworkDrivePriority = async (driveIds: number[]): Promise<ArtworkDrivePrioritySaved> => {
  return api('POST /api/artwork-drives/priority', { body: { drive_ids: driveIds } })
}
