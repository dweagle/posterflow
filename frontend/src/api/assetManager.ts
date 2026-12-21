import type { LibraryType, MediaGroup, TitleType, TmdbType } from '../utils/mediaTypes'
import type { DriveStyleKey } from '../utils/posterStyles'
import { tmdbPageUrl } from '../utils/tmdb'
import axios from 'axios'
import client, { API_URL, getData, postData, putData, deleteData } from './http'
import type { AssetRenameStarted } from './generated/apiTypes'
import { api } from './typedApi'
import type { JobStatus } from '../utils/jobStatuses'

// Poster types and functions
// Display fallback for the blank-destination default until GET /config reports the
// backend's actual one (default_destination) — native installs root it elsewhere.
export const DEFAULT_POSTER_DESTINATION = '/config/posters/assets'

export interface PosterConfig {
  destination: string
  default_destination?: string  // backend's blank-destination fallback, from GET /config
  is_docker?: boolean  // install type, from GET /config — drives volume-vs-folder help text
  asset_folders: boolean
  dry_run: boolean
  match_threshold: number
  action_type: string  // 'copy', 'move', 'hardlink', or 'symlink'
}


export interface DrivePriority {
  drive_ids: number[]
  enabled_styles: string[]
}

// An unmatched row that already has a placed folder detection can't use (yearless folder,
// stale id tag, or a name it can't look up). The folder name is what needs fixing.
export interface UnmatchedAttention {
  reason: 'yearless_folder' | 'stale_tag' | 'unfindable' | string
  folder: string
  message: string
}

export interface UnmatchedStats {
  summary: {
    movies: { total: number; unmatched: number; percent_complete: number; released?: number; unreleased?: number; attention?: number }
    shows: { total: number; unmatched: number; percent_complete: number; continuing?: number; upcoming?: number; attention?: number }
    seasons: { total: number; unmatched: number; percent_complete: number }
    collections: { total: number; unmatched: number; percent_complete: number; attention?: number }
    // Episode cards only: the episodes the media servers list, and the ones with no card file.
    episodes?: { total: number; unmatched: number; percent_complete: number }
    grand_total: { total: number; unmatched: number; percent_complete: number; attention?: number }
    by_library: {
      [libraryName: string]: {
        movies?: { total: number; unmatched: number; percent_complete: number }
        shows?: { total: number; unmatched: number; percent_complete: number }
        collections?: { total: number; unmatched: number; percent_complete: number; library_type?: string }
        episodes?: { total: number; unmatched: number; percent_complete: number }
      }
    }
  }
  unmatched: {
    movies: Array<{ title: string; year: number; instance: string; attention?: UnmatchedAttention | null; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null; poster_url?: string | null; thumb_url?: string | null; available?: boolean | null; source?: string | null; added?: string | null; release_date?: string | null }>
    shows: Array<{ title: string; year: number; missing_seasons: number[]; missing_main_poster: boolean; missing_episodes?: string[]; episode_count?: number; instance: string; attention?: UnmatchedAttention | null; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null; poster_url?: string | null; thumb_url?: string | null; available?: boolean | null; source?: string | null; added?: string | null; release_date?: string | null }>
    collections: Array<{ title: string; year: number; instance: string; attention?: UnmatchedAttention | null; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null; poster_url?: string | null; thumb_url?: string | null; available?: boolean | null; source?: string | null; added?: string | null; release_date?: string | null }>
  }
  last_run: string | null
}

export interface PosterSearchDrive {
  drive_id: string
  drive_name: string
  drive_type: DriveStyleKey
  style_type: string
  is_custom: boolean
  poster_id: number
  image_url: string
  // Absolute path on disk, so a hit can be pinned as a poster override.
  file_path: string
}

export interface PosterSearchItem {
  poster_name: string
  drives: PosterSearchDrive[]
  drive_count: number
}

export interface PosterSearchResponse {
  query: string
  count: number
  items: PosterSearchItem[]
}

export type ArtworkSearchType = 'logo' | 'background' | 'squareart' | 'card'

export interface ArtworkSearchDrive {
  drive_id: string
  drive_name: string
  drive_type: 'artwork' | 'custom'
  is_custom: boolean
  artwork_id: number
  image_url: string
  file_path: string
}

export interface ArtworkSearchItem {
  artwork_name: string
  artwork_type: ArtworkSearchType
  drives: ArtworkSearchDrive[]
  drive_count: number
}

export interface ArtworkSearchResponse {
  query: string
  count: number
  items: ArtworkSearchItem[]
}

export const getPosterConfig = async (): Promise<PosterConfig> => {
  return getData('/api/posterflow/config')
}

