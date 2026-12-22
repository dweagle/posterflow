import type {
  AssetUploadCacheClearRequest,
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
  PlexWebhookDedupeClearRequest,
  PlexWebhookSettingsRequest,
  ServerSearchItem,
  ServerSearchResults,
  UploadCacheCleared,
  UploadCachePage,
  UploadCacheSummary,
  UploadLibraryOverride,
  UploadLibraryOverrideSaved,
  WebhookDedupeCleared,
  WebhookDedupeEntries,
  WebhookDedupeEntry,
  WebhookStats,
  WebhookStatsReset,
  WebhookToken,
  WebhookTokenReplaced,
  WebhookUploadSettings,
  WebhookUploadSettingsSaved,
} from './generated/apiTypes'
import { downloadFile } from './http'
import { api, type Narrowed, type QueryOf } from './typedApi'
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

export type PlexWebhookStats = WebhookStats

// The page clears a lock by a kind of library
export type PlexWebhookDedupeClearPayload = Narrowed<PlexWebhookDedupeClearRequest, { media_type?: LibraryType }>

export type PlexWebhookDedupeEntry = WebhookDedupeEntry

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

// What the page keeps of the upload cache. The cache as read and as answered by a clear both fit
export type AssetUploadCacheSummary = Pick<UploadCacheCleared, 'entries_count' | 'total_library_refs' | 'total_edition_refs' | 'entries'>

export type AssetUploadCacheEntriesQuery = QueryOf<'GET /api/posterflow/asset-upload/upload-cache/entries'>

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
  return api('GET /api/posterflow/asset-upload/webhook-stats')
}

export const resetPlexWebhookStats = async (): Promise<WebhookStatsReset> => {
  return api('POST /api/posterflow/asset-upload/webhook-stats/reset')
}

export const clearPlexWebhookDedupe = async (payload: PlexWebhookDedupeClearPayload): Promise<WebhookDedupeCleared> => {
  return api('POST /api/posterflow/asset-upload/webhook-dedupe/clear', { body: payload })
}

export const getPlexWebhookDedupeEntries = async (
  query: string,
  mediaType?: LibraryType,
  limit: number = 25,
): Promise<WebhookDedupeEntries> => {
  return api('GET /api/posterflow/asset-upload/webhook-dedupe/entries', { query: { q: query, limit, media_type: mediaType || undefined } })
}

export const getAssetUploadLibraryOverrideSettings = async (): Promise<AssetUploadLibraryOverrideSettings> => {
  return api('GET /api/posterflow/asset-upload/library-override')
}

export const saveAssetUploadLibraryOverrideSettings = async (
  payload: AssetUploadLibraryOverridePayload,
): Promise<UploadLibraryOverrideSaved> => {
  return api('POST /api/posterflow/asset-upload/library-override', { body: payload })
}

export const getAssetUploadCache = async (): Promise<UploadCacheSummary> => {
  return api('GET /api/posterflow/asset-upload/upload-cache')
}

export const getAssetUploadCacheEntries = async (params?: AssetUploadCacheEntriesQuery): Promise<UploadCachePage> => {
  // An empty search is left out of the address
  return api('GET /api/posterflow/asset-upload/upload-cache/entries', { query: { ...params, q: params?.q || undefined } })
}

export const clearAssetUploadCache = async (payload?: AssetUploadCacheClearRequest): Promise<UploadCacheCleared> => {
  return api('POST /api/posterflow/asset-upload/upload-cache/clear', { body: payload })
}

export const downloadAssetUploadCacheExport = (): Promise<void> => {
  return downloadFile('/api/posterflow/asset-upload/upload-cache/export', { fallbackName: 'asset_upload_cache_export.json' })
}
