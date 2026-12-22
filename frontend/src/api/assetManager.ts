import type { LibraryType, MediaGroup, TitleType, TmdbType } from '../utils/mediaTypes'
import { tmdbPageUrl } from '../utils/tmdb'
import axios from 'axios'
import client, { API_URL, getData, postData, putData, deleteData } from './http'
import type {
  ArtworkDriveUsage, ArtworkSearchItem, ArtworkSearchResponse, AssetRenameStarted, BorderOverlay, BorderOverlayDeleted, BorderOverlays,
  BorderReplacerRunRequest, DrivePriority, DriveUsage as PosterDriveUsage, JobStarted, LibraryItem, LibrarySearchResults, MatchReportCandidate,
  MatchReportRequest as MatchReportBody, MatchReportResult, MatchReportStatus, MatchReportVerdict, PosterOverrideInput, PosterSearchResponse,
  RenamedArtwork, RenamedCards, RenamedPoster, RenamerConfig, RenameStats, RenameStatsItems, SavedPosterOverride, Succeeded, TmdbCandidate,
  TmdbSearchResults, UnmatchedAttention, UnmatchedIgnoreItem as UnmatchedIgnoreBody, UnmatchedIgnoreList, UnmatchedResults,
  UnmatchedTmdbSearchRequest,
} from './generated/apiTypes'
import { api, type Narrowed } from './typedApi'

// Poster types and functions
// Display fallback for the blank-destination default until GET /config reports the
// backend's actual one (default_destination) — native installs root it elsewhere.
export const DEFAULT_POSTER_DESTINATION = '/config/posters/assets'

// The Asset Renamer's settings as the page holds them: what was read, with the page's edits
export type PosterConfig = RenamerConfig

export type { DrivePriority }

// An unmatched row's attention note: it already has a placed folder detection can't use (yearless
// folder, stale id tag, or a name it can't look up). The folder name is what needs fixing.
export type { UnmatchedAttention }

// The last Unmatched run's counts and titles
export type UnmatchedStats = UnmatchedResults

export type ArtworkSearchType = ArtworkSearchItem['artwork_type']

export const getPosterConfig = async (): Promise<PosterConfig> => {
  return api('GET /api/posterflow/config')
}

export const savePosterConfig = async (config: PosterConfig): Promise<Succeeded> => {
  return api('POST /api/posterflow/config', { body: config })
}

export const startAssetRename = async (dryRun: boolean = false): Promise<AssetRenameStarted> => {
  return api('POST /api/posterflow/asset-rename', { body: { dry_run: dryRun } })
}

export type BorderReplacerRunOptions = Pick<BorderReplacerRunRequest, 'dry_run'>

export const runBorderReplacer = async (options?: BorderReplacerRunOptions): Promise<JobStarted> => {
  const payload = options?.dry_run ? { dry_run: true } : undefined
  return api('POST /api/posterflow/border-replacer/run', { body: payload })
}

// --- Border overlay frames (bundled presets + user uploads) ---

export type { BorderOverlay }

export const listBorderOverlays = async (): Promise<BorderOverlays> => {
  return api('GET /api/posterflow/border-replacer/overlays')
}