export const savePosterConfig = async (config: PosterConfig) => {
  return postData('/api/posterflow/config', config)
}

export const startAssetRename = async (dryRun: boolean = false): Promise<AssetRenameStarted> => {
  return api('POST /api/posterflow/asset-rename', { body: { dry_run: dryRun } })
}

export interface BorderReplacerRunOptions {
  dry_run?: boolean
}

export const runBorderReplacer = async (options?: BorderReplacerRunOptions): Promise<{
  success: boolean;
  job_id: number;
  status: string;
  message: string;
}> => {
  const payload = options?.dry_run ? { dry_run: true } : undefined
  return postData('/api/posterflow/border-replacer/run', payload)
}

// --- Border overlay frames (bundled presets + user uploads) ---

export interface BorderOverlay {
  name: string
  source: 'preset' | 'user'
}

export const listBorderOverlays = async (): Promise<{ overlays: BorderOverlay[] }> => {
  return getData('/api/posterflow/border-replacer/overlays')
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

export const deleteBorderOverlay = async (name: string): Promise<{ success: boolean; deleted: string }> => {
  return deleteData(`/api/posterflow/border-replacer/overlays/${encodeURIComponent(name)}`)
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
  return getData('/api/posterflow/priority')
}

export const saveDrivePriority = async (priority: DrivePriority) => {
  return postData('/api/posterflow/priority', priority)
}

export const getUnmatchedStats = async (): Promise<UnmatchedStats> => {
  return getData('/api/posterflow/unmatched-stats')
}

export const startUnmatchedDetection = async (): Promise<{ success: boolean; job_id: number; status: string; message: string }> => {
  return postData('/api/posterflow/detect-unmatched')
}

// One entry on the unmatched ignore list — items the user hid from unmatched
// detection. Identified by ids when available, else title+year.
export interface UnmatchedIgnoreItem {
  media_type: TitleType
  title: string
  year?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export const getUnmatchedIgnoreItems = async (): Promise<{ items: UnmatchedIgnoreItem[] }> => {
  return getData('/api/posterflow/unmatched-ignore-items')
}

export const addUnmatchedIgnoreItem = async (item: UnmatchedIgnoreItem): Promise<{ items: UnmatchedIgnoreItem[] }> => {
  return postData('/api/posterflow/unmatched-ignore-items', item)
}

export const removeUnmatchedIgnoreItem = async (item: UnmatchedIgnoreItem): Promise<{ items: UnmatchedIgnoreItem[] }> => {
  return postData('/api/posterflow/unmatched-ignore-items/remove', item)
}

export interface TmdbCandidate {
  // null for a TVDB fallback row (source 'tvdb'): the show isn't on TMDB at all.
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  title: string
  year: number | null
  poster_url: string | null
  overview: string
  popularity: number
  media_type: TitleType | 'person'
  match_reason: string
  // True when this candidate was resolved directly from a carried *arr id
  // (exact, language-independent) rather than from the fuzzy title search.
  auto_matched?: boolean
  source?: 'tmdb' | 'tvdb'
}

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

export const searchUnmatchedTmdb = async (params: {
  title: string
  year: number | null
  type: TitleType | 'person'
  // Authoritative refs from Plex/*arr; when present the backend resolves the
  // exact TMDB entity by id and pins it to the top of the candidate list.
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  // Shows TMDB doesn't know fall through to TheTVDB when a key is configured.
  tvdb_fallback?: boolean
}): Promise<{ candidates: TmdbCandidate[] }> => {
  return postData('/api/posterflow/unmatched-tmdb-search', params)
}

// ---------------------------------------------------------------------------
// Unmatched match report ("why isn't this matching")
// ---------------------------------------------------------------------------

export interface MatchReportVerdict {
  level: 'problem' | 'ok' | 'info'
  code: string
  message: string
}

export interface MatchReportCandidate {
  title: string | null
  year: number | null
  type?: string | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  drive: string | null
  files: string[]
  season_numbers: number[]
  // True when the set includes a non-season (main poster) file.
  has_main?: boolean
  // Artwork reports only: which artwork types this box carries.
  artwork_types?: string[] | null
  // Tag-looking text the id parser rejected ("{tvdb-475672 }" etc.).
  malformed_tags?: string[]
  // Ids found on the files of an id-less nested asset (tag on the wrong level).
  file_ids?: { tmdb_id: number | null; tvdb_id: number | null; imdb_id: string | null } | null
  found_by: 'id' | 'title'
  matched: boolean
  reason: string
  newest_file: string | null
}

export interface MatchReportLibraryRecord {
  instance: string | null
  title: string | null
  year: number | null
  folder: string | null
  folder_has_year: boolean
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  monitored: boolean | null
  // Radarr: tba/announced/incinemas/released — Sonarr: upcoming/continuing/ended.
  status: string | null
  // Movies: has_file; series: has_episodes; collections: null.
  available: boolean | null
  // "plex"/"jellyfin"/"tofa" for media-server-sourced records, "manual" for manual
  // entries; absent for arr records (whose monitored/status/available are real)
  source?: string | null
  alternate_titles: string[]
  seasons_with_episodes: number[]
}

// A resolved reference carries ids + title/year; otherwise `skipped`, `error`, or
// `missing` (Plex: reachable but the item isn't in any library) says why.
export interface MatchReportServerEntry {
  instance?: string | null
  type?: string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  title?: string | null
  year?: number | null
  library?: string | null
  missing?: boolean
  error?: string
}

export interface MatchReportReference {
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  title?: string
  year?: number | null
  // Media server only: which library/instance the item was found in.
  library?: string | null
  instance?: string | null
  type?: string | null
  // Media server only: one outcome per configured server (found/missing/error).
  servers?: MatchReportServerEntry[]
  // TMDB/TVDB only: the source's alias list (capped; total says how many exist).
  alternate_titles?: string[]
  alternate_titles_total?: number
  skipped?: string
  error?: string
  missing?: string
}

// The organized destination's folder for this item, parsed by the same scanner unmatched
// detection uses, so the report can explain a placed poster that still reads as unmatched.
export interface MatchReportPlaced {
  layout: 'folders' | 'flat'
  name: string
  files: string[]
  year: number | null
  type: string | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  season_numbers: number[]
  has_main: boolean
  matched: boolean
  reason: string
  // Whether unmatched detection's lookup (tmdb/tvdb id or title prefix) would find this folder.
  retrievable?: boolean | null
  retrieved_by?: string | null
  id_conflicts: string[]
  siblings: string[]
}

export interface MatchReport {
  generated_at: string
  app_version: string
  item: {
    media_type: MediaGroup
    title: string
    year: number | null
    tmdb_id: number | null
    tvdb_id: number | null
    imdb_id: string | null
    missing_seasons: number[]
    missing_main?: boolean
    artwork_type?: 'logo' | 'background' | 'squareart' | null
  }
  verdicts: MatchReportVerdict[]
  library: {
    found: boolean
    records: MatchReportLibraryRecord[]
    effective_ids: { tmdb_id: number | null; tvdb_id: number | null; imdb_id: string | null }
    // Instance the effective ids came from (Sonarr/Radarr/Plex as named in Settings),
    // or "unmatched cache" when no live record was found.
    ids_source: string
    manual_entry: boolean
    on_ignore_list: boolean
  }
  reference: { tmdb: MatchReportReference; tvdb: MatchReportReference; plex: MatchReportReference }
  drives: {
    scanned: { name: string; style_type: string; last_synced: string | null; missing: boolean }[]
    total_assets: number
    error: string | null
  }
  candidates: { considered: number; shown: number; omitted: number; id_pool?: number; items: MatchReportCandidate[] }
  // Only-when-nothing-matched extras (also rendered in the text report).
  nonpriority_hits?: { title: string | null; year: number | null; drive: string | null; reason: string; files: string[] }[]
  unscannable?: { file: string; drive_dir: string; reason: string }[]
  close_titles?: { title: string | null; year: number | null; similarity: number; files: string[] }[]
  // null = nothing placed for this title (or an artwork report, which skips the check).
  placed?: MatchReportPlaced | null
}

export interface MatchReportResponse {
  report: MatchReport
  report_text: string
  filename: string
}

export interface MatchReportRequest {
  media_type: MediaGroup
  title: string
  year?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  missing_seasons?: number[] | null
  missing_main?: boolean
  artwork_type?: 'logo' | 'background' | 'squareart' | null
}

export interface MatchReportJobStatus {
  job_id: number
  // Job statuses plus "expired": the job finished but its report left the server's store.
  status: JobStatus | 'expired'
  progress: number
  message: string | null
  error: string | null
  result: MatchReportResponse | null
}

// The report runs as a background job (it rescans every priority drive, which outlives a
// reverse proxy's request timeout on a big library); start it, then poll for the result.
export const startUnmatchedMatchReport = async (
  params: MatchReportRequest,
): Promise<{ job_id: number; message: string; status: string }> => {
  return postData('/api/posterflow/unmatched-match-report', params)
}

export const getUnmatchedMatchReport = async (jobId: number): Promise<MatchReportJobStatus> => {
  return getData(`/api/posterflow/unmatched-match-report/${jobId}`)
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
  return getData('/api/stats/poster-search', {
    params: {
      q: query,
      limit,
    },
  })
}

export const searchArtwork = async (
  query: string,
  types?: ArtworkSearchType[],
  limit: number = 200,
): Promise<ArtworkSearchResponse> => {
  return getData('/api/stats/artwork-search', {
    params: { q: query, limit, ...(types && types.length ? { types: types.join(',') } : {}) },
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

export interface FallbackItem {
  title: string
  year: number | null
  type: TitleType
  season?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  available?: boolean | null
  source?: string | null
  drive_id?: string | null
  slot?: string | null
  file?: string | null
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

export interface PosterOverride {
  id: number
  media_type: TitleType
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  title: string
  year?: number | null
  domain?: 'poster' | 'artwork'
  scope: 'slot' | 'set'
  season?: number | null
  slot?: OverrideArtSlot | null
  drive_id: string
  // Slot-scope poster picks: the exact drive file to use (absolute path); null = the whole drive.
  file?: string | null
}

// A library item the Asset Renamer places for (from its configured media sources).
export interface LibraryItem {
  media_type: TitleType
  title: string
  year: number | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  seasons: number[]
  // The instance/library that supplied it, e.g. "Radarr" or "Plex (Movies)".
  source: string
  poster_url?: string | null
  thumb_url?: string | null
}

export interface LibrarySearchResponse {
  query: string
  count: number
  total: number
  items: LibraryItem[]
}

// First call on a cold cache fetches the media sources (seconds); refresh forces that.
export const searchLibraryItems = async (
  query: string,
  opts: { limit?: number; refresh?: boolean } = {},
): Promise<LibrarySearchResponse> => {
  return getData('/api/posterflow/library-search', {
    params: { q: query, limit: opts.limit ?? 50, ...(opts.refresh ? { refresh: 'true' } : {}) },
  })
}

// One slot of an item for compare/override lookups: a season (posters) or an artwork slot.
export interface CompareTarget {
  season: number | null
  slot: string | null
}

export const getPosterOverrides = async (): Promise<PosterOverride[]> => {
  return getData('/api/posterflow/overrides')
}

export const savePosterOverride = async (input: Omit<PosterOverride, 'id'>): Promise<PosterOverride> => {
  return postData('/api/posterflow/overrides', input)
}

export const deletePosterOverride = async (id: number): Promise<void> => {
  await deleteData<void>(`/api/posterflow/overrides/${id}`)
}

// One drive's poster for an item/slot in the side-by-side compare view.
export interface CompareCandidate {
  drive_id: string
  drive_name: string
  file: string
  used: boolean
}

export interface DriveUsage {
  drive_id: string
  name: string
  style?: string
  count: number
  outranked?: number
}

export interface PosterStyleStats {
  style_counts: Record<string, number>
  drive_usage?: DriveUsage[]
  artwork_drive_usage?: DriveUsage[]
}

// The last rename's per-item lists; megabytes on a big library, so only the views that show them fetch these
export interface PosterStatsItems {
  style_fallbacks: Record<string, FallbackItem[]>
  drive_outranked: Record<string, FallbackItem[]>
  artwork_drive_items: Record<string, FallbackItem[]>
  artwork_drive_outranked: Record<string, FallbackItem[]>
}

export const getPosterStats = async (): Promise<PosterStyleStats> => {
  return getData('/api/posterflow/stats')
}

// The report packs a season's episode cards into one entry: the show's details once, the
// source `folder`, and `cards` = slot → file name. The views work with one item per card.
export type PackedCards = FallbackItem & { folder: string; cards: Record<string, string> }

export const unpackCards = (lists: Record<string, (FallbackItem | PackedCards)[]> | undefined): Record<string, FallbackItem[]> =>
  Object.fromEntries(Object.entries(lists ?? {}).map(([driveId, listed]) => [driveId, listed.flatMap((entry): FallbackItem[] => {
    if (!('cards' in entry)) return [entry]
    const { folder, cards, ...show } = entry
    const slash = folder.includes('\\') ? '\\' : '/'
    return Object.entries(cards).map(([slot, name]) => ({ ...show, season: null, slot, file: `${folder}${slash}${name}` }))
  })]))

export const getPosterStatsItems = async (): Promise<PosterStatsItems> => {
  const items = await getData<PosterStatsItems>('/api/posterflow/stats/items')
  return { ...items, artwork_drive_items: unpackCards(items.artwork_drive_items), artwork_drive_outranked: unpackCards(items.artwork_drive_outranked) }
}
