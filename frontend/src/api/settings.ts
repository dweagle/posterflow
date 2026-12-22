import type { TitleType } from '../utils/mediaTypes'
import type {
  AppriseNotificationConfigRequest,
  ArchiveIdarrSourceFileRequest,
  AppriseNotificationFeatureConfigOutput,
  BackupStorage,
  BackupStorageSaved,
  ConnectionTested,
  DiscordNotificationConfigRequest,
  DiscordNotificationFeatureConfigOutput,
  DriveStorageFolder,
  DriveStorageFolderSaved,
  IdarrCacheCleaned,
  IdarrCacheMaintenanceRequest,
  IdarrCacheStats,
  IdarrCandidate,
  IdarrConfigSaved,
  IdarrIgnoredTitle,
  IdarrIgnoredTitleAdded,
  IdarrIgnoredTitleRemoved,
  IdarrIgnoredTitleRequest,
  IdarrIgnoredTitles,
  IdarrIgnoredTitlesBulkRequest,
  IdarrIgnoredTitlesImported,
  IdarrIgnoredTitlesReplaced,
  IdarrLastRun,
  IdarrPendingCandidates,
  IdarrPendingCandidatesRequest,
  IdarrPendingCleared,
  IdarrPendingCount,
  IdarrPendingIgnoreUploadRequest,
  IdarrPendingIgnored,
  IdarrPendingItem,
  IdarrPendingMatches,
  IdarrPendingResolveRequest,
  IdarrPendingResolved,
  IdarrPurgedTitle,
  IdarrResolutionEvent,
  IdarrRevertRequest,
  IdarrRunOutcome,
  IdarrRunResult,
  IdarrRunReverted,
  IdarrSourceFileArchived,
  IdarrSyncTarget,
  LibrariesFound,
  MakerIdarrConfig as SaveIdarrConfigRequest,
  NotificationTestSent,
  RevealSensitiveSettingRequest,
  SaveLibraryConfigRequest,
  SavedLibrary,
  SensitiveSettingRevealed,
} from './generated/apiTypes'
import { postData } from './http'
import { api, type Narrowed, type Plain } from './typedApi'


export type DiscordNotificationFeatureConfig = DiscordNotificationFeatureConfigOutput

// The Discord settings a page keeps and saves: every field a save takes
export type DiscordNotificationConfig = Narrowed<Required<DiscordNotificationConfigRequest>, { features: Record<string, DiscordNotificationFeatureConfig> }>

export type { RevealSensitiveSettingRequest }

export type RevealSensitiveSettingResponse = SensitiveSettingRevealed

// API functions
export const checkSetupComplete = async (): Promise<boolean> => {
  try {
    const data = await api('GET /api/setup/status')
    return data.setup_complete
  } catch (error) {
    return false
  }
}

export const saveSettings = async (settings: Record<string, string>) => {
  return api('POST /api/settings/bulk', { body: settings })
}

// Several readers ask for settings in the same render pass (Asset Manager mounts three at once);
// calls landing in the same task share one request. A later task always fetches fresh, so a save
// followed by a reload never sees the earlier response.
let sharedSettings: Promise<Record<string, string>> | null = null

export const getSettings = async (): Promise<Record<string, string>> => {
  if (!sharedSettings) {
    const request = api('GET /api/settings/')
    sharedSettings = request
    const release = () => { if (sharedSettings === request) sharedSettings = null }
    setTimeout(release, 0)
    request.then(release, release)
  }
  return sharedSettings
}

export const getTimezones = async (): Promise<string[]> => {
  return api('GET /api/settings/timezones')
}

export const revealSensitiveSetting = async (
  payload: RevealSensitiveSettingRequest,
): Promise<RevealSensitiveSettingResponse> => {
  return api('POST /api/settings/reveal', { body: payload })
}

export type AppriseNotificationFeatureConfig = AppriseNotificationFeatureConfigOutput

// The Apprise settings a page keeps and saves: every field a save takes
export type AppriseNotificationConfig = Narrowed<Required<AppriseNotificationConfigRequest>, { features: Record<string, AppriseNotificationFeatureConfig> }>

export const getDiscordNotificationConfig = async (): Promise<DiscordNotificationConfig> => {
  return api('GET /api/settings/notifications/discord')
}

export const saveDiscordNotificationConfig = async (config: DiscordNotificationConfig) => {
  return api('POST /api/settings/notifications/discord', { body: config })
}

export const testDiscordNotification = async (config: DiscordNotificationConfig): Promise<NotificationTestSent> => {
  return api('POST /api/settings/notifications/discord/test', { body: config })
}

export const getAppriseNotificationConfig = async (): Promise<AppriseNotificationConfig> => {
  return api('GET /api/settings/notifications/apprise')
}

export const saveAppriseNotificationConfig = async (config: AppriseNotificationConfig) => {
  return api('POST /api/settings/notifications/apprise', { body: config })
}

export const testAppriseNotification = async (config: AppriseNotificationConfig): Promise<NotificationTestSent> => {
  return api('POST /api/settings/notifications/apprise/test', { body: config })
}