export const uploadBorderOverlay = async (
  file: File,
): Promise<{ success: boolean; name: string; source: string }> => {
  const formData = new FormData()
  formData.append('file', file)
  return postData('/api/posterflow/border-replacer/overlays/upload', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export const deleteBorderOverlay = async (name: string): Promise<BorderOverlayDeleted> => {
  return api('DELETE /api/posterflow/border-replacer/overlays/{name}', { path: { name } })
}

export interface BorderPreviewParams {
  style: string
  color?: string
  border_width?: number
  gradient_colors?: string[]
  gradient_direction?: string
  overlay?: string
  remove_existing?: boolean
  inner_effect?: string
  inner_color?: string
  inner_opacity?: number
  inner_width?: number
  fade_width?: number
  corner_radius?: number
  passthrough?: boolean
}

// Render a sample drive poster with the given border options; returns a PNG blob
// the caller turns into an object URL (preview images need the auth header).
export const fetchBorderPreview = async (params: BorderPreviewParams): Promise<Blob> => {
  const query = new URLSearchParams()
  query.set('style', params.style)
  if (params.color) query.set('color', params.color)
  if (params.border_width != null) query.set('border_width', String(params.border_width))
  if (params.gradient_colors?.length) query.set('gradient_colors', params.gradient_colors.join(','))
  if (params.gradient_direction) query.set('gradient_direction', params.gradient_direction)
  if (params.overlay) query.set('overlay', params.overlay)
  if (params.remove_existing) query.set('remove_existing', 'true')
  if (params.inner_effect) query.set('inner_effect', params.inner_effect)
  if (params.inner_color) query.set('inner_color', params.inner_color)
  if (params.inner_opacity != null) query.set('inner_opacity', String(params.inner_opacity))
  if (params.inner_width != null) query.set('inner_width', String(params.inner_width))
  if (params.fade_width != null) query.set('fade_width', String(params.fade_width))
  if (params.corner_radius) query.set('corner_radius', String(params.corner_radius))
  if (params.passthrough) query.set('passthrough', 'true')
  const resp = await client.get(
    `/api/posterflow/border-replacer/preview?${query.toString()}`,
    { responseType: 'blob' },
  )
  return resp.data as Blob
}

export const getDrivePriority = async (): Promise<DrivePriority> => {
  return api('GET /api/posterflow/priority')
}

export const saveDrivePriority = async (priority: DrivePriority): Promise<Succeeded> => {
  return api('POST /api/posterflow/priority', { body: priority })
}

export const getUnmatchedStats = async (): Promise<UnmatchedStats> => {
  return api('GET /api/posterflow/unmatched-stats')
}

export const startUnmatchedDetection = async (): Promise<JobStarted> => {
  return api('POST /api/posterflow/detect-unmatched')
}

// One title on the unmatched ignore list, the titles hidden from unmatched
// detection. Identified by ids when available, else title+year.
export type UnmatchedIgnoreItem = Narrowed<UnmatchedIgnoreBody, { media_type: TitleType }>

export const getUnmatchedIgnoreItems = async (): Promise<UnmatchedIgnoreList> => {
  return api('GET /api/posterflow/unmatched-ignore-items')
}

export const addUnmatchedIgnoreItem = async (item: UnmatchedIgnoreItem): Promise<UnmatchedIgnoreList> => {
  return api('POST /api/posterflow/unmatched-ignore-items', { body: item })
}

export const removeUnmatchedIgnoreItem = async (item: UnmatchedIgnoreItem): Promise<UnmatchedIgnoreList> => {
  return api('POST /api/posterflow/unmatched-ignore-items/remove', { body: item })
}

// One search hit. Its tmdb_id is null for a TVDB fallback row (source 'tvdb'): the show isn't on TMDB at all.
// auto_matched marks the hit found straight from a carried id, not from the title search.
export type { TmdbCandidate }

// Identity and link for a candidate: TMDB rows key on tmdb_id; TVDB fallback rows
// (tmdb_id null) key on tvdb_id and link to TheTVDB.
export const tmdbCandidateKey = (c: TmdbCandidate): string =>
  c.tmdb_id != null ? `${c.media_type}:tmdb-${c.tmdb_id}` : `${c.media_type}:tvdb-${c.tvdb_id ?? 0}`

// The kind TMDB has a candidate as, under TMDB's own name; none for a person
export const tmdbCandidateType = (c: TmdbCandidate): TmdbType | null =>
  c.media_type === 'show' ? 'tv' : c.media_type === 'person' ? null : c.media_type

export const tmdbCandidateLink = (c: TmdbCandidate): { url: string; label: 'TMDB' | 'TVDB' } => {
  if (c.tmdb_id == null && c.tvdb_id) {
    return { url: `https://thetvdb.com/dereferrer/series/${c.tvdb_id}`, label: 'TVDB' }
  }
  return { url: tmdbPageUrl(tmdbCandidateType(c) ?? 'person', c.tmdb_id as number), label: 'TMDB' }
}

// The search endpoint rejects with a 400 naming the key when none is saved; callers show the
// no-key hint off that rather than guessing from settings that may not have loaded yet.
export const isTmdbKeyMissingError = (err: unknown): boolean =>
  axios.isAxiosError(err) && err.response?.status === 400 && /api key/i.test(String(err.response.data?.detail ?? ''))

// Why a search failed: the backend's own reason when it gave one
export const tmdbSearchFailure = (err: unknown): string => {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  return typeof detail === 'string' && detail.trim() ? detail : 'The TMDB search failed. Try again.'
}

// A search as the pages send it. With ids from Plex or an Arr, the backend finds that exact title and lists
// it first. With tvdb_fallback, a show TMDB doesn't know is looked up on TheTVDB when a key is saved.
export type TmdbSearchParams = Narrowed<UnmatchedTmdbSearchRequest, { year: number | null; type: TitleType | 'person' }>

export const searchUnmatchedTmdb = async (params: TmdbSearchParams): Promise<TmdbSearchResults> => {
  return api('POST /api/posterflow/unmatched-tmdb-search', { body: params })
}

// ---------------------------------------------------------------------------
// Unmatched match report ("why isn't this matching")
// ---------------------------------------------------------------------------

export type { MatchReportCandidate, MatchReportVerdict }

export type MatchReportResponse = MatchReportResult

// What a report is asked for, by the names the app has for a group of titles and a kind of artwork
export type MatchReportRequest = Narrowed<MatchReportBody, {
  media_type: MediaGroup
  artwork_type?: 'logo' | 'background' | 'squareart' | null
}>

// A report job's state. "expired" means the job finished but its report left the server's store
export type MatchReportJobStatus = MatchReportStatus

// The report runs as a background job (it rescans every priority drive, which outlives a
// reverse proxy's request timeout on a big library); start it, then poll for the result.
export const startUnmatchedMatchReport = async (params: MatchReportRequest): Promise<JobStarted> => {
  return api('POST /api/posterflow/unmatched-match-report', { body: params })
}

export const getUnmatchedMatchReport = async (jobId: number): Promise<MatchReportJobStatus> => {
  return api('GET /api/posterflow/unmatched-match-report/{job_id}', { path: { job_id: jobId } })
}

// Save a generated report as a .txt download (dropped straight into Discord/forums).
export const downloadMatchReport = (response: MatchReportResponse): void => {
  const blob = new Blob([response.report_text], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = response.filename
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

// ---------------------------------------------------------------------------
// Manual Media Entries
// ---------------------------------------------------------------------------

export interface ManualMediaEntry {
  id: number
  title: string
  year: number | null
  media_type: LibraryType
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  seasons: number[]
  created_at: string | null
}

export const listManualMedia = async (): Promise<{ entries: ManualMediaEntry[] }> => {
  return getData('/api/posterflow/manual-media')
}

export const addManualMedia = async (payload: {
  title: string
  year: number | null
  media_type: LibraryType
  seasons_count: number | null
  include_specials: boolean
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
}): Promise<{ success: boolean; entry: ManualMediaEntry }> => {
  return postData('/api/posterflow/manual-media', payload)
}

export const deleteManualMedia = async (id: number): Promise<{ success: boolean; deleted_id: number }> => {
  return deleteData(`/api/posterflow/manual-media/${id}`)
}

export const searchPosters = async (query: string, limit: number = 200): Promise<PosterSearchResponse> => {
  return api('GET /api/stats/poster-search', { query: { q: query, limit } })
}

export const searchArtwork = async (
  query: string,
  types?: ArtworkSearchType[],
  limit: number = 200,
): Promise<ArtworkSearchResponse> => {
  return api('GET /api/stats/artwork-search', {
    query: { q: query, limit, ...(types && types.length ? { types: types.join(',') } : {}) },
  })
}

// Flow types and functions
export interface FlowJobConfig {
  enabled: boolean
  stop_on_error: boolean
}

export interface IdarrFlowJobConfig {
  enabled: boolean
  stop_on_error: boolean
  scope_indices: number[]
  sync_after_run: boolean
}

export interface CleanupFlowJobConfig {
  enabled: boolean
  delete_unknown: boolean
}

/** Sync Drives step. Poster and artwork drives are separate drive types, each opt-in. */
export interface SyncFlowJobConfig extends FlowJobConfig {
  posters: boolean
  artwork: boolean
}

export interface FlowConfig {
  idarr: IdarrFlowJobConfig
  sync_drives: SyncFlowJobConfig
  rename_assets: FlowJobConfig
  detect_unmatched: FlowJobConfig
  border_replacer: FlowJobConfig
  asset_upload: FlowJobConfig
  cleanup_assets: CleanupFlowJobConfig
}

export interface FlowResult {
  job_id: number
  success: boolean
  message?: string
  jobs_run?: Array<{
    job: string
    success: boolean
    drives_synced?: number | null
    stats?: {
      total_matched?: number
      [key: string]: unknown
    } | null
    unmatched_count?: number | null
    [key: string]: unknown
  }>
  jobs_skipped?: Array<{
    job: string
    reason: string
  }>
  jobs_failed?: Array<{
    job: string
    error: string
  }>
  unmatched_detection?: UnmatchedStats
}

export interface FlowRunOptions {
  dry_run?: boolean
  workflow_id?: number | null
}


export const runFlow = async (options?: FlowRunOptions): Promise<FlowResult> => {
  const payload: Record<string, unknown> = {}
  if (options?.dry_run) payload.dry_run = true
  if (options?.workflow_id != null) payload.workflow_id = options.workflow_id
  return postData('/api/posterflow/flow/run', Object.keys(payload).length > 0 ? payload : undefined)
}

// Saved workflows (named combinations of flow steps)
export interface Workflow {
  id: number
  name: string
  is_default: boolean
  config: FlowConfig
}

export const listWorkflows = async (): Promise<Workflow[]> => {
  return getData('/api/posterflow/workflows')
}

export const createWorkflow = async (name: string, config?: FlowConfig): Promise<Workflow> => {
  return postData('/api/posterflow/workflows', config ? { name, config } : { name })
}

export const updateWorkflow = async (
  id: number,
  updates: { name?: string; config?: FlowConfig; is_default?: boolean }
): Promise<Workflow> => {
  return putData(`/api/posterflow/workflows/${id}`, updates)
}

export const deleteWorkflow = async (id: number): Promise<void> => {
  await deleteData<void>(`/api/posterflow/workflows/${id}`)
}

// One renamed file as the usage views list it: a poster, or an artwork file under its slot
export type FallbackItem = Omit<RenamedPoster, 'season'> & {
  season?: number | null
  slot?: string | null
  // Display-only source label, tagged when aggregating the All Drives view.
  drive_name?: string | null
  drive_style?: string | null
}

// Bare paths resolve against the page origin, not the backend — always prefix API_URL.
export const getDriveImageUrl = (path: string): string =>
  `${API_URL}/api/posterflow/drive-image?path=${encodeURIComponent(path)}`

// An episode card is pinned to its episode: the slot is its number, like 'S01E01'.
export type CardSlot = `S${number}E${number}`
export type OverrideArtSlot = 'logo' | 'background' | 'square' | CardSlot

// A saved pick. Its file is the whole path of the one drive file to use, or null for the whole drive
export type PosterOverride = SavedPosterOverride

// A pick as the pages send it: for a kind of title, by the names the app has for what it covers
export type PosterOverridePayload = Narrowed<PosterOverrideInput, {
  media_type: TitleType
  domain?: PosterOverride['domain']
  scope?: PosterOverride['scope']
  slot?: OverrideArtSlot | null
}>

export type { LibraryItem }

export type LibrarySearchResponse = LibrarySearchResults

// First call on a cold cache fetches the media sources (seconds); refresh forces that.
export const searchLibraryItems = async (
  query: string,
  opts: { limit?: number; refresh?: boolean } = {},
): Promise<LibrarySearchResponse> => {
  return api('GET /api/posterflow/library-search', {
    query: { q: query, limit: opts.limit ?? 50, ...(opts.refresh ? { refresh: true } : {}) },
  })
}

// One slot of an item for compare/override lookups: a season (posters) or an artwork slot.
export interface CompareTarget {
  season: number | null
  slot: string | null
}

export const getPosterOverrides = async (): Promise<PosterOverride[]> => {
  return api('GET /api/posterflow/overrides')
}

export const savePosterOverride = async (input: PosterOverridePayload): Promise<PosterOverride> => {
  return api('POST /api/posterflow/overrides', { body: input })
}

export const deletePosterOverride = async (id: number): Promise<void> => {
  await api('DELETE /api/posterflow/overrides/{override_id}', { path: { override_id: id } })
}

// One drive's poster for an item/slot in the side-by-side compare view.
export interface CompareCandidate {
  drive_id: string
  drive_name: string
  file: string
  used: boolean
}

// One drive's count as the usage views show it. Only a poster drive has a style
export type DriveUsage = ArtworkDriveUsage & Partial<Pick<PosterDriveUsage, 'style'>>

// The last rename's counts, by style and by drive
export type PosterStyleStats = RenameStats

// The last rename's per-item lists, with every episode card an item of its own. Megabytes on a big
// library, so only the views that show them fetch these
export type PosterStatsItems = Omit<RenameStatsItems, 'artwork_drive_items' | 'artwork_drive_outranked'> & {
  artwork_drive_items: Record<string, FallbackItem[]>
  artwork_drive_outranked: Record<string, FallbackItem[]>
}

export const getPosterStats = async (): Promise<PosterStyleStats> => {
  return api('GET /api/posterflow/stats')
}

// The report packs a season's episode cards into one entry: the show's details once, the
// source `folder`, and `cards` = slot → file name. The views work with one item per card.
export type PackedCards = RenamedCards

export const unpackCards = (lists: Record<string, (RenamedArtwork | PackedCards)[]>): Record<string, FallbackItem[]> =>
  Object.fromEntries(Object.entries(lists).map(([driveId, listed]) => [driveId, listed.flatMap((entry): FallbackItem[] => {
    if (!('cards' in entry)) return [entry]
    const { folder, cards, ...show } = entry
    const slash = folder.includes('\\') ? '\\' : '/'
    return Object.entries(cards).map(([slot, name]) => ({ ...show, season: null, slot, file: `${folder}${slash}${name}` }))
  })]))

export const getPosterStatsItems = async (): Promise<PosterStatsItems> => {
  const items = await api('GET /api/posterflow/stats/items')
  return { ...items, artwork_drive_items: unpackCards(items.artwork_drive_items), artwork_drive_outranked: unpackCards(items.artwork_drive_outranked) }
}
