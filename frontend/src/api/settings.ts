import type { TitleType } from '../utils/mediaTypes'
import type {
  AppriseNotificationConfigRequest,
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
  IdarrPurgedTitle,
  IdarrRevertRequest,
  IdarrRunOutcome,
  IdarrRunResult,
  IdarrRunReverted,
  IdarrSyncTarget,
  LibrariesFound,
  MakerIdarrConfig as SaveIdarrConfigRequest,
  NotificationTestSent,
  RevealSensitiveSettingRequest,
  SaveLibraryConfigRequest,
  SavedLibrary,
  SensitiveSettingRevealed,
} from './generated/apiTypes'
import { getData, postData } from './http'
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

export interface MakerIdarrPendingItem {
  asset_key: string
  title: string
  year?: number | null
  type: string
  pending_reason?: string | null
  preview_url?: string | null
  created_at?: string | null
  updated_at?: string | null
  source_filenames?: string[] | null
  // The type the last run gave the title's files
  files_type?: TitleType | null
  asset_subtype?: 'logo' | 'background' | 'squareart' | 'card' | null
  pending_status?: 'resolved' | 'resolved_renamed' | null
  conflict_files?: string[] | null
  conflict_file_previews?: (string | null)[] | null
  conflict_file_tracked?: boolean[] | null
  conflict_target_name?: string | null
  suggested_ids?: {
    tmdb_id?: number | null
    tvdb_id?: number | null
    imdb_id?: string | null
  }
  cache_context?: {
    matched?: boolean
    last_checked_at?: string | null
    candidate_refreshed_at?: string | null
  }
  history?: {
    unmatched_run_count?: number
    last_unmatched_at?: string | null
  }
  candidates?: MakerIdarrPendingCandidate[]
  candidate_reviews?: Record<string, { status?: 'accept' | 'reject'; reviewed_at?: string; note?: string | null }>
  resolution_history?: MakerIdarrResolutionEvent[]
}

export interface ResolveMakerIdarrPendingPayload {
  asset_key: string
  action: 'resolve' | 'dismiss' | 'ignore'
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  tmdb_type?: TitleType | null
  sync_target_index?: number
  mark_as_renamed?: boolean
}

export interface MakerIdarrPendingCandidate {
  tmdb_id: number
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  title: string
  year?: number | null
  overview?: string
  popularity?: number
  vote_average?: number
  media_type: TitleType
  match_reason?: {
    score?: number
    reasons?: string[]
    summary?: string
  }
  review?: {
    status?: 'accept' | 'reject'
    reviewed_at?: string
    note?: string | null
  }
}

export interface MakerIdarrResolutionEvent {
  resolved_at?: string
  source?: 'manual' | 'candidate' | string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  candidate_reason?: {
    score?: number
    reasons?: string[]
    summary?: string
  } | null
}

export interface MakerIdarrPendingCandidatesResponse {
  asset_key: string
  title: string
  year?: number | null
  type: string
  candidates: MakerIdarrPendingCandidate[]
  candidate_reviews?: Record<string, { status?: 'accept' | 'reject'; reviewed_at?: string; note?: string | null }>
  resolution_history?: MakerIdarrResolutionEvent[]
}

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

export const ignoreAndUploadMakerIdarrPending = async (payload: {
  asset_key: string
  relative_path: string
  sync_target_index: number
  upload: boolean
}): Promise<{ success: boolean; asset_key: string; upload_job_id: number | null }> => {
  return postData('/api/idarr/pending-matches/ignore-and-upload', payload)
}

export const getMakerIdarrPendingMatches = async (
  syncTargetIndex?: number,
  limit?: number,
  offset?: number,
): Promise<{ items: MakerIdarrPendingItem[]; total: number }> => {
  const params: Record<string, number> = {}
  if (syncTargetIndex !== undefined) params.sync_target_index = syncTargetIndex
  if (limit !== undefined) params.limit = limit
  if (offset !== undefined) params.offset = offset
  return getData('/api/idarr/pending-matches', {
    params: Object.keys(params).length > 0 ? params : undefined,
  })
}

export const getMakerIdarrPendingCount = async (): Promise<{ count: number }> => {
  return getData('/api/idarr/pending-matches/count')
}

export const clearMakerIdarrPendingMatches = async (syncTargetIndex?: number): Promise<{ success: boolean; deleted: number }> => {
  return postData('/api/idarr/pending-matches/clear-all', undefined, {
    params: syncTargetIndex === undefined ? undefined : { sync_target_index: syncTargetIndex },
  })
}

export const resolveMakerIdarrPendingMatch = async (payload: ResolveMakerIdarrPendingPayload): Promise<{ success: boolean; action: string; asset_key: string }> => {
  return postData('/api/idarr/pending-matches/resolve', payload)
}

export const getMakerIdarrPendingCandidates = async (payload: {
  asset_key?: string
  title: string
  year?: number | null
  type: string
  sync_target_index?: number
}): Promise<MakerIdarrPendingCandidatesResponse> => {
  return postData('/api/idarr/pending-matches/candidates', payload)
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

export const archiveIdarrSourceFile = async (payload: {
  filename: string
  sync_target_index?: number
}): Promise<{ success: boolean; filename: string; archived_path: string }> => {
  return postData('/api/idarr/source-file/archive', payload)
}