export const saveBulkSettings = saveSettings

export interface ServiceAccountUploadResponse {
  message: string
  path: string
}

export const uploadServiceAccountJson = async (file: File): Promise<ServiceAccountUploadResponse> => {
  const formData = new FormData()
  formData.append('file', file)

  return postData('/api/settings/service-account/upload', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  })
}

// Test connections
export const testPlex = async (url: string, token: string): Promise<ConnectionTested> => {
  return api('POST /api/test/plex', { body: { url, token } })
}

export const testJellyfin = async (url: string, token: string): Promise<ConnectionTested> => {
  return api('POST /api/test/jellyfin', { body: { url, token } })
}

export const testTofa = async (url: string, token: string): Promise<ConnectionTested> => {
  return api('POST /api/test/tofa', { body: { url, token } })
}

export const testSonarr = async (url: string, api_key: string): Promise<ConnectionTested> => {
  return api('POST /api/test/sonarr', { body: { url, api_key } })
}

export const testRadarr = async (url: string, api_key: string): Promise<ConnectionTested> => {
  return api('POST /api/test/radarr', { body: { url, api_key } })
}

// One saved library. A Plex key that is all digits is a number, every other key is text
export type PlexLibrary = Plain<SavedLibrary>

export const getPlexLibraries = async (url: string, token: string): Promise<LibrariesFound> => {
  return api('POST /api/test/plex/libraries', { body: { url, token } })
}

export const getJellyfinLibraries = async (url: string, token: string): Promise<LibrariesFound> => {
  return api('POST /api/test/jellyfin/libraries', { body: { url, token } })
}

export const getTofaLibraries = async (url: string, token: string): Promise<LibrariesFound> => {
  return api('POST /api/test/tofa/libraries', { body: { url, token } })
}

// Plex Library Config
export type PlexLibraryConfig = Narrowed<SaveLibraryConfigRequest, { libraries: PlexLibrary[] }>

export type MakerIdarrSyncTarget = Plain<IdarrSyncTarget>

// The IDarr settings a page keeps and saves: every field a save takes
export type MakerIdarrConfig = Narrowed<Required<SaveIdarrConfigRequest>, { sync_targets: MakerIdarrSyncTarget[] }>

// A sync target's last run as it was saved. Empty when it has not run
export type MakerIdarrLastRun = IdarrLastRun

export type MakerIdarrPendingItem = IdarrPendingItem

// What settles a pending title: always what to do with it, and the type the app names its titles by
export type ResolveMakerIdarrPendingPayload = Narrowed<IdarrPendingResolveRequest, { action: IdarrPendingResolved['action']; tmdb_type?: TitleType | null }>

export type MakerIdarrPendingCandidate = IdarrCandidate

export type MakerIdarrResolutionEvent = IdarrResolutionEvent

export type MakerIdarrIgnoredItem = IdarrIgnoredTitle

export type MakerIdarrIgnoredBulkPayload = Narrowed<IdarrIgnoredTitlesBulkRequest, { titles: string[] }>

export type MakerIdarrCacheStats = IdarrCacheStats

// A cleanup of one sync target's cache, the kind this app asks for
export type MakerIdarrCacheMaintenancePayload = Narrowed<IdarrCacheMaintenanceRequest, { action: IdarrCacheCleaned['action'] }>

export type MakerIdarrPurgedCacheItem = IdarrPurgedTitle

export type MakerIdarrRevertPayload = IdarrRevertRequest

export interface MakerIdarrUploadResponse {
  success: boolean
  source_dir: string
  uploaded_count: number
  skipped_count: number
  uploaded: string[]
  skipped: string[]
}

// Per-file result of a targeted IDarr run (quick add / community drop).
export type MakerIdarrRunOutcome = IdarrRunOutcome

export type MakerIdarrRunOutcomeStatus = MakerIdarrRunOutcome['status']

export type MakerIdarrRunResult = IdarrRunResult

export const getPlexLibraryConfigs = async (): Promise<{ configs: PlexLibraryConfig[] }> => {
  return api('GET /api/settings/plex-libraries')
}

export const savePlexLibraryConfig = async (config: PlexLibraryConfig) => {
  return api('POST /api/settings/plex-libraries', { body: config })
}

export type GdriveStorageSettings = DriveStorageFolder

export const getGdriveStoragePath = async (): Promise<GdriveStorageSettings> => {
  return api('GET /api/settings/gdrive-storage')
}

export const saveGdriveStoragePath = async (path: string): Promise<DriveStorageFolderSaved> => {
  return api('POST /api/settings/gdrive-storage', { body: { path } })
}

export type BackupStorageSettings = BackupStorage

export const getBackupStorage = async (): Promise<BackupStorageSettings> => {
  return api('GET /api/settings/backup-storage')
}

export const saveBackupStorage = async (path: string, retention: number): Promise<BackupStorageSaved> => {
  return api('POST /api/settings/backup-storage', { body: { path, retention } })
}

export const getArtworkGdriveStoragePath = async (): Promise<GdriveStorageSettings> => {
  return api('GET /api/settings/artwork-gdrive-storage')
}

