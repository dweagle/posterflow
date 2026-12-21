import type { JobStatus } from '../utils/jobStatuses'
import type { TitleType } from '../utils/mediaTypes'
import type { ConnectionTested, LibrariesFound } from './generated/apiTypes'
import { getData, postData } from './http'
import { api } from './typedApi'


export interface DiscordNotificationFeatureConfig {
  enabled: boolean
  on_success: boolean
  on_error: boolean
  include_summary: boolean
  include_details: boolean
  webhook_url?: string
  mention?: string
  mention_on_error?: boolean
  mention_on_success?: boolean
  mention_on_info?: boolean
}

export interface DiscordNotificationConfig {
  enabled: boolean
  webhook_url: string
  mention?: string
  mention_on_error?: boolean
  mention_on_success?: boolean
  mention_on_info?: boolean
  features: Record<string, DiscordNotificationFeatureConfig>
}

export interface RevealSensitiveSettingRequest {
  setting_key: string
  field?: string
  instance_name?: string
  index?: number
}

export interface RevealSensitiveSettingResponse {
  setting_key: string
  field?: string
  value: string
}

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
  return postData('/api/settings/bulk', settings)
}

// Several readers ask for settings in the same render pass (Asset Manager mounts three at once);
// calls landing in the same task share one request. A later task always fetches fresh, so a save
// followed by a reload never sees the earlier response.
let sharedSettings: Promise<Record<string, string>> | null = null

export const getSettings = async (): Promise<Record<string, string>> => {
  if (!sharedSettings) {
    const request = getData<Record<string, string>>('/api/settings/')
    sharedSettings = request
    const release = () => { if (sharedSettings === request) sharedSettings = null }
    setTimeout(release, 0)
    request.then(release, release)
  }
  return sharedSettings
}

export const getTimezones = async (): Promise<string[]> => {
  return getData('/api/settings/timezones')
}

export const revealSensitiveSetting = async (
  payload: RevealSensitiveSettingRequest,
): Promise<RevealSensitiveSettingResponse> => {
  return postData('/api/settings/reveal', payload)
}

export interface AppriseNotificationFeatureConfig {
  enabled: boolean
  on_success: boolean
  on_error: boolean
  include_summary: boolean
  include_details: boolean
  urls: string
  tags: string
}

export interface AppriseNotificationConfig {
  enabled: boolean
  urls: string
  features: Record<string, AppriseNotificationFeatureConfig>
}

export const getDiscordNotificationConfig = async (): Promise<DiscordNotificationConfig> => {
  return getData('/api/settings/notifications/discord')
}

export const saveDiscordNotificationConfig = async (config: DiscordNotificationConfig) => {
  return postData('/api/settings/notifications/discord', config)
}

export const testDiscordNotification = async (config: DiscordNotificationConfig): Promise<{ success: boolean; message: string }> => {
  return postData('/api/settings/notifications/discord/test', config)
}

export const getAppriseNotificationConfig = async (): Promise<AppriseNotificationConfig> => {
  return getData('/api/settings/notifications/apprise')
}

export const saveAppriseNotificationConfig = async (config: AppriseNotificationConfig) => {
  return postData('/api/settings/notifications/apprise', config)
}

