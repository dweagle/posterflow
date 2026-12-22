import type {
  AssetUploadInstanceMapEntry,
  AssetUploadInstanceRouting,
  AssetUploadInstanceRoutingSaved,
  AssetUploadRunRequest,
  AssetUploadSingleManualRequest,
  AssetUploadStarted,
  ManualUploadSettings,
  ManualUploadSettingsSaved,
  PlexLibraryOverrideSettingsRequest,
  PlexManualSettingsRequest,
  PlexWebhookSettingsRequest,
  ServerSearchItem,
  ServerSearchResults,
  UploadLibraryOverride,
  UploadLibraryOverrideSaved,
  WebhookToken,
  WebhookTokenReplaced,
  WebhookUploadSettings,
  WebhookUploadSettingsSaved,
} from './generated/apiTypes'
import { downloadFile, getData, postData } from './http'
import { api, type Narrowed } from './typedApi'
import type { LibraryType, TitleType } from '../utils/mediaTypes'

export type AssetUploadRunOptions = AssetUploadRunRequest

export type AssetUploadRunResponse = AssetUploadStarted

export type PlexSingleUploadPayload = AssetUploadSingleManualRequest

export type PlexSearchItem = ServerSearchItem

export type PlexSearchResponse = ServerSearchResults

export type PlexWebhookSettings = WebhookUploadSettings

// The page always sends every webhook setting
export type PlexWebhookSettingsPayload = Required<PlexWebhookSettingsRequest>

export type PlexManualSettings = ManualUploadSettings

// The page always sends every manual setting
export type PlexManualSettingsPayload = Required<PlexManualSettingsRequest>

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

// A library as the page keeps it once read: its key and its type as text
export type AssetUploadLibrary = { title: string; key: string; type: string; enabled: boolean }

export type AssetUploadLibraryConfig = { instance_name: string; libraries: AssetUploadLibrary[] }

export type AssetUploadLibraryOverrideSettings = UploadLibraryOverride

// The page always sends its libraries, as it keeps them
export type AssetUploadLibraryOverridePayload = Narrowed<PlexLibraryOverrideSettingsRequest, { configs: AssetUploadLibraryConfig[] }>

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
  return api('POST /api/posterflow/asset-upload/run', { body: payload })
}

export const runPlexSingleUpload = async (payload: PlexSingleUploadPayload): Promise<AssetUploadRunResponse> => {
  return api('POST /api/posterflow/asset-upload/run-single', { body: payload })
}

export const searchPlexItems = async (
  query: string,
  mediaType?: TitleType,
  limit: number = 25,
): Promise<PlexSearchResponse> => {
  return api('GET /api/posterflow/asset-upload/plex-search', { query: { q: query, limit, media_type: mediaType || undefined } })
}

export type PlexWebhookTokenResponse = WebhookToken

export const getPlexWebhookToken = async (): Promise<PlexWebhookTokenResponse> => {
  return api('GET /api/posterflow/asset-upload/webhook-token')
}

export const regeneratePlexWebhookToken = async (): Promise<WebhookTokenReplaced> => {
  return api('POST /api/posterflow/asset-upload/webhook-token/regenerate')
}

export const getPlexWebhookSettings = async (): Promise<PlexWebhookSettings> => {
  return api('GET /api/posterflow/asset-upload/webhook-settings')
}

export const getPlexManualSettings = async (): Promise<PlexManualSettings> => {
  return api('GET /api/posterflow/asset-upload/manual-settings')
}

export const savePlexManualSettings = async (payload: PlexManualSettingsPayload): Promise<ManualUploadSettingsSaved> => {
  return api('POST /api/posterflow/asset-upload/manual-settings', { body: payload })
}

export const savePlexWebhookSettings = async (payload: PlexWebhookSettingsPayload): Promise<WebhookUploadSettingsSaved> => {
  return api('POST /api/posterflow/asset-upload/webhook-settings', { body: payload })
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
  return api('GET /api/posterflow/asset-upload/library-override')
}

export const saveAssetUploadLibraryOverrideSettings = async (
  payload: AssetUploadLibraryOverridePayload,
): Promise<UploadLibraryOverrideSaved> => {
  return api('POST /api/posterflow/asset-upload/library-override', { body: payload })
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