export const saveArtworkGdriveStoragePath = async (path: string): Promise<DriveStorageFolderSaved> => {
  return api('POST /api/settings/artwork-gdrive-storage', { body: { path } })
}

export const getMakerIdarrConfig = async (): Promise<MakerIdarrConfig> => {
  return api('GET /api/idarr/')
}

export const saveMakerIdarrConfig = async (config: MakerIdarrConfig): Promise<IdarrConfigSaved> => {
  return api('POST /api/idarr/', { body: config })
}

export const uploadMakerIdarrFiles = async (
  syncTargetIndex: number,
  files: File[],
): Promise<MakerIdarrUploadResponse> => {
  const formData = new FormData()
  formData.append('sync_target_index', String(syncTargetIndex))
  files.forEach((file) => formData.append('files', file))

  return postData('/api/idarr/upload', formData, {
    headers: {
      'Content-Type': 'multipart/form-data',
    },
  })
}

export const getMakerIdarrLastRun = async (syncTargetIndex?: number): Promise<MakerIdarrLastRun> => {
  return api('GET /api/idarr/last-run', { query: { sync_target_index: syncTargetIndex } })
}

export const getMakerIdarrRunResult = async (jobId: number): Promise<MakerIdarrRunResult> => {
  return api('GET /api/idarr/run-result/{job_id}', { path: { job_id: jobId } })
}

export const ignoreAndUploadMakerIdarrPending = async (
  payload: Narrowed<Required<IdarrPendingIgnoreUploadRequest>, { sync_target_index: number }>,
): Promise<IdarrPendingIgnored> => {
  return api('POST /api/idarr/pending-matches/ignore-and-upload', { body: payload })
}

export const getMakerIdarrPendingMatches = async (
  syncTargetIndex?: number,
  limit?: number,
  offset?: number,
): Promise<IdarrPendingMatches> => {
  return api('GET /api/idarr/pending-matches', { query: { sync_target_index: syncTargetIndex, limit, offset } })
}

export const getMakerIdarrPendingCount = async (): Promise<IdarrPendingCount> => {
  return api('GET /api/idarr/pending-matches/count')
}

export const clearMakerIdarrPendingMatches = async (syncTargetIndex?: number): Promise<IdarrPendingCleared> => {
  return api('POST /api/idarr/pending-matches/clear-all', { query: { sync_target_index: syncTargetIndex } })
}

export const resolveMakerIdarrPendingMatch = async (payload: ResolveMakerIdarrPendingPayload): Promise<IdarrPendingResolved> => {
  return api('POST /api/idarr/pending-matches/resolve', { body: payload })
}

export const getMakerIdarrPendingCandidates = async (payload: IdarrPendingCandidatesRequest): Promise<IdarrPendingCandidates> => {
  return api('POST /api/idarr/pending-matches/candidates', { body: payload })
}


export const getMakerIdarrCacheStats = async (syncTargetIndex?: number): Promise<MakerIdarrCacheStats> => {
  return api('GET /api/idarr/cache/stats', { query: { sync_target_index: syncTargetIndex } })
}

// The route also clears out sync targets that are gone, with another answer. This app asks only for the cleanups of one target
export const runMakerIdarrCacheMaintenance = async (payload: MakerIdarrCacheMaintenancePayload): Promise<IdarrCacheCleaned> => {
  return api('POST /api/idarr/cache/maintenance', { body: payload }) as Promise<IdarrCacheCleaned>
}

export const revertMakerIdarrLatestRun = async (payload: MakerIdarrRevertPayload = {}): Promise<IdarrRunReverted> => {
  return api('POST /api/idarr/revert-latest', { body: payload })
}

export const getMakerIdarrIgnoredTitles = async (syncTargetIndex?: number): Promise<IdarrIgnoredTitles> => {
  return api('GET /api/idarr/ignored-titles', { query: { sync_target_index: syncTargetIndex } })
}

export const addMakerIdarrIgnoredTitle = async (payload: IdarrIgnoredTitleRequest): Promise<IdarrIgnoredTitleAdded> => {
  return api('POST /api/idarr/ignored-titles/add', { body: payload })
}

export const removeMakerIdarrIgnoredTitle = async (payload: IdarrIgnoredTitleRequest): Promise<IdarrIgnoredTitleRemoved> => {
  return api('POST /api/idarr/ignored-titles/remove', { body: payload })
}

export const importMakerIdarrIgnoredTitles = async (payload: MakerIdarrIgnoredBulkPayload): Promise<IdarrIgnoredTitlesImported> => {
  return api('POST /api/idarr/ignored-titles/import', { body: payload })
}

export const replaceMakerIdarrIgnoredTitles = async (payload: MakerIdarrIgnoredBulkPayload): Promise<IdarrIgnoredTitlesReplaced> => {
  return api('POST /api/idarr/ignored-titles/replace', { body: payload })
}

export const archiveIdarrSourceFile = async (payload: ArchiveIdarrSourceFileRequest): Promise<IdarrSourceFileArchived> => {
  return api('POST /api/idarr/source-file/archive', { body: payload })
}
