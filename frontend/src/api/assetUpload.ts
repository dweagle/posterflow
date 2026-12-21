import type { AssetUploadInstanceMapEntry, AssetUploadInstanceRouting, AssetUploadInstanceRoutingSaved } from './generated/apiTypes'
import { downloadFile, getData, postData } from './http'
import { api } from './typedApi'
import type { LibraryType, TitleType } from '../utils/mediaTypes'

export interface AssetUploadRunOptions {
  dry_run?: boolean
  reapply?: boolean
  remove_overlay_label?: boolean
  sync_before_upload?: boolean
  rename_before_upload?: boolean
  border_before_upload?: boolean
}

export interface AssetUploadRunResponse {
  success: boolean
  job_id: number
  status: string
  message: string
}

export interface PlexSingleUploadPayload {
  media_type: TitleType
  title: string
  year?: number | null
  season_number?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  plex_rating_key?: string | number | null
  dry_run?: boolean
  reapply?: boolean
  remove_overlay_label?: boolean
  rename_before_upload?: boolean
}

export interface PlexSearchItem {
  media_type: TitleType
  title: string
  year: number | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  plex_rating_key: string | number | null
  plex_instance: string
  library_name: string
  thumb_url: string | null
}

export interface PlexSearchResponse {
  query: string
  count: number
  items: PlexSearchItem[]
  error?: string
}

export interface PlexWebhookSettings {
  enabled: boolean
  remove_overlay_label: boolean
  artwork: boolean
  cards: boolean
  rename_then_upload: boolean
  adopt_existing_processed: boolean
  retry_attempts: number
  retry_delay_seconds: number
  upload_delay_ms: number
}

export interface PlexWebhookSettingsPayload {
  enabled: boolean
  remove_overlay_label: boolean
  artwork: boolean
  cards: boolean
  rename_then_upload: boolean
  adopt_existing_processed: boolean
  retry_attempts: number
  retry_delay_seconds: number
  upload_delay_ms: number
}

export interface PlexManualSettings {
  dry_run: boolean
  reapply: boolean
  remove_overlay_label: boolean
  sync_before_upload: boolean
  rename_before_upload: boolean
  border_before_upload: boolean
  upload_delay_ms: number
  /** Also governs the workflow's upload step; the webhook has its own artwork toggle. */
  upload_artwork: boolean
  upload_cards: boolean
}

export interface PlexManualSettingsPayload {
  dry_run: boolean
  reapply: boolean
  remove_overlay_label: boolean
  sync_before_upload: boolean
  rename_before_upload: boolean
  border_before_upload: boolean
  upload_delay_ms: number
  upload_artwork: boolean
  upload_cards: boolean
}

export interface PlexWebhookUnknownInstanceToken {
  count: number
  source: string
  last_seen: string | null
}

export interface PlexWebhookStats {
  received: number
  queued: number
  duplicates: number
  // Later episodes of a season handed to the webhook job already on it
  joined?: number
  skipped_test: number
  // Non-actionable media-server events (play/pause/scrobble/…) — separate from arr test pings
  skipped_ignored?: number
  skipped_cached: number
  skipped_no_asset: number
  rejected_disabled: number
  parse_errors: number
  internal_errors: number
  last_event_at: string | null
  last_queued_at: string | null
  last_error: string | null
  // Webhook ?instance= names that match no configured arr instance (stale URL after a rename)
  unknown_instance_tokens?: Record<string, PlexWebhookUnknownInstanceToken>
}

export interface PlexWebhookDedupeClearPayload {
  clear_all?: boolean
  instance?: string
  source?: string
  event_type?: string
  media_type?: LibraryType
  title?: string
  year?: number
  season_number?: number
}

export interface PlexWebhookDedupeClearResponse {
  success: boolean
  removed: number
  remaining: number
  window_seconds: number
  cleared_all: boolean
}

export interface PlexWebhookDedupeEntry {
  instance?: string | null
  source: string
  event_type: string
  media_type: LibraryType | string
  media_id?: string | null
  title: string
  year: number | null
  season_number?: number | null
  dedupe_key: string
  last_seen_at: string
}

export interface PlexWebhookDedupeEntriesResponse {
  query: string
  media_type: LibraryType | null
  count: number
  total: number
  window_seconds: number
  items: PlexWebhookDedupeEntry[]
}

export interface AssetUploadLibrary {
  title: string
  key: string
  type: string
  enabled: boolean
}

export interface AssetUploadLibraryConfig {
  instance_name: string
  libraries: AssetUploadLibrary[]
}

export interface AssetUploadLibraryOverrideSettings {
  enabled: boolean
  configs: AssetUploadLibraryConfig[]
  global_configs: AssetUploadLibraryConfig[]
}

export interface AssetUploadLibraryOverridePayload {
  enabled: boolean
  configs: AssetUploadLibraryConfig[]
}

export type { AssetUploadInstanceMapEntry }

// Each Radarr or Sonarr instance by name, with the libraries its uploads go to
export type AssetUploadInstanceMap = AssetUploadInstanceRouting['map']

export const getAssetUploadInstanceMap = async (): Promise<AssetUploadInstanceRouting> => {
  return api('GET /api/settings/asset-upload-instance-map')
}

export const saveAssetUploadInstanceMap = async (map: AssetUploadInstanceMap): Promise<AssetUploadInstanceRoutingSaved> => {
  return api('POST /api/settings/asset-upload-instance-map', { body: { map } })
}

export interface AssetUploadCacheEntry {
  file_path: string
  uploaded_to_libraries: string[]
  uploaded_to_library_keys: string[]
  uploaded_editions: string[]
  uploaded_media_types: string[]
  // Per-server library labels the keys resolve to (e.g. "Movies (Plex 'main')");
  // absent for entries older than the server-id map
  server_libraries?: string[]
}

