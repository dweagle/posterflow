import type { TitleType } from '../utils/mediaTypes'
import type {
  ClaimUploadResult, CommunityCacheCleared, CommunityListOwner, CommunityListOwners, CommunityRequestCount, CommunityRequestSubmitted, DiscordIdentityStored, ExportRef,
  FulfilledRequestStyles, MyCommunityRequestCounts,
} from './generated/apiTypes'
import { getData, postData } from './http'
import { api } from './typedApi'

export interface CommunityRequest {
  id: string
  tmdb_id: number | null
  media_type: 'movie' | 'show' | 'season' | 'collection' | 'person'
  title: string
  year: number | null
  season_number: number | null
  poster_path: string | null
  imdb_id: string | null
  tvdb_id: number | null
  status: 'pending' | 'in_progress' | 'fulfilled' | 'rejected'
  claimed_by: string | null
  claimed_by_discord_id: string | null
  fulfilled_by: string | null
  // Why a maker rejected it. Cleared when it is unrejected.
  reject_reason?: string | null
  requested_by: string | null
  requested_by_discord_id: string | null
  discord_thread_url: string | null
  notes?: string | null
  style_tags?: string[] | null
  // Soft cross-sync marker set when a matching community LIST item is completed.
  // The request stays open; the board shows a "verify & close" callout.
  list_completed_by?: string | null
  list_completed_at?: string | null
  // Set when the requester archives the thread; keeps the "Archived" button state
  // across reloads.
  thread_archived_at?: string | null
  created_at: string
  updated_at: string
}

// What the server owner's "Match" fills into an id-less request: the picked
// TMDB/TVDB entry's identity. media_type is the candidate's own; a season
// request keeps its season type server-side.
export interface RequestMatch {
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  title: string
  year: number | null
  poster_path: string | null
  media_type: TitleType | 'person'
}

export interface SubmitRequestPayload {
  tmdb_id?: number | null
  media_type: string
  title: string
  year?: number | null
  season_number?: number | null
  poster_path?: string | null
  imdb_id?: string | null
  tvdb_id?: number | null
  notes?: string | null
  style_tags?: string[]
  requested_by?: string | null
  ping_discord_id?: string | null  // stores username; resolved to ID by notify-discord
  // Signed Discord token from useDiscordAuth — required; the server derives
  // the requester's Discord identity from it.
  discord_token: string
}

// 'upgraded' = an open season request for this series was upgraded to
// show-level in place (a show request covers its seasons).
export type SubmitRequestResponse = CommunityRequestSubmitted

export const getCommunityRequestCount = (): Promise<CommunityRequestCount> => api('GET /api/community/requests/count')

// The connected user's own active-request counts, for the requester sidebar badges.
export const getMyCommunityRequestCounts = (discordId: string): Promise<MyCommunityRequestCounts> =>
  api('GET /api/community/requests/my-counts', { query: { discord_id: discordId } })

// The rows are the community service's own, passed on as they are
export const getCommunityRequests = (
  params?: Record<string, string | number>,
): Promise<{ requests: CommunityRequest[] }> =>
  getData('/api/community/requests', { params })

export const submitCommunityRequest = (payload: SubmitRequestPayload): Promise<SubmitRequestResponse> =>
  api('POST /api/community/requests', { body: payload })

// Which title to ask about: by its TMDB id (and season), or by its title when it has no id
export type FulfilledStylesQuery = { media_type: string; tmdb_id?: number; season_number?: number; title?: string }

// Styles (CL2K/MM2K) an item has already been fulfilled in — powers the
// "already made" warning in the request modals. "" = fulfilled, style unknown.
export const getFulfilledRequestStyles = (query: FulfilledStylesQuery): Promise<FulfilledRequestStyles> =>
  api('GET /api/community/requests/fulfilled-styles', { query })

// Persist the connected Discord identity + token so headless scan jobs can
// reconcile this user's own published list items (remove ones resolved locally).
// The token authorizes removal via the same edge function a manual remove uses.
export const storeDiscordIdentity = (
  discord_user_id: string,
  discord_username?: string | null,
  discord_token?: string | null,
): Promise<DiscordIdentityStored> =>
  api('POST /api/community/identity', { body: { discord_user_id, discord_username, discord_token } })

// ── Upload and complete, through Posterflow ─────────────────────────────────
// One implementation on the server (backend/api/community_maker.py), shared with the editor
// panels' Upload and Complete. Each call carries this browser's Discord login (`token`), so the
// server acts as the maker who pressed the button.

export type ClaimWhere = 'requests' | 'list-items'
export type ClaimUploadAction = 'discord' | 'discord_idarr' | 'idarr'

/** What Upload is set to on screen, sent along so the upload does exactly that. */
export interface ClaimUploadSettings {
  action: ClaimUploadAction
  drive: string | null          // the IDarr drive picked in the app (its picker value)
}

// What an upload did: posters posted to Discord and added to IDarr, the IDarr run it started, and `did`, all of it in words
export type { ClaimUploadResult }

/** Which Discord message a running upload is on (ten posters a message). */
export interface ClaimUploadProgress {
  message: number
  of: number
}