export const testAppriseNotification = async (config: AppriseNotificationConfig): Promise<{ success: boolean; message: string }> => {
  return postData('/api/settings/notifications/apprise/test', config)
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

export interface PlexLibrary {
  title: string
  // A Plex key that is all digits is a number, every other key is text
  key: string | number
  type: string
  enabled: boolean
}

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
export interface PlexLibraryConfig {
  instance_name: string
  libraries: PlexLibrary[]
}

export interface MakerIdarrConfig {
  sync_targets: MakerIdarrSyncTarget[]
  tmdb_api_key: string
  auto_rename_quick_add: boolean
  auto_upload_quick_add: boolean
  remove_non_image_files: boolean
  show_unmatched: boolean
  pending_matches: boolean
  skip_collections: boolean
  limit: number | null
  frequency_days: number
  recheck_limit: number | null
  tvdb_frequency: number
  duplicates_retention_days: number
  force_sync_after_run: boolean
  show_in_workflow: boolean
}

export interface MakerIdarrSyncTarget {
  personal_drive_id: string
  source_dir: string
  label?: string
  scope_token?: string
  is_asset_drive?: boolean
  is_psd_drive?: boolean
}

export interface MakerIdarrLastRun {
  completed_at?: string
  stats?: Record<string, unknown>
  details?: {
    timestamp?: string
    enrichment?: {
      items_considered?: number
      tmdb_assigned?: number
      tvdb_assigned?: number
      imdb_assigned?: number
      cache_prefilled?: number
      freshness_skipped?: number
      tvdb_rehydrate_calls?: number
      errors?: number
      confidence_high?: number
      confidence_medium?: number
      confidence_low?: number
      confidence_unknown?: number
      match_reason_counts?: Record<string, number>
    }
    enriched_items?: Array<{
      title?: string
      type?: string
      year?: number
      before?: Record<string, unknown>
      after?: Record<string, unknown>
    }>
    unmatched_items?: Array<{
      title?: string
      type?: string
      year?: number
    }>
    duplicate_conflicts?: Array<{
      timestamp?: string
      source_path?: string
      target_path?: string
      resolution?: string
      archived_path?: string
      action_mode?: string
      dry_run?: string
    }>
    duplicate_log_csv?: string
    file_operations?: Array<{
      operation?: string
      from_path?: string
      to_path?: string
      status?: string
      revert_supported?: boolean
      reason?: string
    }>
  }
  warnings?: string[]
  unmatched_count?: number
}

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

export interface MakerIdarrIgnoredItem {
  asset_key: string
  alias_keys?: string[]
  title: string
  year?: number | null
  type: string
  created_at?: string | null
}

export interface MakerIdarrIgnoredBulkPayload {
  titles: string[]
  sync_target_index?: number
}

export interface MakerIdarrIgnoredBulkResponse {
  success: boolean
  requested_titles: number
  resolved_entries: number
  added?: number
  total: number
}

export interface MakerIdarrCacheStats {
  total: number
  matched: number
  unmatched: number
  never_checked: number
}

export interface MakerIdarrCacheMaintenancePayload {
  action: 'clear_all' | 'prune_unmatched' | 'purge_stale' | 'prune_targeted'
  days?: number
  title?: string
  asset_key?: string
  tmdb_id?: number
  tvdb_id?: number
  imdb_id?: string
  sync_target_index?: number
}

export interface MakerIdarrPurgedCacheItem {
  title: string
  year?: number | null
  asset_key: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export interface MakerIdarrRevertPayload {
  dry_run?: boolean
  sync_target_index?: number
}

export interface MakerIdarrUploadResponse {
  success: boolean
  source_dir: string
  uploaded_count: number
  skipped_count: number
  uploaded: string[]
  skipped: string[]
}

// Per-file result of a targeted IDarr run (quick add / community drop).
export type MakerIdarrRunOutcomeStatus = 'uploaded' | 'ready' | 'ignored' | 'pending' | 'conflict' | 'upload_failed' | 'missing'

export interface MakerIdarrRunOutcome {
  source_filename: string
  final_filename: string
  relative_path: string
  title: string
  year: number | null
  // Pending rows only: the pending-match key, so the notice can act on the row.
  asset_key?: string
  status: MakerIdarrRunOutcomeStatus
  reason: string
  uploaded: boolean
}

export interface MakerIdarrRunResult {
  job_id: number
  // The job's status, or "unknown" once the job is gone
  status: JobStatus | 'unknown'
  finished: boolean
  outcomes: MakerIdarrRunOutcome[]
  // The upload runs as its own job; `finished` already waits on it.
  upload_job_id: number | null
  error: string
}

export const getPlexLibraryConfigs = async (): Promise<{ configs: PlexLibraryConfig[] }> => {
  return getData('/api/settings/plex-libraries')
}

export const savePlexLibraryConfig = async (config: PlexLibraryConfig) => {
  return postData('/api/settings/plex-libraries', config)
}

export interface GdriveStorageSettings {
  path: string
  default_path?: string
  is_docker?: boolean
}

export const getGdriveStoragePath = async (): Promise<GdriveStorageSettings> => {
  return getData('/api/settings/gdrive-storage')
}

export const saveGdriveStoragePath = async (path: string): Promise<{ path: string }> => {
  return postData('/api/settings/gdrive-storage', { path })
}

export interface BackupStorageSettings {
  path: string
  retention: number
  default_path: string
  is_docker?: boolean
}

export const getBackupStorage = async (): Promise<BackupStorageSettings> => {
  return getData('/api/settings/backup-storage')
}

export const saveBackupStorage = async (path: string, retention: number): Promise<BackupStorageSettings> => {
  return postData('/api/settings/backup-storage', { path, retention })
}

export const getArtworkGdriveStoragePath = async (): Promise<GdriveStorageSettings> => {
  return getData('/api/settings/artwork-gdrive-storage')
}

export const saveArtworkGdriveStoragePath = async (path: string): Promise<{ path: string }> => {
  return postData('/api/settings/artwork-gdrive-storage', { path })
}

export const getMakerIdarrConfig = async (): Promise<MakerIdarrConfig> => {
  return getData('/api/idarr/')
}

export const saveMakerIdarrConfig = async (config: MakerIdarrConfig) => {
  return postData('/api/idarr/', config)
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
  return getData('/api/idarr/last-run', {
    params: syncTargetIndex === undefined ? undefined : { sync_target_index: syncTargetIndex },
  })
}

export const getMakerIdarrRunResult = async (jobId: number): Promise<MakerIdarrRunResult> => {
  return getData(`/api/idarr/run-result/${jobId}`)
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
  return getData('/api/idarr/cache/stats', {
    params: syncTargetIndex === undefined ? undefined : { sync_target_index: syncTargetIndex },
  })
}

export const runMakerIdarrCacheMaintenance = async (
  payload: MakerIdarrCacheMaintenancePayload,
): Promise<{ success: boolean; action: string; deleted: number; remaining: number; purged_items?: MakerIdarrPurgedCacheItem[] }> => {
  return postData('/api/idarr/cache/maintenance', payload)
}

export const revertMakerIdarrLatestRun = async (
  payload: MakerIdarrRevertPayload = {},
): Promise<{ success: boolean; dry_run: boolean; run_id: number; reverted: number; skipped: number; errors: number }> => {
  return postData('/api/idarr/revert-latest', payload)
}

export const getMakerIdarrIgnoredTitles = async (syncTargetIndex?: number): Promise<{ items: MakerIdarrIgnoredItem[] }> => {
  return getData('/api/idarr/ignored-titles', {
    params: syncTargetIndex === undefined ? undefined : { sync_target_index: syncTargetIndex },
  })
}

export const addMakerIdarrIgnoredTitle = async (payload: {
  title: string
  year?: number | null
  type: string
  asset_key?: string
  sync_target_index?: number
}): Promise<{ success: boolean; asset_key: string }> => {
  return postData('/api/idarr/ignored-titles/add', payload)
}

export const removeMakerIdarrIgnoredTitle = async (payload: {
  title: string
  year?: number | null
  type: string
  asset_key?: string
  sync_target_index?: number
}): Promise<{ success: boolean; asset_key: string; restored_pending?: boolean }> => {
  return postData('/api/idarr/ignored-titles/remove', payload)
}

export const importMakerIdarrIgnoredTitles = async (
  payload: MakerIdarrIgnoredBulkPayload,
): Promise<MakerIdarrIgnoredBulkResponse> => {
  return postData('/api/idarr/ignored-titles/import', payload)
}

export const replaceMakerIdarrIgnoredTitles = async (
  payload: MakerIdarrIgnoredBulkPayload,
): Promise<MakerIdarrIgnoredBulkResponse> => {
  return postData('/api/idarr/ignored-titles/replace', payload)
}

export const archiveIdarrSourceFile = async (payload: {
  filename: string
  sync_target_index?: number
}): Promise<{ success: boolean; filename: string; archived_path: string }> => {
  return postData('/api/idarr/source-file/archive', payload)
}