export interface AssetUploadCacheSummary {
  entries_count: number
  total_library_refs: number
  total_edition_refs: number
  entries: AssetUploadCacheEntry[]
}

export interface AssetUploadCacheClearPayload {
  file_path?: string
}

export interface AssetUploadCacheEntriesQuery {
  q?: string
  limit?: number
  offset?: number
}

export interface AssetUploadCacheEntriesResponse {
  query: string
  total: number
  offset: number
  limit: number
  has_more: boolean
  entries: AssetUploadCacheEntry[]
}

export const runAssetUpload = async (options?: AssetUploadRunOptions): Promise<AssetUploadRunResponse> => {
  const payload = options
    ? {
        dry_run: options.dry_run ?? false,
        reapply: options.reapply ?? false,
        remove_overlay_label: options.remove_overlay_label ?? false,
        sync_before_upload: options.sync_before_upload ?? false,
        rename_before_upload: options.rename_before_upload ?? false,
        border_before_upload: options.border_before_upload ?? false,
      }
    : undefined
  return postData('/api/posterflow/asset-upload/run', payload)
}

export const runPlexSingleUpload = async (payload: PlexSingleUploadPayload): Promise<AssetUploadRunResponse> => {
  return postData('/api/posterflow/asset-upload/run-single', payload)
}

export const searchPlexItems = async (
  query: string,
  mediaType?: TitleType,
  limit: number = 25,
): Promise<PlexSearchResponse> => {
  const params = new URLSearchParams({ q: query, limit: String(limit) })
  if (mediaType) params.set('media_type', mediaType)
  return getData(`/api/posterflow/asset-upload/plex-search?${params.toString()}`)
}

export interface PlexWebhookTokenResponse {
  token: string
  password_set: boolean
}

export const getPlexWebhookToken = async (): Promise<PlexWebhookTokenResponse> => {
  return getData('/api/posterflow/asset-upload/webhook-token')
}

export const regeneratePlexWebhookToken = async (): Promise<PlexWebhookTokenResponse & { success: boolean }> => {
  return postData('/api/posterflow/asset-upload/webhook-token/regenerate', {})
}

export const getPlexWebhookSettings = async (): Promise<PlexWebhookSettings> => {
  return getData('/api/posterflow/asset-upload/webhook-settings')
}

export const getPlexManualSettings = async (): Promise<PlexManualSettings> => {
  return getData('/api/posterflow/asset-upload/manual-settings')
}

export const savePlexManualSettings = async (payload: PlexManualSettingsPayload): Promise<PlexManualSettings & { success: boolean }> => {
  return postData('/api/posterflow/asset-upload/manual-settings', payload)
}

export const savePlexWebhookSettings = async (payload: PlexWebhookSettingsPayload): Promise<PlexWebhookSettings & { success: boolean }> => {
  return postData('/api/posterflow/asset-upload/webhook-settings', payload)
}

export const getPlexWebhookStats = async (): Promise<PlexWebhookStats> => {
  return getData('/api/posterflow/asset-upload/webhook-stats')
}

export const resetPlexWebhookStats = async (): Promise<PlexWebhookStats & { success: boolean }> => {
  return postData('/api/posterflow/asset-upload/webhook-stats/reset', {})
}

export const clearPlexWebhookDedupe = async (
  payload: PlexWebhookDedupeClearPayload,
): Promise<PlexWebhookDedupeClearResponse> => {
  return postData('/api/posterflow/asset-upload/webhook-dedupe/clear', payload)
}

export const getPlexWebhookDedupeEntries = async (
  query: string,
  mediaType?: LibraryType,
  limit: number = 25,
): Promise<PlexWebhookDedupeEntriesResponse> => {
  const params = new URLSearchParams({
    q: query,
    limit: String(limit),
  })
  if (mediaType) {
    params.set('media_type', mediaType)
  }
  return getData(`/api/posterflow/asset-upload/webhook-dedupe/entries?${params.toString()}`)
}

export const getAssetUploadLibraryOverrideSettings = async (): Promise<AssetUploadLibraryOverrideSettings> => {
  return getData('/api/posterflow/asset-upload/library-override')
}

export const saveAssetUploadLibraryOverrideSettings = async (
  payload: AssetUploadLibraryOverridePayload,
): Promise<AssetUploadLibraryOverrideSettings & { success: boolean }> => {
  return postData('/api/posterflow/asset-upload/library-override', payload)
}

export const getAssetUploadCache = async (): Promise<AssetUploadCacheSummary> => {
  return getData('/api/posterflow/asset-upload/upload-cache')
}

export const getAssetUploadCacheEntries = async (
  params?: AssetUploadCacheEntriesQuery,
): Promise<AssetUploadCacheEntriesResponse> => {
  const query = new URLSearchParams()
  if (params?.q) {
    query.set('q', params.q)
  }
  if (typeof params?.limit === 'number') {
    query.set('limit', String(params.limit))
  }
  if (typeof params?.offset === 'number') {
    query.set('offset', String(params.offset))
  }

  const qs = query.toString()
  const path = qs
    ? `/api/posterflow/asset-upload/upload-cache/entries?${qs}`
    : '/api/posterflow/asset-upload/upload-cache/entries'
  return getData(path)
}

export const clearAssetUploadCache = async (
  payload?: AssetUploadCacheClearPayload,
): Promise<AssetUploadCacheSummary & { success: boolean; removed: number; cleared_file_path: string | null }> => {
  return postData('/api/posterflow/asset-upload/upload-cache/clear', payload)
}

export const downloadAssetUploadCacheExport = (): Promise<void> => {
  return downloadFile('/api/posterflow/asset-upload/upload-cache/export', { fallbackName: 'asset_upload_cache_export.json' })
}