/** One part of an upload sent ten posters a request: the whole upload's id, and which part this is. */
export interface ClaimUploadPart {
  batch: string
  part: number
  of: number
}

// An export already on the server, as the upload picker lists it
export type { ExportRef }

/** Upload exports the server already has (ticked in the upload picker), by name. `part` says which
 * part of a larger upload these are. */
export const uploadClaimExports = (where: ClaimWhere, id: string, files: ExportRef[], settings: ClaimUploadSettings, token: string | null, part: ClaimUploadPart | null = null): Promise<ClaimUploadResult> =>
  api('POST /api/maker-tools/community/{where}/{row_id}/upload', {
    path: { where, row_id: id },
    body: { files: files.map(({ source, name }) => ({ source, name })), ...settings, token, ...(part ?? {}) },
  })

/** Upload files from this computer (a drop on the card, the file dialog). */
export const uploadClaimFiles = (where: ClaimWhere, id: string, files: File[], settings: ClaimUploadSettings, token: string | null, part: ClaimUploadPart | null = null): Promise<ClaimUploadResult> => {
  const form = new FormData()
  form.append('action', settings.action)
  if (settings.drive) form.append('drive', settings.drive)
  if (token) form.append('token', token)
  if (part) {
    form.append('batch', part.batch)
    form.append('part', String(part.part))
    form.append('of', String(part.of))
  }
  files.forEach((file) => form.append('files', file))
  return postData(`/api/maker-tools/community/${where}/${encodeURIComponent(id)}/upload-files`, form, { headers: { 'Content-Type': 'multipart/form-data' } })
}

/** Mark a claimed request or list item complete. Answers with the row's new status and names. */
export const completeClaim = <T>(where: ClaimWhere, id: string, token: string): Promise<T> => postData(`/api/maker-tools/community/${where}/${encodeURIComponent(id)}/complete`, { token })

// ── Community Lists ──────────────────────────────────────────────────────────

export interface CommunityListItem {
  id: string
  tmdb_id: number | null
  media_type: 'movie' | 'show' | 'season' | 'collection'
  title: string
  year: number | null
  season_number: number | null
  poster_path: string | null
  imdb_id: string | null
  tvdb_id: number | null
  style_tag: string | null
  source: 'unmatched' | 'style_fallback' | null
  notes: string | null
  status: 'open' | 'in_progress' | 'fulfilled' | 'rejected'
  claimed_by: string | null
  claimed_by_discord_id: string | null
  fulfilled_by: string | null
  fulfilled_at: string | null
  // Why a maker rejected it. Cleared when it is unrejected.
  reject_reason?: string | null
  created_at: string
  updated_at: string
  // Embedded by the backend read — who wants this poster ("wanted by N").
  poster_list_wanters?: ListItemWanter[] | null
  // A wanter's workflow found this poster made → it's in a drive; the rest will
  // get it on their next run.
  available_in_drive?: boolean
}

export interface ListItemWanter {
  discord_id: string
  name: string | null
}

// One item to publish to a community list. The publisher is attached as a wanter
// server-side from the verified Discord token, never from client fields.
export interface ListItemInput {
  tmdb_id?: number | null
  media_type: string
  title: string
  year?: number | null
  season_number?: number | null
  poster_path?: string | null
  imdb_id?: string | null
  tvdb_id?: number | null
  style_tag?: string | null
  source?: 'unmatched' | 'style_fallback'
  notes?: string | null
}

export interface SubmitListItemsPayload {
  items: ListItemInput[]
  discord_token: string
}

export interface SubmitListItemsResponse {
  inserted: number
  skipped: number
  message?: string
}

export type { CommunityListOwner }

export const getCommunityListItems = (
  params?: Record<string, string | number>,
): Promise<{ items: CommunityListItem[]; total: number }> =>
  getData('/api/community/lists', { params })

export const getCommunityListOwners = (query?: { status?: string; media_type?: string }): Promise<CommunityListOwners> =>
  api('GET /api/community/lists/owners', { query })

export const submitCommunityListItems = (payload: SubmitListItemsPayload): Promise<SubmitListItemsResponse> =>
  postData('/api/community/lists', payload)

// ── Claim/overlap index ──────────────────────────────────────────────────────

// Slim community-wide scan for the claim/overlap index: just the match keys,
// status, and poster style of every active-or-fulfilled request and list item.
export interface ClaimIndexRow {
  tmdb_id: number | null
  tvdb_id: number | null
  media_type: string | null
  title: string | null
  year: number | null
  status: string
  style_tags?: string[] | null // requests
  style_tag?: string | null // list items
}

export const getClaimIndex = (): Promise<{ requests: ClaimIndexRow[]; list_items: ClaimIndexRow[] }> =>
  getData('/api/community/claim-index')

// Drop the backend's short-lived community read cache. Called after a mutation
// that goes straight to a Supabase edge function (claim/complete/remove), which
// the backend can't see — without this, a reload inside the cache TTL would
// briefly show the pre-mutation state.
export const clearCommunityCache = (): Promise<CommunityCacheCleared> => api('POST /api/community/cache/clear')
