import client, { API_URL, deleteData, getData, postData, putData } from './http'
import type { ReminderInput, ReminderOut, TmdbSearchResult as TmdbSearchAnswer } from './generated/apiTypes'
import { api } from './typedApi'
import type { TmdbType } from '../utils/mediaTypes'
import type { PosterStyleKey } from '../utils/posterStyles'
// Inlined as a data URI (Vite ?inline) so Photopea renders it without a network fetch.
// A remote-URL icon at our origin is passive mixed content on an http LAN instance — Chrome
// auto-upgrades it to https, the upgrade fails (no TLS), and the button shows with no image.
import pluginIcon from '../assets/photopea-plugin-icon.png?inline'

export interface MakerMonitorConfig {
  tmdb_api_key: string
  lookahead_days: number
  missing_retention_days: number
  drive_ids: number[]
  enable_discovery: boolean
  discovery_popularity: number
  discovery_vote_count: number
  discovery_max_results: number
  discovery_languages: string[]
}

export interface MakerMonitorShowResult {
  tmdb_id: string
  name: string
  homepage: string
  season_number: number
  date: string
  first_air_year: string
  poster_exists: boolean
  poster_url?: string
  overview?: string
  imdb_id?: string
  tvdb_id?: number | null
  external_sources: string[]
  date_source?: string
  alert?: MonitorAlert | null   // only on a premiere with no poster yet
}

export interface MonitorRemindChoice {
  days: number
  on: string
}

// Whether a needed premiere is counted and listed in the summary message: counted, dismissed, or held until remind_on
export interface MonitorAlert {
  state: 'on' | 'dismissed' | 'later'
  remind_on: string
  remind_choices: MonitorRemindChoice[]
}

export type MonitorAlertAction = 'dismiss' | 'later' | 'restore'

export interface MonitorAlertRequest {
  library_name: string
  library_type: string
  tmdb_id: string
  season_number: number
  action: MonitorAlertAction
  remind_days?: number
}

export interface MakerMonitorLibraryResult {
  library_name: string
  library_type: string
  total_scanned: number
  premieres_found: number
  posters_needed: number
  shows: MakerMonitorShowResult[]
}

export interface MakerMonitorRunResponse {
  lookahead_days: number
  range_start: string
  range_end: string
  total_scanned: number
  total_premieres: number
  total_needed: number
  libraries: MakerMonitorLibraryResult[]
  discovery?: MakerMonitorDiscoveryResult | null
}
export interface MakerDiscoveryTypeStatus {
  type: string
  have: boolean
  have_sources: string[]
  synced: boolean
  synced_sources: string[]
}

export interface MakerDiscoveryItem {
  name: string
  date: string
  popularity: number
  overview: string
  type: string
  homepage: string
  language: string
  poster_url?: string
  imdb_id?: string
  tvdb_id?: number | null
  statuses: MakerDiscoveryTypeStatus[]
}

export interface MakerMonitorDiscoveryResult {
  shows: MakerDiscoveryItem[]
  movies: MakerDiscoveryItem[]
}

export interface MakerMonitorRunRequest {
  config?: MakerMonitorConfig
  save_config?: boolean
}

export interface MakerMonitorRunQueuedResponse {
  job_id: number
  message: string
}

export const getMakerMonitorConfig = async (): Promise<MakerMonitorConfig> => {
  return getData<MakerMonitorConfig>('/api/maker-tools/monitor/config')
}

export const getMakerMonitorLastResult = async (): Promise<MakerMonitorRunResponse | Record<string, never>> => {
  return getData<MakerMonitorRunResponse | Record<string, never>>('/api/maker-tools/monitor/last-result')
}

/** Premieres still asking for a poster: the count on the sidebar and the Monitor tab. */
export const getMakerMonitorNeededCount = async (): Promise<{ count: number }> => {
  return getData<{ count: number }>('/api/maker-tools/monitor/needed-count')
}

export const setMakerMonitorAlert = async (payload: MonitorAlertRequest): Promise<MonitorAlert> => {
  return postData<MonitorAlert>('/api/maker-tools/monitor/alert', payload)
}

export const saveMakerMonitorConfig = async (config: MakerMonitorConfig): Promise<MakerMonitorConfig> => {
  return postData<MakerMonitorConfig>('/api/maker-tools/monitor/config', config)
}

export const runMakerMonitor = async (payload: MakerMonitorRunRequest): Promise<MakerMonitorRunQueuedResponse> => {
  return postData<MakerMonitorRunQueuedResponse>('/api/maker-tools/monitor/run', payload)
}

// A title on a maker card, as the search answers it. A card built here has no auto_matched (true for the
// title a carried id named, pinned to the top) and may add thumb_url, the media server's own thumb, shown
// only when there is no public poster.
export type TmdbSearchResult = Omit<TmdbSearchAnswer, 'auto_matched'> & { auto_matched?: boolean; thumb_url?: string | null }

// A people-collection request on a maker card: the same shape in its own TMDB id namespace. Only
// the community request cards build one; searches, artwork tools and reminders never see it.
export type PersonCardItem = Omit<TmdbSearchResult, 'media_type'> & { media_type: 'person' }
export type MakerCardItem = TmdbSearchResult | PersonCardItem

export type TmdbSearchFilter = 'all' | TmdbType

export interface TmdbSearchIds {
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

// Map a asset-manager item's media type onto a TMDB search filter, so opening
// Maker Tools can pre-filter to the known type instead of "all". Returns null for
// types with no matching filter (e.g. person), leaving it on "all".
export function mediaTypeToTmdbFilter(t: string | null | undefined): TmdbSearchFilter | null {
  switch ((t || '').toLowerCase()) {
    case 'movie': return 'movie'
    case 'show':
    case 'tv':
    case 'season': return 'tv'
    case 'collection': return 'collection'
    default: return null
  }
}

export const searchTmdb = async (q: string, type: TmdbSearchFilter = 'all', ids?: TmdbSearchIds): Promise<TmdbSearchResult[]> => {
  // An id that is empty or 0 is left out
  const query = { q, type, tmdb_id: ids?.tmdb_id || undefined, tvdb_id: ids?.tvdb_id || undefined, imdb_id: ids?.imdb_id || undefined }
  return api('GET /api/maker-tools/tmdb/search', { query })
}

// Movies in a TMDB collection, oldest first — the request card's "Movies in this collection" fold.
export const getCollectionMovies = async (tmdb_id: number): Promise<TmdbSearchResult[]> =>
  api('GET /api/maker-tools/tmdb/collection-movies', { query: { tmdb_id } })

export interface TmdbImage {
  file_path: string
  width: number
  height: number
  language: string | null
  vote_average: number
  url_thumb: string
  url_full: string
  origin?: string | null   // collection logos: the member movie this came from
  gemini?: boolean         // a kept Gemini result: gets a remove button, downloads by its canonical name
  download_name?: string
}

export interface TmdbImagesResponse {
  posters: TmdbImage[]
  backdrops: TmdbImage[]
  logos: TmdbImage[]
  season_posters?: number[] | null   // shows: seasons this source has a poster for; null/absent = it couldn't say
}

export const getTmdbImages = async (tmdb_id: number, media_type: string, language: string = 'en'): Promise<TmdbImagesResponse> => {
  return getData<TmdbImagesResponse>(`/api/maker-tools/tmdb/images?tmdb_id=${tmdb_id}&media_type=${media_type}&language=${encodeURIComponent(language)}`)
}

export const getTmdbImageProxyUrl = (file_path: string): string => {
  return `/api/maker-tools/tmdb/image-proxy?path=${encodeURIComponent(file_path)}`
}
export interface TmdbSeasonInfo {
  season_number: number
  name: string
  episode_count: number
  air_date: string | null
  poster_url: string | null
  // true = dated episodes exist; false = listed but fully undated (TBA); null = undetermined
  has_air_date: boolean | null
}

export interface TmdbTvDetails {
  season_count: number             // preferred source, excluding specials — drives the card badge
  seasons: TmdbSeasonInfo[]        // preferred source (TheTVDB when available)
  series_type: string | null       // TMDB "type": Scripted, Miniseries, Documentary, Reality, etc.
  season_source: 'tmdb' | 'tvdb'   // which provider the preferred season list came from
  // False when TMDB has no TV entry for the item's tmdb_id (served from TheTVDB alone); absent on
  // older servers.
  tmdb_found?: boolean
  // Both providers' lists, so the gallery's season picker can follow the source being browsed.
  tmdb_seasons: TmdbSeasonInfo[]
  tvdb_seasons: TmdbSeasonInfo[]
}

/** A title's description on its own — for cards built from data that carries ids but no text. */
export interface TmdbCardMeta {
  overview: string
  poster_url: string | null
  original_language: string | null   // ISO 639-1; null for collections
  anime: boolean                      // TMDB anime keyword, or Japanese animation
}

export const getTmdbOverview = async (tmdb_id: number, media_type: string): Promise<TmdbCardMeta> => {
  const data = await getData<{ overview: string; poster_url?: string | null; original_language?: string | null; anime?: boolean }>(
    `/api/maker-tools/tmdb/overview?tmdb_id=${tmdb_id}&media_type=${encodeURIComponent(media_type)}`,
  )
  return { overview: data.overview ?? '', poster_url: data.poster_url ?? null, original_language: data.original_language ?? null, anime: data.anime === true }
}

/**
 * Season list + count for a TV maker card. Passing the item's tvdb_id lets the server prefer
 * TheTVDB's seasons — the same source Sonarr uses, so the count matches the user's library.
 * Falls back to TMDB when TheTVDB isn't configured or the item has no tvdb_id.
 */
export const getTvDetails = async (tmdb_id: number, tvdb_id?: number | null): Promise<TmdbTvDetails> => {
  const params = new URLSearchParams({ tmdb_id: String(tmdb_id) })
  if (tvdb_id) params.set('tvdb_id', String(tvdb_id))
  return getData<TmdbTvDetails>(`/api/maker-tools/tv-details?${params.toString()}`)
}

export const getSeasonImages = async (tmdb_id: number, season_number: number, language: string = 'en+textless'): Promise<TmdbImagesResponse> => {
  return getData<TmdbImagesResponse>(`/api/maker-tools/tmdb/season-images?tmdb_id=${tmdb_id}&season_number=${season_number}&language=${encodeURIComponent(language)}`)
}

/** The image sources the gallery can browse. TMDB is always present; TVDB and fanart.tv each need a configured key;
 *  Apple TV needs none but can be switched off in Settings. */
export type ImageSource = 'tmdb' | 'tvdb' | 'fanart' | 'apple'

/**
 * Same response shape as the TMDB gallery, so both sources render through one code path.
 * TV items carry a tvdb_id from TMDB's external_ids; movies never do, so the server resolves
 * those from the imdb_id instead. Returns empty lists when the title has no TVDB entry.
 */
export const getTvdbImages = async (
  item: { media_type: string; tvdb_id?: number | null; imdb_id?: string | null },
  language: string = 'en+textless',
): Promise<TmdbImagesResponse> => {
  const params = new URLSearchParams({ media_type: item.media_type, language })
  if (item.tvdb_id) params.set('tvdb_id', String(item.tvdb_id))
  if (item.imdb_id) params.set('imdb_id', item.imdb_id)
  return getData<TmdbImagesResponse>(`/api/maker-tools/tvdb/images?${params.toString()}`)
}

export const getTvdbSeasonImages = async (tvdb_id: number, season_number: number, language: string = 'en+textless'): Promise<TmdbImagesResponse> => {
  return getData<TmdbImagesResponse>(`/api/maker-tools/tvdb/season-images?tvdb_id=${tvdb_id}&season_number=${season_number}&language=${encodeURIComponent(language)}`)
}

/**
 * fanart.tv images in the gallery's shape. Movies resolve by TMDB (else IMDb) id, series by
 * TheTVDB id — the item already carries both. Returns empty lists when fanart.tv has nothing.
 */
export const getFanartImages = async (
  item: { media_type: string; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null },
  language: string = 'en+textless',
): Promise<TmdbImagesResponse> => {
  const params = new URLSearchParams({ media_type: item.media_type, language })
  if (item.tmdb_id) params.set('tmdb_id', String(item.tmdb_id))
  if (item.tvdb_id) params.set('tvdb_id', String(item.tvdb_id))
  if (item.imdb_id) params.set('imdb_id', item.imdb_id)
  return getData<TmdbImagesResponse>(`/api/maker-tools/fanart/images?${params.toString()}`)
}

export const getFanartSeasonImages = async (tvdb_id: number, season_number: number, language: string = 'en+textless'): Promise<TmdbImagesResponse> => {
  return getData<TmdbImagesResponse>(`/api/maker-tools/fanart/season-images?tvdb_id=${tvdb_id}&season_number=${season_number}&language=${encodeURIComponent(language)}`)
}

export const getTvdbImageProxyUrl = (url: string): string => {
  return `/api/maker-tools/tvdb/image-proxy?url=${encodeURIComponent(url)}`
}

export type AppleImageItem = { media_type: string; title: string; year?: string | number | null; tmdb_id?: number | null }

const appleParams = (item: AppleImageItem, language: string): URLSearchParams => {
  const params = new URLSearchParams({ media_type: item.media_type, title: item.title, language })
  if (item.year) params.set('year', String(item.year))
  if (item.tmdb_id) params.set('tmdb_id', String(item.tmdb_id))   // sharpens which storefronts are searched
  return params
}

/** Apple TV images in the gallery's shape, found by title in the storefronts that sell it. A show's
 *  cover art is square and arrives with the posters. Returns empty lists when no store lists it. */
export const getAppleImages = async (item: AppleImageItem, language: string = 'en+textless'): Promise<TmdbImagesResponse> => {
  return getData<TmdbImagesResponse>(`/api/maker-tools/apple/images?${appleParams(item, language).toString()}`)
}

export const getAppleSeasonImages = async (item: AppleImageItem, season_number: number, language: string = 'en+textless'): Promise<TmdbImagesResponse> => {
  const params = appleParams(item, language)
  params.set('season_number', String(season_number))
  return getData<TmdbImagesResponse>(`/api/maker-tools/apple/season-images?${params.toString()}`)
}

/** The Apple TV storefront to open for a title, chosen server-side from where it is sold. */
export type TmdbAppleStorefront = {
  storefront: string   // Apple storefront id
  iso: string          // its country
  sold_in: string[]    // countries whose Apple TV Store lists the title, preference-ordered
}

export const getTmdbAppleStorefront = (tmdb_id: number, media_type: string): Promise<TmdbAppleStorefront> =>
  getData<TmdbAppleStorefront>(
    `/api/maker-tools/tmdb/apple-storefront?tmdb_id=${tmdb_id}&media_type=${encodeURIComponent(media_type)}`,
  )

export type ArtworkSubtype = 'logo' | 'background' | 'squareart'
// 'poster' is a listable/crop source, not a savable subtype.
export type ArtworkListType = ArtworkSubtype | 'poster'

/** Where a candidate image comes from — a browsable source, or Plex's Gracenote square art. */
export type ArtworkCandidateSource = 'tmdb' | 'gracenote' | 'tvdb' | 'fanart' | 'apple'

export interface ArtworkCandidate {
  source: ArtworkCandidateSource
  ref: string
  width: number | null
  height: number | null
  language?: string | null        // ISO 639-1, or null when the image is textless
  off_white_pct?: number | null   // logos only, when evaluated
  is_white?: boolean | null
  origin?: string | null          // collection logos: the member movie this came from
}

export interface ArtworkCandidatesResponse {
  logos: ArtworkCandidate[]
  backgrounds: ArtworkCandidate[]
  squareart: ArtworkCandidate[]
  posters: ArtworkCandidate[]
  plex_available: boolean          // false = no Plex token → no square art from Plex
}

export interface ArtworkItemRef {
  tmdb_id: number
  media_type: TmdbType
  title: string
  year?: string | number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export const getArtworkCandidates = async (
  item: ArtworkItemRef,
  types: ArtworkListType[] = ['logo', 'background', 'squareart', 'poster'],
  evaluateWhite = true,
  source: ImageSource = 'tmdb',
  language = 'en+textless',   // TMDB / fanart.tv image language: all | en+textless | an ISO code
): Promise<ArtworkCandidatesResponse> => {
  const params = new URLSearchParams({
    tmdb_id: String(item.tmdb_id),
    media_type: item.media_type,
    title: item.title,
    types: types.join(','),
    evaluate_white: String(evaluateWhite),
    source,
    language,
  })
  if (item.year) params.set('year', String(item.year))
  if (item.tvdb_id) params.set('tvdb_id', String(item.tvdb_id))
  if (item.imdb_id) params.set('imdb_id', item.imdb_id)
  return getData<ArtworkCandidatesResponse>(`/api/artwork-finder/candidates?${params.toString()}`)
}

export interface AddArtworkRequest extends ArtworkItemRef {
  sync_target_index: number
  subtype: ArtworkSubtype
  source: ArtworkCandidateSource
  ref: string
  make_white?: boolean
  confirm_overwrite?: boolean   // set true after the user confirms overwriting an existing file
}

export interface AddArtworkResponse {
  success: boolean
  status: 'added' | 'exists'    // 'exists' = a same-named file is already there, needs confirm
  written: string
  subfolder: string
  archived: boolean
  source_dir: string
}

export const addArtwork = async (req: AddArtworkRequest): Promise<AddArtworkResponse> => {
  return postData<AddArtworkResponse>('/api/artwork-finder/add', req)
}

// One episode of a season with the still its source has: the Artwork Finder's episode cards.
/** The sources that carry a still per episode. */
export type EpisodeStillSource = 'tmdb' | 'tvdb'

export interface EpisodeStill {
  season: number
  episode: number
  name: string
  air_date: string | null
  source: EpisodeStillSource
  ref: string        // a TMDB file path or a TheTVDB image address; '' when the source has no still
  filename: string   // the name its card gets in the scope's cards folder
  have: boolean      // that file is already in the scope
}

export const getEpisodeStills = async (
  item: Pick<ArtworkItemRef, 'tmdb_id' | 'title' | 'year' | 'tvdb_id' | 'imdb_id'>,
  season: number,
  syncTargetIndex: number | null,
  source: EpisodeStillSource = 'tmdb',
): Promise<{ season: number; episodes: EpisodeStill[] }> => {
  return getData('/api/artwork-finder/episodes', {
    params: {
      ...(item.tmdb_id ? { tmdb_id: item.tmdb_id } : {}),
      season,
      source,
      title: item.title,
      ...(item.year ? { year: item.year } : {}),
      ...(item.tvdb_id ? { tvdb_id: item.tvdb_id } : {}),
      ...(item.imdb_id ? { imdb_id: item.imdb_id } : {}),
      ...(syncTargetIndex != null ? { sync_target_index: syncTargetIndex } : {}),
    },
  })
}

export interface AddEpisodeCardRequest extends Pick<ArtworkItemRef, 'tmdb_id' | 'title' | 'year' | 'tvdb_id' | 'imdb_id'> {
  sync_target_index: number
  season: number
  episode: number
  ref: string
  source?: EpisodeStillSource
  confirm_overwrite?: boolean
}

export const addEpisodeCard = async (req: AddEpisodeCardRequest): Promise<AddArtworkResponse> => {
  return postData<AddArtworkResponse>('/api/artwork-finder/add-card', req)
}

export interface CropArtworkRequest extends ArtworkItemRef {
  sync_target_index: number
  source: ArtworkCandidateSource
  ref: string
  x: number       // crop rect in the SOURCE image's own pixels
  y: number
  size: number    // square side
  confirm_overwrite?: boolean
}

/** Crop a chosen image (poster/background) to a square and save it as the item's square art. */
export const cropArtworkSquare = async (req: CropArtworkRequest): Promise<AddArtworkResponse> => {
  return postData<AddArtworkResponse>('/api/artwork-finder/crop-square', req)
}

export type ArtworkPullSource = 'poster_drives' | 'libraries' | 'scope' | 'list'

export interface ArtworkPullRequest {
  sync_target_index: number
  source: ArtworkPullSource
  drive_ids?: number[]
  paste?: string
  types: ArtworkSubtype[]
  min_backdrop_width?: number
  make_white_logos?: boolean
  skip_unreleased?: boolean
  force_refetch?: boolean
  sync_after_run?: boolean
  dry_run?: boolean
}

/** Queue a background job that pulls missing artwork for a set of items into the scope. */
export const startArtworkPull = async (req: ArtworkPullRequest): Promise<{ job_id: number; message: string }> => {
  return postData<{ job_id: number; message: string }>('/api/artwork-finder/batch-pull', req)
}

export interface ArtworkScopeItem {
  title: string
  year: number | null
  media_type: TmdbType
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  missing: ArtworkSubtype[]
}

/** Where the browsable gap list draws its items from. 'scope' walks the artwork drive's own files,
 * so it can only report gaps for items that already have some artwork; the others enumerate your
 * poster scopes / drives, which is the only way an item with no artwork yet appears at all.
 * 'poster_scope' needs itemScopeIndex — the sync target whose posters to list. */
export type ArtworkItemSource = 'scope' | 'poster_scope' | 'poster_drives'

/** Enumerate items from `source` with what artwork each is missing from the scope. */
export const getArtworkScopeItems = async (
  syncTargetIndex: number,
  source: ArtworkItemSource = 'scope',
  itemScopeIndex?: number | null,
): Promise<{ items: ArtworkScopeItem[]; total: number; scope_label: string; source: ArtworkItemSource }> => {
  const scoped = source === 'poster_scope' && itemScopeIndex != null ? `&item_scope_index=${itemScopeIndex}` : ''
  return getData(`/api/artwork-finder/scope-items?sync_target_index=${syncTargetIndex}&source=${source}${scoped}`)
}

/** Same-origin download of a fanart.tv asset (proper filename, no CORS). */
export const getFanartImageProxyUrl = (url: string): string => {
  return `/api/artwork-finder/fanart-image-proxy?url=${encodeURIComponent(url)}`
}

/** fanart.tv serves a small preview of every asset at the same path under /preview/. */
export const fanartPreviewUrl = (url: string): string => url.replace('/fanart/', '/preview/')

export const getAppleImageProxyUrl = (url: string): string => {
  return `/api/artwork-finder/apple-image-proxy?url=${encodeURIComponent(url)}`
}

/** Apple's CDN sizes on request: swap the full size at the end of the URL for a 400px-wide one. */
export const applePreviewUrl = (url: string): string =>
  url.replace(/\/(\d+)x(\d+)([a-z]*)\.(\w+)$/, (_m, w, h, crop, fmt) => `/400x${Math.round(400 * Number(h) / Number(w))}${crop}.${fmt}`)

/** Proxy URL for previewing a Gracenote (*.plex.tv) image (square art / clear logo). */
export const getGracenoteImageProxyUrl = (url: string): string => {
  return `/api/artwork-finder/gracenote-image-proxy?url=${encodeURIComponent(url)}`
}

/** Which root a picked file lives under: artwork shipped with the app, the user's reusable
 * config/artwork/art stash, or the folder they pointed the picker at. */
export type LocalArtworkSource = 'bundled' | 'art' | 'folder'

export interface LocalArtworkFile {
  name: string
  path: string     // relative to its own root
  source: LocalArtworkSource
  width: number | null
  height: number | null
}

export interface LocalArtworkFolderResponse {
  folder: string
  art_dir: string          // config/artwork/art — where reusable artwork can be dropped
  backgrounds: LocalArtworkFile[]
  squareart: LocalArtworkFile[]
  truncated: boolean
  error?: string | null   // folder configured but currently unusable
}

/** The configured local artwork folder and its images, grouped background / square art. */
export const getLocalArtworkFolder = async (): Promise<LocalArtworkFolderResponse> => {
  return getData<LocalArtworkFolderResponse>('/api/artwork-finder/local-folder')
}

/** Save the local artwork folder path (absolute, server-side) and list it. */
export const setLocalArtworkFolder = async (folder: string): Promise<LocalArtworkFolderResponse> => {
  return putData<LocalArtworkFolderResponse>('/api/artwork-finder/local-folder', { folder })
}

/** Preview URL for an image inside one of the picker roots. API_URL-prefixed (like the IDarr
 * source-image previews): <img> tags resolve bare paths against the PAGE origin, which is the
 * wrong host whenever the frontend isn't served by the backend itself. */
export const getLocalArtworkImageUrl = (path: string, source: LocalArtworkSource = 'folder'): string => {
  return `${API_URL}/api/artwork-finder/local-image?path=${encodeURIComponent(path)}&source=${source}`
}

export interface AddLocalArtworkRequest extends Omit<ArtworkItemRef, 'tmdb_id'> {
  tmdb_id?: number | null   // custom collections have none
  sync_target_index: number
  subtype: Exclude<ArtworkSubtype, 'logo'>
  path: string     // relative to the root named by `source`
  source: LocalArtworkSource
  confirm_overwrite?: boolean
}

/** Copy a picked local file into the scope under the canonical IDarr name. */
export const addLocalArtwork = async (req: AddLocalArtworkRequest): Promise<AddArtworkResponse> => {
  return postData<AddArtworkResponse>('/api/artwork-finder/add-local', req)
}

export interface TextLogoFields {
  top: string      // small condensed line above the title
  main: string     // the big Bebas line
  suffix: string   // the spread-out "COLLECTION" line
}

/** Prefill for the text-logo dialog: the whole title (minus any trailing "Collection") uppercased
 * on the main line — the dialog still renders whatever case the user types afterwards. The top
 * line starts empty, and the suffix is the dialog's fixed COLLECTION checkbox (off). */
export const defaultTextLogoFields = (item: { title: string }): TextLogoFields => {
  const stripped = item.title.replace(/\s+collection\s*$/i, '').trim()
  return { top: '', main: (stripped || item.title.trim()).toUpperCase(), suffix: '' }
}

/** Styling overrides for the title lines (the suffix line stays fixed). Tracking is Photoshop
 * 1/1000-em units; scale is a horizontal-width percent for squeezing long titles; fonts are
 * ids from listTextLogoFonts. */
export interface TextLogoRenderOptions {
  top_tracking?: number
  top_scale?: number
  main_tracking?: number
  main_scale?: number
  top_font?: string
  main_font?: string
}

export interface TextLogoFont {
  id: string       // what the render endpoints take as top_font / main_font
  label: string    // the font's own family/style name
  source: 'config' | 'bundled'
}

/** Fonts available to the text-logo dialog's pickers (config/fonts + bundled). */
export const listTextLogoFonts = async (): Promise<{ fonts: TextLogoFont[] }> => {
  return getData('/api/artwork-finder/text-logo/fonts')
}

export interface TextLogoRenderRequest extends TextLogoFields, TextLogoRenderOptions {}

/** Server-render the PSD-style text logo for the dialog preview (inline base64 PNG). */
export const previewTextLogo = async (fields: TextLogoRenderRequest): Promise<{ png_base64: string; width: number; height: number }> => {
  return postData('/api/artwork-finder/text-logo/preview', fields)
}

export interface AddTextLogoRequest extends TextLogoRenderRequest, Omit<ArtworkItemRef, 'tmdb_id'> {
  tmdb_id?: number | null   // custom collections have none
  sync_target_index: number
  confirm_overwrite?: boolean
}

/** Render the text logo and save it into the scope as the item's logo. */
export const addTextLogo = async (req: AddTextLogoRequest): Promise<AddArtworkResponse> => {
  return postData<AddArtworkResponse>('/api/artwork-finder/text-logo', req)
}

/** Download a TMDB gallery image with a canonical `Title (Year) {ids}[ - Season N][ - tag].ext`
 * filename (built server-side by IDarr's writer). role: poster | backdrop | logo. */
export const getArtworkTaggedDownloadUrl = (
  filePath: string,
  role: 'poster' | 'backdrop' | 'logo',
  item: { tmdb_id: number; media_type: string; title: string; year?: string | number | null; tvdb_id?: number | null; imdb_id?: string | null },
  season?: number | null,
): string => {
  const params = new URLSearchParams({
    path: filePath,
    role: role === 'backdrop' ? 'background' : role,
    title: item.title,
    media_type: item.media_type,
    tmdb_id: String(item.tmdb_id),
  })
  if (item.year) params.set('year', String(item.year))
  if (item.tvdb_id) params.set('tvdb_id', String(item.tvdb_id))
  if (item.imdb_id) params.set('imdb_id', item.imdb_id)
  if (season != null) params.set('season', String(season))
  return `/api/artwork-finder/tmdb-download?${params.toString()}`
}

export interface SaveGalleryArtworkResponse {
  status: 'added' | 'exists'
  written: string
}

/** Fetch a gallery image server-side and save it into the subtype's configured export folder
 * under the canonical artwork-drive name (`Title (Year) {ids} - <subtype>.<ext>`). Square art
 * takes a crop rect (source-image pixels) to cut a square out of a poster. */
export const saveGalleryArtworkToFolder = async (
  item: { title: string; media_type: string; year?: string | number | null; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null },
  filePath: string,
  subtype: ArtworkSubtype,
  opts?: { confirmOverwrite?: boolean; crop?: { x: number; y: number; size: number } },
): Promise<SaveGalleryArtworkResponse> => {
  return postData<SaveGalleryArtworkResponse>('/api/maker-tools/artwork-exports', {
    path: filePath,
    subtype,
    title: item.title,
    media_type: item.media_type,
    year: item.year ? Number(item.year) : undefined,
    tmdb_id: item.tmdb_id ?? undefined,
    tvdb_id: item.tvdb_id ?? undefined,
    imdb_id: item.imdb_id ?? undefined,
    confirm_overwrite: opts?.confirmOverwrite ?? false,
    crop_x: opts?.crop?.x,
    crop_y: opts?.crop?.y,
    crop_size: opts?.crop?.size,
  })
}

// ── Gemini image edits (experimental) ───────────────────────────────────────

export type GeminiImageSize = '1K' | '2K' | '4K'
export type GeminiOperation = 'remove_text' | 'extract_logo'

/** Gemini's image models as offered in the Gemini modal (first = default). */
export const GEMINI_IMAGE_MODELS: { id: string; label: string }[] = [
  { id: 'gemini-nano-banana-2.1', label: 'Nano Banana 2.1' },
  { id: 'gemini-nano-banana-3', label: 'Nano Banana 3' },
  { id: 'gemini-3.1-flash-image', label: 'Nano Banana 2' },
  { id: 'gemini-3-pro-image', label: 'Nano Banana Pro' },
]

export interface GeminiImageResponse {
  operation: GeminiOperation
  ref: string              // the parked server copy ('gemini:<item>/<file>'); Keep turns it into a gallery tile
  file_url: string
  image_base64: string
  mime_type: string        // image/jpeg for a textless redraw, image/png for a logo
  width: number            // the result's size: the source's for a redraw, the trimmed mark for a logo
  height: number
  output_width: number     // what Gemini actually rendered
  output_height: number
  model: string
  image_size: GeminiImageSize
  elapsed_seconds: number
  filename: string         // the gallery download name (+ " - textless" for a redraw)
}

/** The built-in prompts per operation: `detailed` is the server default, `simple` the plain
 *  alternative for when the detailed one makes Gemini balk. */
export interface GeminiPromptSet { detailed: string; simple: string }

export const getGeminiPrompts = (): Promise<Record<GeminiOperation, GeminiPromptSet>> =>
  getData<Record<GeminiOperation, GeminiPromptSet>>('/api/maker-tools/gemini-image/prompts')

/** Ask Gemini to redraw a gallery image without its text, or to lift its title logo out.
 *  Slow (10 to 60 s) and billed to the user's key. */
export const runGeminiImageEdit = async (
  item: { title: string; media_type: string; year?: string | number | null; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null },
  filePath: string,
  role: 'poster' | 'background',
  opts: { operation: GeminiOperation; imageSize: GeminiImageSize; model: string; prompt?: string; season?: number | null; source: ImageSource },
): Promise<GeminiImageResponse> => {
  return postData<GeminiImageResponse>('/api/maker-tools/gemini-image', {
    path: filePath,
    operation: opts.operation,
    role,
    source: opts.source,
    image_size: opts.imageSize,
    model: opts.model,
    prompt: opts.prompt || undefined,
    title: item.title,
    media_type: item.media_type,
    year: item.year ? Number(item.year) : undefined,
    tmdb_id: item.tmdb_id ?? undefined,
    tvdb_id: item.tvdb_id ?? undefined,
    imdb_id: item.imdb_id ?? undefined,
    season: opts.season ?? undefined,
  }, { timeout: 300_000 })
}

/** A Gemini result the user kept. It lives in the server's gemini folder until a PSD export uses it. */
export interface KeptGeminiImage {
  ref: string
  role: 'poster' | 'background' | 'logo'
  source: ImageSource
  season: number | null
  operation: GeminiOperation
  width: number
  height: number
  download_name: string
  url_full: string
  url_thumb: string
}

export const keepGeminiImage = (ref: string): Promise<KeptGeminiImage> =>
  postData<KeptGeminiImage>('/api/maker-tools/gemini-image/keep', { ref })

export const getKeptGeminiImages = (item: { title: string; tmdb_id?: number | null; tvdb_id?: number | null }): Promise<KeptGeminiImage[]> => {
  const params = new URLSearchParams({ title: item.title })
  if (item.tmdb_id) params.set('tmdb_id', String(item.tmdb_id))
  if (item.tvdb_id) params.set('tvdb_id', String(item.tvdb_id))
  return getData<KeptGeminiImage[]>(`/api/maker-tools/gemini-image/kept?${params.toString()}`)
}

export const deleteKeptGeminiImage = (ref: string): Promise<{ deleted: boolean }> =>
  deleteData<{ deleted: boolean }>(`/api/maker-tools/gemini-image/kept?ref=${encodeURIComponent(ref)}`)

export const isGeminiRef = (path: string): boolean => path.startsWith('gemini:')

export const geminiFileUrl = (ref: string, download = false): string =>
  `/api/maker-tools/gemini-image/file?ref=${encodeURIComponent(ref)}${download ? '&download=1' : ''}`

/** A kept result as a gallery image. A null language reads as TL (textless) in the grid. */
export const keptToTmdbImage = (k: KeptGeminiImage): TmdbImage => ({
  file_path: k.ref, width: k.width, height: k.height, language: null, vote_average: 0,
  url_thumb: k.url_thumb, url_full: k.url_full, gemini: true, download_name: k.download_name,
})

/** Pin the kept results that belong on this source tab (and season) to the front of their lists. */
export function withKeptImages(data: TmdbImagesResponse, kept: KeptGeminiImage[], source: ImageSource, season: number | null): TmdbImagesResponse {
  const mine = kept.filter((k) => k.source === source && (k.season ?? null) === season)
  if (mine.length === 0) return data
  const pin = (list: TmdbImage[], role: KeptGeminiImage['role']) => {
    const extra = mine.filter((k) => k.role === role && !list.some((img) => img.file_path === k.ref)).map(keptToTmdbImage)
    return extra.length ? [...extra, ...list] : list
  }
  return { ...data, posters: pin(data.posters, 'poster'), backdrops: pin(data.backdrops, 'background'), logos: pin(data.logos, 'logo') }
}

export interface PsdExportRequest {
  title: string
  year: string
  tmdb_id?: string
  tvdb_id?: string
  imdb_id?: string
  media_type?: string
  style?: string   // "CL2K" | "MM2K" — picks the template + export/image folder; blank → CL2K
  poster_paths: string[]
  backdrop_paths: string[]
  logo_paths: string[]
  use_existing?: boolean
  confirm_overwrite?: boolean
  poster_layer_names?: string[]   // per-poster convention names aligned to poster_paths (s1/s0/main/show/c; '' = untagged)
  backdrop_layer_names?: string[]  // same, aligned to backdrop_paths — a tagged backdrop keeps backdrop fit but gets a variant name
}

/** Returned when the server saved the PSD to an export folder — open in Photopea. */
export interface PsdExportSaved {
  mode: 'photopea'
  filename: string
  psdUrl: string   // absolute HTTPS URL, ready to pass to Photopea (carries ?style=)
  openPhotopea: boolean
  style: string    // resolved "CL2K" | "MM2K" — used to build the save / JPG-export URLs
  clearedRefs: string[]   // kept Gemini results this export used; the server deleted them
}

/** Returned when no export folder is configured — trigger a browser download. */
export interface PsdExportDownload {
  mode: 'download'
  blob: Blob
  filename: string
  clearedRefs: string[]
}

/** Returned when use_existing=true but no PSD with the expected name exists in the export folder. */
export interface PsdExportNotFound {
  mode: 'not-found'
  expectedFilename: string
}

/** Returned for a New Export when a PSD for this title already exists and overwrite isn't confirmed. */
export interface PsdExportExists {
  mode: 'exists'
  existingFilename: string
}

export type PsdExportResult = PsdExportSaved | PsdExportDownload | PsdExportNotFound | PsdExportExists

/**
 * Build the `poster_layer_names` list for an export, aligned 1:1 with `posterPaths`.
 * A tagged poster contributes its convention name (s1/s0/main/show/c); an untagged one contributes
 * '' so the backend keeps the default title-based layer name. Alignment is what lets the backend
 * name each injected poster layer correctly.
 */
export function posterLayerNames(posterPaths: string[], tags: Record<string, string>): string[] {
  return posterPaths.map((p) => tags[p] ?? '')
}

/**
 * Export selected TMDB images as a layered PSD. The server owns conflict detection,
 * so a single call returns one of:
 *
 * - mode='photopea'  — saved to the export folder (JSON {filename, psd_url}).
 * - mode='download'  — no export folder configured; raw PSD bytes streamed back.
 * - mode='not-found' — use_existing=true but no matching PSD exists (409→404 here).
 * - mode='exists'    — New Export would overwrite an existing title and confirm_overwrite
 *                      is not set; caller should confirm then retry with confirm_overwrite.
 *
 * Error bodies from non-2xx responses arrive as Blobs (responseType:'blob') and
 * are decoded here so the caller always gets a readable Error message.
 */
export const exportToPsd = async (
  payload: PsdExportRequest,
  titleForFilename: string,
  yearForFilename: string,
): Promise<PsdExportResult> => {
  try {
    const resp = await client.post('/api/maker-tools/tmdb/psd-export', payload, {
      responseType: 'blob',
    })

    const contentType: string = (resp.headers['content-type'] as string | undefined) ?? ''

    if (contentType.includes('application/json')) {
      // Server saved to export folder — parse the JSON blob
      const text = await (resp.data as Blob).text()
      const json = JSON.parse(text) as { filename: string; psd_url: string; open_photopea: boolean; style?: string; cleared_refs?: string[] }
      const absoluteUrl = `${window.location.origin}${json.psd_url}`
      return { mode: 'photopea', filename: json.filename, psdUrl: absoluteUrl, openPhotopea: json.open_photopea ?? false, style: json.style || 'CL2K', clearedRefs: json.cleared_refs ?? [] }
    }

    // Blob download path. Prefer the server's Content-Disposition filename so the download is
    // named identically to a saved export (ID-tagged the way IDarr would name it); fall back to
    // the tagless title/year when the header is absent.
    const safeName = titleForFilename.replace(/[<>:"/\\|?*]/g, '').trim()
    let filename = yearForFilename ? `${safeName} (${yearForFilename}).psd` : `${safeName}.psd`
    const disposition = (resp.headers['content-disposition'] as string | undefined) ?? ''
    const dispositionMatch = disposition.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i)
    if (dispositionMatch?.[1]) {
      try {
        filename = decodeURIComponent(dispositionMatch[1].trim())
      } catch {
        filename = dispositionMatch[1].trim()
      }
    }
    // The body is the PSD, so the cleared kept-Gemini refs ride in a header.
    const clearedHeader = (resp.headers['x-gemini-cleared'] as string | undefined) ?? ''
    const clearedRefs = clearedHeader.split(',').filter(Boolean).map((r) => decodeURIComponent(r))
    return { mode: 'download', blob: resp.data as Blob, filename, clearedRefs }
  } catch (err: unknown) {
    const axiosErr = err as { response?: { status?: number; data?: unknown }; message?: string }
    const rawData = axiosErr?.response?.data
    if (rawData instanceof Blob) {
      const text = await rawData.text()
      let parsed: Record<string, unknown> | undefined
      try { parsed = JSON.parse(text) as Record<string, unknown> } catch { /* ignore */ }
      // 404 not-found and 409 exists are structured responses, not real errors
      if (axiosErr?.response?.status === 404 && parsed?.not_found === true) {
        return { mode: 'not-found', expectedFilename: (parsed.expected_filename as string) ?? '' }
      }
      if (axiosErr?.response?.status === 409 && parsed?.exists === true) {
        return { mode: 'exists', existingFilename: (parsed.existing_filename as string) ?? '' }
      }
      const detail = typeof parsed?.detail === 'string' ? parsed.detail
        : text.trim().length > 0 && text.trim().length < 300 ? text.trim()
        : undefined
      throw new Error(detail ?? 'PSD export failed')
    }
    throw err
  }
}

// Same-tab mode retains the launched Photopea window so later exports can add themselves as new
// DOCUMENTS in that one tab instead of spawning a tab each. Lost if the Posterflow page reloads
// (module state resets) — the next export then just launches a fresh tab.
let ppWin: Window | null = null
let ppOnError: ((msg: string) => void) | null = null
let ppListenerAttached = false

// Photopea echoes app.open failures back to us (the opener/OE) as "PFLOPENERR:<e>". Surface the
// latest caller's handler so a blocked LAN fetch / CORS / expired token isn't silent.
const ensurePpListener = (): void => {
  if (ppListenerAttached) return
  ppListenerAttached = true
  window.addEventListener('message', (e) => {
    if (typeof e.data === 'string' && e.data.indexOf('PFLOPENERR:') === 0 && ppOnError) {
      ppOnError(e.data.slice('PFLOPENERR:'.length))
    }
  })
}

/**
 * Open the exported PSD in TOP-LEVEL Photopea with the Posterflow "Seasons" plugin attached.
 *
 * New-tab mode (sameTab=false, default): each export opens its own Photopea tab. Photopea fetches
 * the PSD itself (files:[url]) and opens it on startup; a launch `script` renames the doc to the
 * full filename; the plugin panel (environment.plugins) provides the season buttons, the PSD save,
 * and the JPG export.
 *
 * Same-tab mode (sameTab=true): the FIRST export launches Photopea exactly as above but the window
 * handle is retained; every later export postMessages a script telling that live Photopea to
 * `app.open(psdUrl)` as a NEW document in the same tab. This reuses the local-network permission
 * granted at first launch — no new tab, no new prompt — so two styles of one title (or a re-exported
 * title with freshly added images) sit side by side as separate docs.
 *
 * Needs the user to allow Photopea's "local network access" prompt (public photopea.com reaching
 * the LAN/localhost server) + CORS on the PSD GET. Photopea API: https://www.photopea.com/api/
 */
/**
 * Download the bundled Photoshop panel as an installable .ccx (authenticated blob fetch,
 * saved via a temporary anchor — a plain link couldn't carry the Bearer header).
 */
export const downloadPhotoshopPlugin = async (): Promise<void> => {
  const resp = await client.get('/api/maker-tools/photoshop-plugin.ccx', { responseType: 'blob' })
  const url = URL.createObjectURL(resp.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = 'posterflow-photoshop.ccx'
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

/**
 * Queue an exported PSD for the native Photoshop panel: the panel polls
 * /photoshop-queue every few seconds and downloads + opens claimed items itself.
 */
export const enqueuePhotoshopOpen = async (filename: string, style: string, name: string): Promise<void> => {
  await client.post('/api/maker-tools/photoshop-queue', { filename, style, name })
}

export const openPhotopeaWithPsd = (
  psdUrl: string,
  filename: string,
  style = 'CL2K',
  sameTab = false,
  onError?: (msg: string) => void,
): void => {
  const docName = filename.replace(/\.psd$/i, '')
  // style rides on the save URL so the 💾 save-back and JPG export land in the SAME style's folder
  // the PSD was exported to.
  const saveUrl = `${window.location.origin}/api/maker-tools/psd-exports/${encodeURIComponent(filename)}?style=${encodeURIComponent(style)}`

  // ── Same-tab reuse: add a document to the already-open Photopea ──
  if (sameTab && ppWin && !ppWin.closed) {
    ppOnError = onError ?? null
    // Reuse the session's granted LNA + CORS: Photopea fetches the URL itself, just like files:[url]
    // did for the first doc. Always open a NEW doc — never re-activate an already-open copy: Use
    // Existing regenerates the file server-side, so a matching open doc is STALE and must reload.
    // Saves route off Photopea's own Document.source (the URL, holding the full filename + style), so
    // we don't set source. The name set here is BEST-EFFORT — app.open fetches async, so the doc often
    // isn't loaded yet, and Photopea re-derives the name from the %-encoded URL basename as it loads.
    // The plugin's watcher re-asserts the real name from Document.source when it hears PFLOPENED; that's the reliable fix.
    const openScript = `try{`
      + `var nm=${JSON.stringify(docName)};`
      + `var d=app.open(${JSON.stringify(psdUrl)},null,false);`
      + `try{if(d&&d.name!==nm)d.name=nm;}catch(_n){}`
      + `app.echoToOE('PFLOPENED:new');`
      + `}catch(e){app.echoToOE('PFLOPENERR:'+e);}`
    ppWin.postMessage(openScript, '*')
    ppWin.focus()
    return
  }

  // ── Fresh launch (new-tab mode, or the first doc of a same-tab session) ──
  const params = new URLSearchParams({ save: saveUrl, name: docName, style })
  const pluginUrl = `${window.location.origin}/photopea-plugin.html?${params.toString()}`
  // icon: Posterflow's gradient logo as an inlined data URI (a colored logo, so no "===" theme-
  // recolor prefix). Inlined rather than a remote URL so it survives mixed-content/CORS/LNA blocking.
  // The published gallery "PosterFlow" uses a SOLID-color version of the same mark, so the two are
  // easy to tell apart (gradient = in-app "PosterFlow (App)"; solid = installed gallery one).
  // w/h: 196px wide — 5 season chips per row (160px) + padding (16) + the ALWAYS-reserved scrollbar
  // gutter (the list uses overflow-y: scroll so chip wrapping never changes when it appears).
  const icon = pluginIcon
  // Photopea fetches the PSD itself (files:[url]) and opens it during startup — it loads as the
  // editor boots. Photopea names the doc from the URL basename (trimmed + now %-encoded since the path
  // is quoted), so the launch `script` renames it to the full filename. That set is BEST-EFFORT
  // (Photopea can re-derive/clobber the name post-load); the plugin's watcher re-asserts the real
  // name from Document.source in a short burst after launch, which is what reliably fixes the tab
  // (Photopea-side timers can't loop a rename past the clobber). Save routing rides on Photopea's
  // own Document.source (the URL), so we don't set source here. Requires the user to ALLOW Photopea's
  // "local network access" prompt + CORS on the PSD GET (we send it). On a password-protected instance
  // psd_url carries a signed, file-scoped ?token= the GET validates, since Photopea can't send the app
  // Bearer header.
  const config = {
    files: [psdUrl],
    script: `try{var d=app.activeDocument;if(d&&d.name!==${JSON.stringify(docName)})d.name=${JSON.stringify(docName)};}catch(e){}`,
    // h: the controls, the Square Art bar with its preset row, the 38px Upload / Complete bar and
    // the fixed 144px message strip. Photopea puts the pane 104px down and does not shrink it, so
    // its window must be at least h + 104 tall or the strip's bottom is cut off.
    environment: { plugins: [{ name: 'PosterFlow (App)', url: pluginUrl, icon, w: 228, h: 686 }] },
  }
  const w = window.open(`https://www.photopea.com#${encodeURIComponent(JSON.stringify(config))}`, '_blank')
  if (sameTab) {
    ppWin = w
    ppOnError = onError ?? null
    ensurePpListener()
  }
}

export interface PosterStyleEntry {
  style: string    // "MM2K" | "CL2K" | "Custom"
  seasons: number[] // sorted season numbers, empty for non-TV
}

/** PosterAvailability is a list of per-style entries for one item. */
export type PosterAvailability = PosterStyleEntry[]

export interface PosterCheckItem {
  tmdb_id?: number | null
  tvdb_id?: number | null   // a show TMDB doesn't carry is checked by this instead
  title: string
  year: string
  media_type: string
}

/** The key an item's availability comes back under: its TMDB id, else its TheTVDB id; null for a
 *  custom item with neither, which can't be checked. Mirrors the server. */
export const posterCheckKey = (item: { tmdb_id?: number | null; tvdb_id?: number | null }): string | null => {
  if (item.tmdb_id && item.tmdb_id > 0) return `tmdb-${item.tmdb_id}`
  if (item.tvdb_id && item.tvdb_id > 0) return `tvdb-${item.tvdb_id}`
  return null
}

/** Returns a map of posterCheckKey -> per-style availability info. Items with no id are skipped. */
export const checkTmdbPosterAvailability = async (
  items: PosterCheckItem[],
): Promise<Record<string, PosterAvailability>> => {
  return postData<Record<string, PosterAvailability>>('/api/maker-tools/tmdb/poster-check', { items })
}

/**
 * Upload a local PSD file to the server's configured export folder.
 * The file is saved under the given `filename` (must match `{title} ({year}).psd`).
 */
export const uploadPsdToExportFolder = async (file: File, filename: string): Promise<void> => {
  await client.put(`/api/maker-tools/psd-exports/${encodeURIComponent(filename)}`, file, {
    headers: { 'Content-Type': 'application/octet-stream' },
  })
}
// ---------------------------------------------------------------------------
// Poster reminders — items flagged on a maker / artwork card to come back to later
// ---------------------------------------------------------------------------

// The reminder types are the backend's own, read from the generated file
export type PosterReminder = ReminderOut
export type ReminderKind = PosterReminder['kind']
export type PosterReminderInput = ReminderInput

/** The slice of a card item a reminder is keyed and displayed by. */
export type ReminderItem = Pick<TmdbSearchResult, 'tmdb_id' | 'media_type' | 'title' | 'year'>
  & Partial<Pick<TmdbSearchResult, 'tvdb_id' | 'imdb_id' | 'poster_url' | 'homepage'>>

export const getPosterReminders = async (): Promise<PosterReminder[]> => {
  return api('GET /api/maker-tools/reminders')
}

export const savePosterReminder = async (input: PosterReminderInput): Promise<PosterReminder> => {
  return api('POST /api/maker-tools/reminders', { body: input })
}

export const updatePosterReminderNote = async (id: number, note: string): Promise<PosterReminder> => {
  return api('PUT /api/maker-tools/reminders/{reminder_id}', { path: { reminder_id: id }, body: { note } })
}

export const deletePosterReminder = async (id: number): Promise<void> => {
  await api('DELETE /api/maker-tools/reminders/{reminder_id}', { path: { reminder_id: id } })
}

/** Same identity rule as the backend upsert: TMDB id when either side has one, else title + year. */
export function reminderMatchesItem(r: PosterReminder, kind: ReminderKind, item: ReminderItem): boolean {
  if (r.kind !== kind || r.media_type !== item.media_type) return false
  const tmdb = (item.tmdb_id ?? 0) > 0 ? item.tmdb_id : null
  if (tmdb || r.tmdb_id) return r.tmdb_id === tmdb
  return r.title.trim().toLowerCase() === item.title.trim().toLowerCase() && (r.year || '') === (item.year || '')
}

export function reminderInput(kind: ReminderKind, item: ReminderItem, note: string): PosterReminderInput {
  return {
    kind,
    media_type: item.media_type,
    tmdb_id: (item.tmdb_id ?? 0) > 0 ? item.tmdb_id : null,
    tvdb_id: item.tvdb_id ?? null,
    imdb_id: item.imdb_id ?? null,
    title: item.title,
    year: item.year || null,
    poster_url: item.poster_url || null,
    homepage: item.homepage || null,
    note,
  }
}

/** Rebuild the card item a reminder was flagged from, so the Reminders tab can render the real card. */
export function reminderToSearchResult(r: PosterReminder): TmdbSearchResult {
  return {
    tmdb_id: r.tmdb_id ?? 0,
    media_type: r.media_type,
    title: r.title,
    year: r.year || '',
    overview: '',
    poster_url: r.poster_url || '',
    homepage: r.homepage || '',
    imdb_id: r.imdb_id,
    tvdb_id: r.tvdb_id,
  }
}

// ---------------------------------------------------------------------------
// Export picker (Community Requests upload): finished exports already on the server
// ---------------------------------------------------------------------------

export type PosterExportSource = 'poster' | PosterStyleKey

export interface PosterExportFile {
  name: string
  source: PosterExportSource
  size: number
  mtime: number                 // unix seconds
  season: number | null         // 0 = Specials, null = plain poster
  collection: boolean           // a " - Collection" poster exported beside this title's own; never the requested one
  match: 'exact' | 'item' | null
  requested: boolean            // a poster the request asks for
  selected: boolean             // the newest export of a requested poster: what an upload sends unless changed
}

export interface PosterExportListResponse {
  folders: { source: PosterExportSource; folder: string; exists: boolean }[]
  files: PosterExportFile[]
  truncated: boolean
  seasons: number[]             // the season numbers the request asks for (0 = Specials)
}

export interface PosterExportQuery {
  tmdb_id?: number | null
  tvdb_id?: number | null
  title?: string
  year?: number | null
  media_type?: string           // the request's type; keeps an id match inside its TMDB namespace
  season_number?: number | null
  notes?: string | null         // a multi-season request names its seasons here
}

/** Finished exports on the server, newest first, each tagged with how it relates to the request.
 * The server decides which posters the request asks for and which exports are selected. */
export const listPosterExports = (q: PosterExportQuery): Promise<PosterExportListResponse> => {
  const params: Record<string, string | number> = {}
  if (q.tmdb_id) params.tmdb_id = q.tmdb_id
  if (q.tvdb_id) params.tvdb_id = q.tvdb_id
  if (q.title) params.title = q.title
  if (q.year) params.year = q.year
  if (q.media_type) params.media_type = q.media_type
  if (q.season_number != null) params.season_number = q.season_number
  if (q.notes) params.notes = q.notes.split('\n')[0]   // only the first line names seasons; the rest can be long
  return getData('/api/maker-tools/poster-exports', { params })
}

const posterExportPath = (file: Pick<PosterExportFile, 'name'>) =>
  `/api/maker-tools/poster-exports/${encodeURIComponent(file.name)}`

/** URL of one export for <img> tags; `thumb` gets a small JPEG preview. API_URL-prefixed like the
 * other source-image previews. */
export const getPosterExportUrl = (file: Pick<PosterExportFile, 'name' | 'source'>, thumb = false): string =>
  `${API_URL}${posterExportPath(file)}?source=${file.source}${thumb ? '&thumb=1' : ''}`

