// Generated from the backend's models by backend/util/api_contract.py. Do not edit by hand.
// After changing a typed route, run from backend/:  python -m util.api_contract

export interface AddArtworkRequest {
  sync_target_index: number
  title: string
  media_type: string
  subtype: string
  source: string
  ref: string
  year?: number | string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  make_white?: boolean
  confirm_overwrite?: boolean
}

export interface AddEpisodeCardRequest {
  sync_target_index: number
  title: string
  season: number
  episode: number
  ref: string
  source?: string
  year?: number | string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  confirm_overwrite?: boolean
}

export interface AddLocalArtworkRequest {
  sync_target_index: number
  title: string
  media_type: string
  subtype: string
  path: string
  source?: string
  year?: number | string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  confirm_overwrite?: boolean
}

export interface AddTextLogoRequest {
  top?: string
  main: string
  suffix?: string
  top_tracking?: number | null
  top_scale?: number | null
  main_tracking?: number | null
  main_scale?: number | null
  top_font?: string | null
  main_font?: string | null
  sync_target_index: number
  title: string
  media_type: string
  year?: number | string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  confirm_overwrite?: boolean
}

export interface AppriseNotificationConfigRequest {
  enabled?: boolean
  urls?: string
  features: Record<string, AppriseNotificationFeatureConfigInput>
}

export interface AppriseNotificationFeatureConfigInput {
  enabled?: boolean
  on_success?: boolean
  on_error?: boolean
  include_summary?: boolean
  include_details?: boolean
  urls?: string
  tags?: string
}

export interface AppriseNotificationFeatureConfigOutput {
  enabled: boolean
  on_success: boolean
  on_error: boolean
  include_summary: boolean
  include_details: boolean
  urls: string
  tags: string
}

export interface AppriseNotificationSettings {
  enabled: boolean
  urls: string
  features: Record<string, AppriseNotificationFeatureConfigOutput>
}

export interface ArchiveIdarrSourceFileRequest {
  filename: string
  sync_target_index?: number | null
}

export interface ArrFilterOptions {
  instance: string
  tags: ArrOptionCount[]
  quality_profiles: ArrOptionCount[]
}

export interface ArrOptionCount {
  name: string
  count: number
}

export interface ArrRenameSettings {
  count: number
  batch: boolean
  tag_name: string
  ignore_tag: string
  scope: 'files' | 'folders' | 'both' | 'tba'
  max_renames: number
  scan_to_limit: boolean
  ignore_case: boolean
  ignore_punctuation: boolean
  allow_irregular: boolean
  hold_tba: boolean
  refresh_first: boolean
  title_filter: string
  notify: boolean
  notify_all: boolean
}

export interface ArrTaggedItem {
  id: number
  title: string
  year: number | null
  tagged: boolean
}

export interface ArrTaggedItems {
  instance: string
  tag: string
  items: ArrTaggedItem[]
}

export interface ArrTagsChanged {
  success: boolean
  added: number
  removed: number
}

export interface ArrTestRequest {
  url: string
  api_key: string
}

export interface ArrTitle {
  id: number
  title: string
  year: number | null
}

export interface ArrTitles {
  instance: string
  items: ArrTitle[]
}

export interface ArrUpgradeSettings {
  count: number
  mode: 'all' | 'cutoff' | 'missing'
  search_unit: 'series' | 'seasons'
  season_threshold: number
  tag_name: string
  ignore_tag: string
  monitored: 'yes' | 'any' | 'no'
  only_tags: string
  quality_profiles: string
  min_age_days: number
  max_grabs: number
  skip_queued: boolean
  title_filter: string
  notify: boolean
  notify_grabs_only: boolean
}

export interface ArtworkAdded {
  success: boolean
  status: 'added' | 'exists'
  written: string
  subfolder: string
  archived: boolean
  source_dir: string
}

export interface ArtworkCandidate {
  source: 'tmdb' | 'tvdb' | 'fanart' | 'apple' | 'gracenote'
  ref: string
  width: number | null
  height: number | null
  language: string | null
  off_white_pct: number | null
  is_white: boolean | null
  origin: string | null
}

export interface ArtworkCandidates {
  logos: ArtworkCandidate[]
  backgrounds: ArtworkCandidate[]
  squareart: ArtworkCandidate[]
  posters: ArtworkCandidate[]
  plex_available: boolean
}

export interface ArtworkDriveDeleted {
  message: string
  artwork_records_deleted: number
  files_deleted: boolean
}

export interface ArtworkDrivePriority {
  drive_ids: number[]
}

export interface ArtworkDrivePriorityRequest {
  drive_ids: number[]
}

export interface ArtworkDriveSchema {
  id: number
  name: string
  display_name: string | null
  drive_id: string
  description: string | null
  subscribed: boolean
  sync_enabled: boolean
  priority: number
  synced_types: ('logo' | 'background' | 'squareart' | 'card')[]
  custom_path: string | null
  is_custom: boolean
  is_deprecated: boolean
  last_synced: string | null
  last_rename_processed: string | null
  sync_file_count: number
  last_files_transferred: number
  artwork_count: number
  logo_count: number
  background_count: number
  squareart_count: number
  card_count: number
}

export interface ArtworkDriveSubscribed {
  message: string
  drive: ArtworkDriveSchema
  added_to_priority: boolean
  restored_to_priority: boolean
  scan_job_id: number | null
  removed_types: ('logo' | 'background' | 'squareart' | 'card')[]
  files_deleted: number
  records_deleted: number
}

export interface ArtworkDriveUnsubscribed {
  message: string
  drive: ArtworkDriveSchema
  removed_from_priority: boolean
}

export interface ArtworkDriveUpdateRequest {
  priority?: number | null
  custom_path?: string | null
  subscribed?: boolean | null
  sync_enabled?: boolean | null
  drive_id?: string | null
  synced_types?: string[] | null
}

export interface ArtworkDriveUsage {
  drive_id: string
  name: string
  count: number
  outranked: number
}

export interface ArtworkDrivesReloadFailed {
  success: false
  error: string
}

export interface ArtworkDrivesReloaded {
  success: true
  added: number
  updated: number
  deprecated: number
  reactivated: number
  file_counts_updated: number
}

export interface ArtworkExportExists {
  exists: boolean
}

export interface ArtworkPullQueued {
  job_id: number
  message: string
}

export interface ArtworkPullRequest {
  sync_target_index: number
  source?: string
  drive_ids?: number[] | null
  paste?: string | null
  types?: string[]
  min_backdrop_width?: number
  make_white_logos?: boolean
  skip_unreleased?: boolean
  force_refetch?: boolean
  sync_after_run?: boolean
  dry_run?: boolean
}

export interface ArtworkScopeItem {
  title: string
  year: number | null
  media_type: 'movie' | 'tv' | 'collection'
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  missing: ('logo' | 'background' | 'squareart')[]
}

export interface ArtworkScopeItems {
  items: ArtworkScopeItem[]
  total: number
  scope_label: string
  source: 'scope' | 'poster_scope' | 'poster_drives'
}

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
  artwork_type: 'logo' | 'background' | 'squareart' | 'card'
  drives: ArtworkSearchDrive[]
  drive_count: number
}

export interface ArtworkSearchResponse {
  query: string
  count: number
  items: ArtworkSearchItem[]
}

export interface ArtworkSubscribeRequest {
  synced_types?: string[] | null
}

export interface ArtworkSyncStarted {
  job_id: number
  message: string
}

export interface ArtworkUnmatchedResults {
  logo: UnmatchedResults
  background: UnmatchedResults
  squareart: UnmatchedResults
  card?: UnmatchedResults
  last_run: string | null
}

export interface AssetRenameJob {
  job_id: number
  type: string
}

export interface AssetRenameRequest {
  dry_run?: boolean
}

export interface AssetRenameStarted {
  jobs: AssetRenameJob[]
  job_id: number | null
  status: string
  message: string
}

export interface AssetUploadCacheClearRequest {
  file_path?: string | null
}

export interface AssetUploadInstanceMapEntry {
  plex_instance: string
  library_key: string
}

export interface AssetUploadInstanceRouting {
  map: Record<string, AssetUploadInstanceMapEntry[]>
}

export interface AssetUploadInstanceRoutingSaved {
  message: string
  map: Record<string, AssetUploadInstanceMapEntry[]>
}

export interface AssetUploadRunRequest {
  dry_run?: boolean
  reapply?: boolean
  remove_overlay_label?: boolean
  sync_before_upload?: boolean
  rename_before_upload?: boolean
  border_before_upload?: boolean
}

export interface AssetUploadSingleManualRequest {
  media_type: string
  title: string
  year?: number | null
  season_number?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  plex_rating_key?: string | null
  dry_run?: boolean
  reapply?: boolean
  remove_overlay_label?: boolean
  rename_before_upload?: boolean
}

export interface AuthActionResult {
  message: string
}

export interface AuthStatus {
  password_set: boolean
}

export interface AvailableScripts {
  scripts: string[]
  scripts_dir: string
}

export interface BackupRestored {
  message: string
  restored_files: Record<string, boolean>
}

export interface BackupSaved {
  message: string
  path: string
}

export interface BackupStorage {
  path: string
  retention: number
  default_path: string
  is_docker: boolean
}

export interface BackupStorageRequest {
  path: string
  retention: number
}

export interface BackupStorageSaved {
  path: string
  retention: number
  default_path: string
}

export interface BorderOverlay {
  name: string
  source: 'user' | 'preset'
}

export interface BorderOverlayDeleted {
  success: true
  deleted: string
}

export interface BorderOverlayUploaded {
  success: true
  name: string
  source: 'user'
}

export interface BorderOverlays {
  overlays: BorderOverlay[]
}

export interface BorderReplacerRunRequest {
  dry_run?: boolean
  mode?: string | null
}

export interface ClaimDone {
  status: 'done'
  label: string
}

export interface ClaimIdarrRun {
  id: number
  index: number
  sync_after: boolean
}

export interface ClaimMatch {
  status: 'match'
  type: 'request' | 'list_item'
  where: 'requests' | 'list-items'
  id: string
  label: string
  has_thread: boolean
  upload: ClaimUploadWords
}

export interface ClaimMatchPicked {
  status: 'match'
  type: 'request' | 'list_item'
  where: 'requests' | 'list-items'
  id: string
  label: string
  has_thread: boolean
  upload: ClaimUploadWords
  folders: number
  files: PickedExport[]
}

export interface ClaimNone {
  status: 'none' | 'no_id' | 'not_connected' | 'expired'
}

export interface ClaimSeveral {
  status: 'several'
  type: 'request' | 'list_item'
  labels: string[]
}

export interface ClaimUploadRequest {
  files?: ExportRef[] | null
  action?: string | null
  drive?: string | null
  token?: string | null
  batch?: string | null
  part?: number | null
  of?: number | null
}

export interface ClaimUploadResult {
  posted: number
  messages: number
  idarr: number
  drive: string
  idarr_job: ClaimIdarrRun | null
  warnings: string[]
  did: string
}

export interface ClaimUploadWords {
  will: string
  aside: string
  problem: string
}

export interface CleanupDone {
  success: boolean
  deleted_count: number
  poster_records_deleted: number
  artwork_records_deleted: number
  deleted_ids: number[]
  by_location: Record<string, number>
  drive_counters_refreshed: number
  message: string
}

export interface CleanupFlowJobConfigInput {
  enabled?: boolean
  delete_unknown?: boolean
}

export interface CleanupFlowJobConfigOutput {
  enabled: boolean
  delete_unknown: boolean
}

export interface CleanupPreview {
  total_records: number
  orphaned_count: number
  by_location: Record<string, number>
  by_drive: Record<string, number>
  would_delete: number
  orphaned_records: OrphanedRecord[] | null
  sample_records: OrphanedRecord[] | null
}

export interface ClearPasswordRequest {
  current_password: string
}

export interface CommunityCacheCleared {
  ok: boolean
}

export interface CommunityListOwner {
  id: string
  name: string
  count: number
}

export interface CommunityListOwners {
  owners: CommunityListOwner[]
}

export interface CommunityRequestCount {
  count: number
}

export interface CommunityRequestSubmitted {
  status: 'created' | 'upgraded' | 'already_requested'
  request_id: string
}

export interface ConnectionTested {
  success: boolean
  message: string
  version: string | null
}

export interface CropSquareArtRequest {
  sync_target_index: number
  title: string
  media_type: string
  source: string
  ref: string
  x: number
  y: number
  size: number
  year?: number | string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  confirm_overwrite?: boolean
}

export interface CustomArtworkDriveRequest {
  name: string
  drive_id?: string | null
  custom_path?: string | null
  priority?: number
  subscribed?: boolean
  sync_enabled?: boolean
  synced_types?: string[] | null
}

export interface CustomBadgeStored {
  success: true
  id: string
  width: number
  height: number
}

export interface CustomDriveRequest {
  name: string
  drive_id?: string | null
  style_type?: 'CL2K' | 'MM2K' | 'Custom'
  custom_path?: string | null
  priority?: number
  subscribed?: boolean
  sync_enabled?: boolean
}

export interface DashboardDriveCounts {
  total: number
  subscribed: number
  synced: number
  by_type: DriveStyleCounts
}

export interface DashboardStats {
  total_posters: number
  subscribed_posters: number
  posters_by_type: DriveStyleCounts
  drives: DashboardDriveCounts
  subscribed_drives_by_type: DriveStyleCounts
}

export interface DebugStatus {
  debug_enabled: boolean
}

export interface DebugToggled {
  debug_enabled: boolean
  message: string
}

export interface DetectFlowJobConfigInput {
  enabled?: boolean
  stop_on_error?: boolean
}

export interface DetectFlowJobConfigOutput {
  enabled: boolean
  stop_on_error: boolean
}

export interface DiscordIdentityPayload {
  discord_user_id: string
  discord_username?: string | null
  discord_token?: string | null
}

export interface DiscordIdentityStored {
  ok: boolean
}

export interface DiscordNotificationConfigRequest {
  enabled?: boolean
  webhook_url?: string
  mention?: string
  mention_on_error?: boolean
  mention_on_success?: boolean
  mention_on_info?: boolean
  features: Record<string, DiscordNotificationFeatureConfigInput>
}

export interface DiscordNotificationFeatureConfigInput {
  enabled?: boolean
  on_success?: boolean
  on_error?: boolean
  include_summary?: boolean
  include_details?: boolean
  webhook_url?: string
  mention?: string
  mention_on_error?: boolean
  mention_on_success?: boolean
  mention_on_info?: boolean
}

export interface DiscordNotificationFeatureConfigOutput {
  enabled: boolean
  on_success: boolean
  on_error: boolean
  include_summary: boolean
  include_details: boolean
  webhook_url: string
  mention: string
  mention_on_error: boolean
  mention_on_success: boolean
  mention_on_info: boolean
}

export interface DiscordNotificationSettings {
  enabled: boolean
  webhook_url: string
  mention: string
  mention_on_error: boolean
  mention_on_success: boolean
  mention_on_info: boolean
  features: Record<string, DiscordNotificationFeatureConfigOutput>
}

export interface DriveDeleted {
  message: string
  poster_records_deleted: number
  schedules_deleted: number
  files_deleted: boolean
}

export interface DrivePriority {
  drive_ids: number[]
  enabled_styles: string[]
}

export interface DriveSchema {
  id: number
  name: string
  display_name: string | null
  drive_id: string
  style_type: string
  description: string | null
  subscribed: boolean
  sync_enabled: boolean
  priority: number
  custom_path: string | null
  is_custom: boolean
  is_deprecated: boolean
  last_synced: string | null
  last_rename_processed: string | null
  sync_file_count: number
  last_files_transferred: number
  poster_count: number
  unprocessed_count: number
}

export interface DriveStorageFolder {
  path: string
  default_path: string
  is_docker: boolean
}

export interface DriveStorageFolderSaved {
  path: string
}

export interface DriveStyleCounts {
  cl2k: number
  mm2k: number
  custom: number
}

export interface DriveSubscribed {
  message: string
  drive: DriveSchema
  restored_to_priority: boolean
  added_to_priority: boolean
  scan_job_id: number | null
}

export interface DriveUnsubscribed {
  message: string
  drive: DriveSchema
  removed_from_priority: boolean
  files_deleted: boolean
  poster_records_deleted: number
}

export interface DriveUpdateRequest {
  priority?: number | null
  custom_path?: string | null
  style_type?: 'CL2K' | 'MM2K' | 'Custom' | null
  subscribed?: boolean | null
  sync_enabled?: boolean | null
  drive_id?: string | null
}

export interface DriveUsage {
  drive_id: string
  name: string
  style: string
  count: number
  outranked: number
}

export interface DrivesReloadFailed {
  success: false
  error: string
}

export interface DrivesReloaded {
  success: true
  added: number
  updated: number
  deprecated: number
  reactivated: number
  file_counts_updated: number
}

export interface EpisodeStill {
  season: number
  episode: number
  name: string
  air_date: string | null
  source: 'tmdb' | 'tvdb'
  ref: string
  filename: string
  have: boolean
}

export interface EpisodeStills {
  season: number
  episodes: EpisodeStill[]
}

export interface ExportRef {
  source: string
  name: string
}

export interface ExportSaved {
  filename: string
  saved: true
  folder: string
}

export interface FlowConfigInput {
  idarr?: IdarrFlowJobConfigInput
  sync_drives?: SyncFlowJobConfigInput
  rename_assets?: FlowJobConfigInput
  detect_unmatched?: DetectFlowJobConfigInput
  border_replacer?: FlowJobConfigInput
  asset_upload?: FlowJobConfigInput
  cleanup_assets?: CleanupFlowJobConfigInput
}

export interface FlowConfigOutput {
  idarr: IdarrFlowJobConfigOutput
  sync_drives: SyncFlowJobConfigOutput
  rename_assets: FlowJobConfigOutput
  detect_unmatched: DetectFlowJobConfigOutput
  border_replacer: FlowJobConfigOutput
  asset_upload: FlowJobConfigOutput
  cleanup_assets: CleanupFlowJobConfigOutput
}

export interface FlowJobConfigInput {
  enabled?: boolean
  stop_on_error?: boolean
}

export interface FlowJobConfigOutput {
  enabled: boolean
  stop_on_error: boolean
}

export interface FlowRunRequest {
  dry_run?: boolean
  workflow_id?: number | null
}

export interface FoundLibrary {
  title: string
  key: number | string
  type: 'movie' | 'show'
  enabled: boolean
}

export interface FulfilledRequestStyles {
  styles: ('CL2K' | 'MM2K' | '')[]
}

export interface GalleryArtworkSaved {
  status: 'added' | 'exists'
  written: string
}

export interface GdriveStoragePathRequest {
  path: string
}

export interface GeminiImageDeleted {
  deleted: boolean
}

export interface GeminiImageRequest {
  path: string
  operation?: string
  role?: string
  image_size?: string
  model?: string | null
  prompt?: string | null
  source?: string
  title?: string
  media_type?: string
  year?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  season?: number | null
}

export interface GeminiImageResponse {
  operation: 'remove_text' | 'extract_logo'
  ref: string
  file_url: string
  image_base64: string
  mime_type: string
  width: number
  height: number
  output_width: number
  output_height: number
  model: 'gemini-nano-banana-2.1' | 'gemini-nano-banana-3' | 'gemini-3.1-flash-image' | 'gemini-3-pro-image'
  image_size: '1K' | '2K' | '4K'
  elapsed_seconds: number
  filename: string
}

export interface GeminiKeepRequest {
  ref: string
}

export interface GeminiPromptSet {
  detailed: string
  simple: string
}

export interface GeminiPrompts {
  remove_text: GeminiPromptSet
  extract_logo: GeminiPromptSet
}

export interface HookConfigInput {
  enabled?: boolean
  script?: string
  run_when?: 'always' | 'scheduled' | 'manual'
  trigger_on?: 'always' | 'success' | 'failure'
}

export interface HookConfigOutput {
  enabled: boolean
  script: string
  run_when: 'always' | 'scheduled' | 'manual'
  trigger_on: 'always' | 'success' | 'failure'
}

export interface HookSettings {
  hooks: Record<string, LabeledHook>
  scripts_dir: string
}

export interface HooksPayload {
  hooks: Record<string, HookConfigInput>
}

export interface HooksSaved {
  message: string
  hooks: Record<string, HookConfigOutput>
}

export interface IdarrCacheCleaned {
  success: true
  action: 'clear_all' | 'prune_unmatched' | 'purge_stale' | 'prune_targeted'
  deleted: number
  remaining: number
  purged_items: IdarrPurgedTitle[]
}

export interface IdarrCacheContext {
  matched: boolean
  last_checked_at: string | null
  candidate_refreshed_at: string | null
}

export interface IdarrCacheMaintenanceRequest {
  action: 'clear_all' | 'prune_unmatched' | 'purge_stale' | 'prune_targeted'
  days?: number | null
  title?: string | null
  asset_key?: string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  sync_target_index: number
}

export interface IdarrCacheStats {
  total: number
  matched: number
  unmatched: number
  never_checked: number
}

export interface IdarrCandidate {
  tmdb_id: number
  tvdb_id: number | null
  imdb_id: string | null
  title: string
  year: number | null
  poster_url: string | null
  overview: string
  popularity: number
  vote_average: number
  media_type: 'movie' | 'show' | 'collection'
  match_reason: IdarrMatchReason
}

export interface IdarrConfig {
  sync_targets: IdarrSyncTarget[]
  tmdb_api_key: string
  auto_rename_quick_add: boolean
  auto_upload_quick_add: boolean
  remove_non_image_files: boolean
  show_unmatched: boolean
  pending_matches: boolean
  skip_collections: boolean
  force_sync_after_run: boolean
  show_in_workflow: boolean
  limit: number | null
  frequency_days: number
  recheck_limit: number | null
  tvdb_frequency: number
  duplicates_retention_days: number
}

export interface IdarrFlowJobConfigInput {
  enabled?: boolean
  stop_on_error?: boolean
  scope_indices?: number[]
  sync_after_run?: boolean
}

export interface IdarrFlowJobConfigOutput {
  enabled: boolean
  stop_on_error: boolean
  scope_indices: number[]
  sync_after_run: boolean
}

export interface IdarrIgnoredTitle {
  asset_key: string
  title: string
  type: string
  year?: number | null
  created_at?: string | null
  alias_keys?: string[]
}

export interface IdarrIgnoredTitleAdded {
  success: true
  asset_key: string
}

export interface IdarrIgnoredTitleRemoved {
  success: true
  asset_key: string
  restored_pending: boolean
}

export interface IdarrIgnoredTitleRequest {
  title: string
  year?: number | null
  type: string
  asset_key?: string | null
  sync_target_index: number
}

export interface IdarrIgnoredTitles {
  items: IdarrIgnoredTitle[]
}

export interface IdarrIgnoredTitlesBulkRequest {
  titles?: string[]
  sync_target_index: number
}

export interface IdarrIgnoredTitlesImported {
  success: true
  requested_titles: number
  resolved_entries: number
  added: number
  total: number
}

export interface IdarrIgnoredTitlesReplaced {
  success: true
  requested_titles: number
  resolved_entries: number
  total: number
}

export interface IdarrLastRun {
  completed_at?: string | null
  stats?: Record<string, unknown>
  details?: Record<string, unknown>
  warnings?: string[]
  unmatched_count?: number
}

export interface IdarrMatchReason {
  score: number
  reasons: string[]
  summary: string
}

export interface IdarrPendingCandidates {
  asset_key: string
  title: string
  year: number | null
  type: 'movie' | 'show' | 'collection' | 'pending'
  candidates: IdarrCandidate[]
  resolution_history: IdarrResolutionEvent[]
}

export interface IdarrPendingCandidatesRequest {
  asset_key?: string | null
  title: string
  year?: number | null
  type: string
  sync_target_index: number
}

export interface IdarrPendingCleared {
  success: true
  deleted: number
}

export interface IdarrPendingCount {
  count: number
}

export interface IdarrPendingEntry {
  add_tmdb_url_here: string
  google_search: string
  files: string
}

export interface IdarrPendingIgnoreUploadRequest {
  asset_key: string
  relative_path?: string
  sync_target_index: number
  upload?: boolean
}

export interface IdarrPendingIgnored {
  success: true
  asset_key: string
  upload_job_id: number | null
}

export interface IdarrPendingItem {
  asset_key: string
  title: string
  year: number | null
  type: string
  created_at: string | null
  updated_at: string | null
  suggested_ids: IdarrSuggestedIds
  cache_context: IdarrCacheContext
  preview_url: string | null
  source_filenames: string[] | null
  files_type: 'movie' | 'show' | 'collection' | null
  asset_subtype: 'logo' | 'background' | 'squareart' | 'card' | null
  pending_status: 'resolved' | 'resolved_renamed' | null
  conflict_files: string[] | null
  conflict_file_tracked: boolean[] | null
  conflict_target_name: string | null
  conflict_file_previews: (string | null)[] | null
  pending_entry: IdarrPendingEntry
  pending_reason: string | null
  candidates: IdarrCandidate[]
  resolution_history: IdarrResolutionEvent[]
  history: IdarrUnmatchedHistory
}

export interface IdarrPendingMatches {
  items: IdarrPendingItem[]
  total: number
  limit: number | null
  offset: number
}

export interface IdarrPendingResolveRequest {
  asset_key: string
  action?: 'resolve' | 'dismiss' | 'ignore'
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  tmdb_input?: string | null
  tmdb_type?: string | null
  sync_target_index: number
  mark_as_renamed?: boolean
}

export interface IdarrPendingResolved {
  success: true
  action: 'resolve' | 'dismiss' | 'ignore'
  asset_key: string
}

export interface IdarrPurgedTitle {
  title: string
  year: number | null
  asset_key: string
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
}

export interface IdarrResolutionEvent {
  resolved_at: string
  source: 'manual' | 'candidate' | 'tmdb_input'
  action: 'resolve' | 'dismiss' | 'ignore'
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  candidate_reason: IdarrMatchReason | null
  tmdb_input?: string | null
}

export interface IdarrRevertAction {
  operation: string | null
  status: 'reverted' | 'skipped' | 'error'
  reason?: string
  from?: string
  to?: string
  deleted?: string
}

export interface IdarrRevertRequest {
  dry_run?: boolean
  sync_target_index: number
}

export interface IdarrRunOutcome {
  source_filename: string
  final_filename: string
  relative_path: string
  title: string
  year: number | null
  asset_key?: string
  status: 'uploaded' | 'ready' | 'ignored' | 'pending' | 'conflict' | 'upload_failed' | 'missing'
  reason: string
  uploaded: boolean
}

export interface IdarrRunResult {
  job_id: number
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled' | 'unknown'
  finished: boolean
  outcomes: IdarrRunOutcome[]
  upload_job_id: number | null
  error: string
}

export interface IdarrRunReverted {
  success: boolean
  dry_run: boolean
  run_id: number
  reverted: number
  skipped: number
  errors: number
  used_cache_rename_history: boolean
  actions: IdarrRevertAction[]
}

export interface IdarrSourceFileArchived {
  success: true
  filename: string
  archived_path: string | null
  skipped?: true
}

export interface IdarrSuggestedIds {
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
}

export interface IdarrSyncTarget {
  personal_drive_id: string
  source_dir: string
  label?: string
  scope_token?: string
  is_asset_drive?: boolean
  is_psd_drive?: boolean
}

export interface IdarrUnmatchedHistory {
  unmatched_run_count: number
  last_unmatched_at: string | null
  source_path?: string | null
}

export interface IdarrUploadsStored {
  success: true
  source_dir: string
  uploaded_count: number
  skipped_count: number
  uploaded: string[]
  skipped: string[]
}

export interface ImageKindSettings {
  kinds: ('poster' | 'background' | 'logo' | 'squareart' | 'card')[]
}

export interface ImageResetSettings {
  kinds: ('poster' | 'background' | 'logo' | 'squareart' | 'card')[]
  posterflow_only: boolean
}

export interface ImportedOverlay {
  type: string
  overlay: OverlayDefinition
}

export interface JobLogContent {
  content: string
  filename: string
}

export interface JobLogFile {
  name: string
  path: string
  size: number
  modified: number
  job_id: number | null
  started_at: string | null
}

export interface JobLogs {
  sync_one: JobLogFile[]
  sync_all: JobLogFile[]
  asset_upload: JobLogFile[]
  workflow: JobLogFile[]
  asset_renamer: JobLogFile[]
  border_replacer: JobLogFile[]
  overlays: JobLogFile[]
  tools: JobLogFile[]
  unmatched_assets: JobLogFile[]
  idarr: JobLogFile[]
  artwork_pull: JobLogFile[]
}

export interface JobSchema {
  id: number
  job_type: string
  target?: string | null
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  progress: number
  message: string | null
  error: string | null
  started_at: string
  completed_at: string | null
}

export interface JobStarted {
  success: true
  job_id: number
  message: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
}

export interface KeptGeminiImage {
  ref: string
  role: 'poster' | 'background' | 'logo'
  source: 'tmdb' | 'tvdb' | 'fanart' | 'apple'
  season: number | null
  operation: 'remove_text' | 'extract_logo'
  width: number
  height: number
  download_name: string
  url_full: string
  url_thumb: string
}

export interface LabeledHook {
  enabled: boolean
  script: string
  run_when: 'always' | 'scheduled' | 'manual'
  trigger_on: 'always' | 'success' | 'failure'
  label: string
}

export interface LibrariesFound {
  success: boolean
  libraries: FoundLibrary[]
}

export interface LibraryConfigSaved {
  message: string
  instance: string
}

export interface LibraryItem {
  media_type: 'movie' | 'show' | 'collection'
  title: string
  year: number | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  seasons: number[]
  source: string
  poster_url: string | null
  thumb_url: string | null
}

export interface LibrarySearchResults {
  query: string
  count: number
  total: number
  items: LibraryItem[]
}

export interface LocalArtworkFile {
  name: string
  path: string
  source: 'bundled' | 'art' | 'folder'
  width: number | null
  height: number | null
}

export interface LocalArtworkFolder {
  folder: string
  art_dir: string
  backgrounds: LocalArtworkFile[]
  squareart: LocalArtworkFile[]
  truncated: boolean
  error: string | null
}

export interface LogEntry {
  timestamp: string
  level: string
  message: string
}

export interface LogHistoryPage {
  entries: LogEntry[]
  cursor: number
}

export interface LogSearchResult {
  entries: LogEntry[]
  total: number
  truncated: boolean
}

export interface LogsCleared {
  message: string
}

export interface MakerDiscoveryItem {
  name: string
  date: string
  popularity: number
  overview: string
  type: string
  homepage: string
  language: string
  poster_url: string
  imdb_id: string
  tvdb_id: number | null
  statuses: MakerDiscoveryTypeStatus[]
}

export interface MakerDiscoveryTypeStatus {
  type: string
  have: boolean
  have_sources: string[]
  synced: boolean
  synced_sources: string[]
}

export interface MakerIdarrConfig {
  sync_targets?: Record<string, unknown>[]
  tmdb_api_key?: string
  auto_rename_quick_add?: boolean
  auto_upload_quick_add?: boolean
  remove_non_image_files?: boolean
  show_unmatched?: boolean
  pending_matches?: boolean
  skip_collections?: boolean
  force_sync_after_run?: boolean
  show_in_workflow?: boolean
  limit?: number | null
  frequency_days?: number
  recheck_limit?: number | null
  tvdb_frequency?: number
  duplicates_retention_days?: number
}

export interface MakerMonitorConfigInput {
  tmdb_api_key?: string
  lookahead_days?: number
  drive_ids?: number[]
  enable_discovery?: boolean
  discovery_popularity?: number
  discovery_vote_count?: number
  discovery_max_results?: number
  discovery_languages?: string[]
  missing_retention_days?: number
}

export interface MakerMonitorConfigOutput {
  tmdb_api_key: string
  lookahead_days: number
  drive_ids: number[]
  enable_discovery: boolean
  discovery_popularity: number
  discovery_vote_count: number
  discovery_max_results: number
  discovery_languages: string[]
  missing_retention_days: number
}

export interface MakerMonitorDiscoveryResult {
  shows: MakerDiscoveryItem[]
  movies: MakerDiscoveryItem[]
}

export interface MakerMonitorRunQueuedResponse {
  job_id: number
  message: string
}

export interface MakerMonitorRunRequest {
  config?: MakerMonitorConfigInput | null
  save_config?: boolean
}

export interface ManualMedia {
  id: number
  title: string
  year: number | null
  media_type: 'movie' | 'show'
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  seasons: number[]
  created_at: string | null
}

export interface ManualMediaAdded {
  success: true
  entry: ManualMedia
}

export interface ManualMediaCreateRequest {
  title: string
  year?: number | null
  media_type: string
  seasons_count?: number | null
  include_specials?: boolean | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export interface ManualMediaDeleted {
  success: true
  deleted_id: number
}

export interface ManualMediaList {
  entries: ManualMedia[]
}

export interface ManualUploadSettings {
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

export interface ManualUploadSettingsSaved {
  dry_run: boolean
  reapply: boolean
  remove_overlay_label: boolean
  sync_before_upload: boolean
  rename_before_upload: boolean
  border_before_upload: boolean
  upload_delay_ms: number
  upload_artwork: boolean
  upload_cards: boolean
  success: true
}

export interface MatchReport {
  generated_at: string
  app_version: string
  item: MatchReportItem
  library: MatchReportLibrary
  reference: MatchReportReferences
  placed: MatchReportPlaced | null
  drives: MatchReportDrives
  candidates: MatchReportCandidates
  unscannable: MatchReportUnscannable[]
  nonpriority_hits: MatchReportOtherDriveHit[]
  close_titles: MatchReportCloseTitle[]
  verdicts: MatchReportVerdict[]
}

export interface MatchReportCandidate {
  title: string | null
  year: number | null
  type: string | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  drive: string | null
  files: string[]
  season_numbers: number[]
  has_main: boolean
  malformed_tags: string[]
  file_ids: MatchReportIds | null
  found_by: 'id' | 'title'
  matched: boolean
  reason: string
  newest_file: string | null
  artwork_types: string[] | null
}

export interface MatchReportCandidates {
  considered: number
  shown: number
  omitted: number
  id_pool: number
  items: MatchReportCandidate[]
}

export interface MatchReportCloseTitle {
  title: string | null
  year: number | null
  similarity: number
  files: string[]
}

export interface MatchReportDrive {
  name: string
  style_type: string
  local_path: string
  last_synced: string | null
  missing: boolean
}

export interface MatchReportDrives {
  scanned: MatchReportDrive[]
  total_assets: number
  error: string | null
}

export interface MatchReportIds {
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
}

export interface MatchReportItem {
  media_type: 'movies' | 'shows' | 'collections'
  title: string
  year: number | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  missing_seasons: number[]
  missing_main: boolean
  artwork_type: 'logo' | 'background' | 'squareart' | null
}

export interface MatchReportLibrary {
  found: boolean
  records: MatchReportLibraryRecord[]
  manual_entry: boolean
  on_ignore_list: boolean
  excluded_by: string[]
  effective_ids: MatchReportIds
  ids_source: string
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
  status: string | null
  available: boolean | null
  source: string | null
  alternate_titles: string[]
  seasons_with_episodes: number[]
}

export interface MatchReportOtherDriveHit {
  title: string | null
  year: number | null
  drive: string | null
  reason: string
  files: string[]
}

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
  retrievable: boolean
  retrieved_by: string | null
  id_conflicts: string[]
  siblings: string[]
}

export interface MatchReportReference {
  skipped?: string
  error?: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  title?: string
  year?: number | null
  alternate_titles?: string[]
  alternate_titles_total?: number
}

export interface MatchReportReferences {
  tmdb: MatchReportReference
  tvdb: MatchReportReference
  plex: MatchReportServers
}

export interface MatchReportRequest {
  media_type: string
  title: string
  year?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  missing_seasons?: number[] | null
  missing_main?: boolean
  artwork_type?: string | null
}

export interface MatchReportResult {
  report: MatchReport
  report_text: string
  filename: string
}

export interface MatchReportServer {
  instance: string
  type: string
  error?: string
  missing?: true
  title?: string | null
  year?: number | null
  library?: string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export interface MatchReportServers {
  skipped?: string
  error?: string
  missing?: string
  servers?: MatchReportServer[]
  instance?: string
  type?: string
  title?: string | null
  year?: number | null
  library?: string | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export interface MatchReportStatus {
  job_id: number
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled' | 'expired'
  progress: number
  message: string | null
  error: string | null
  result: MatchReportResult | null
}

export interface MatchReportUnscannable {
  file: string
  drive_dir: string
  reason: string
}

export interface MatchReportVerdict {
  level: 'problem' | 'ok' | 'info'
  code: string
  message: string
}

export interface MonitorAlert {
  state: 'on' | 'dismissed' | 'later'
  remind_on: string
  remind_choices: MonitorRemindChoice[]
}

export interface MonitorAlertRequest {
  library_name: string
  library_type: string
  tmdb_id: string
  season_number: number
  action: 'dismiss' | 'later' | 'restore'
  remind_days?: number | null
}

export interface MonitorLibraryWithAlerts {
  library_name: string
  library_type: string
  total_scanned: number
  premieres_found: number
  posters_needed: number
  shows: MonitorShowWithAlert[]
}

export interface MonitorNeededCount {
  count: number
}

export interface MonitorRemindChoice {
  days: number
  on: string
}

export interface MonitorResultWithAlerts {
  lookahead_days: number
  range_start: string
  range_end: string
  total_scanned: number
  total_premieres: number
  total_needed: number
  libraries: MonitorLibraryWithAlerts[]
  discovery: MakerMonitorDiscoveryResult | null
}

export interface MonitorShowWithAlert {
  tmdb_id: string
  name: string
  homepage: string
  season_number: number
  date: string
  first_air_year: string
  poster_exists: boolean
  poster_url: string
  overview: string
  imdb_id: string
  tvdb_id: number | null
  external_sources: string[]
  date_source: string
  alert: MonitorAlert | null
}

export interface MyCommunityRequestCounts {
  pending: number
  in_progress: number
}

export interface NewDriveEntry {
  id: number
  drive_id: string
  name: string
  display_name: string | null
  style_type: string | null
  added_at: string
  seen: boolean
}

export interface NewDrives {
  poster: NewDriveEntry[]
  artwork: NewDriveEntry[]
  unseen_count: number
}

export interface NotificationSettingsSaved {
  message: string
}

export interface NotificationTestSent {
  success: true
  message: string
}

export interface OrphanedRecord {
  id: number
  asset_type: string
  file_name: string
  file_path: string
  drive_id: string
  drive_name: string
  reason: string
  downloaded_at: string | null
  last_processed: string | null
}

export interface OverlayBorderChoice {
  key: string
  kind: 'holiday' | 'rule'
  name: string
  detail: string
}

export interface OverlayChoice {
  value: string
  label: string
}

export interface OverlayDefinition {
  name: string
  enabled: boolean
  all_libraries: boolean
  libraries: string[]
  borders: string[]
  canvas: 'poster' | 'card'
  keep_in_crop?: boolean
  placement: OverlayPlacement
  options: Record<string, unknown>
}

export interface OverlayExportOptions {
  images: Record<string, number>
}

export interface OverlayField {
  kind: 'number' | 'toggle' | 'text' | 'color' | 'select' | 'states' | 'images' | 'toggles' | 'pair' | 'badges'
  key: string
  label: string
  help?: string
  canvas?: 'poster' | 'card'
  section?: string
  compact?: boolean
  in_text_card?: boolean | 'cell'
  depends_on?: string
  show_when?: Record<string, string | string[]>
  disabled_when?: Record<string, string>
  disabled_help?: string
  min?: number
  max?: number
  step?: number
  alpha?: boolean
  optional?: boolean
  options?: OverlayChoice[]
  items?: OverlayFieldItem[]
  item_label?: string
  toggles?: OverlayToggle[]
  split?: number | number[]
  set_option?: string
  noun?: string
  set_map?: Record<string, string>
  choices?: Record<string, OverlayChoice[]>
  options_from?: string
  pair?: OverlayField[]
  kind_option?: string
  text_help?: string
  text_limit?: number
  fields?: OverlayRuleField[]
  modes?: OverlayChoice[]
}

export interface OverlayFieldItem {
  key: string
  label: string
  fields: OverlayField[]
  disabled_fields?: string[]
}

export interface OverlayFont {
  id: string
  label: string
  source: 'config' | 'bundled'
  weights: string[]
}

export interface OverlayFonts {
  fonts: OverlayFont[]
}

export interface OverlayGroupOptions {
  group: string
  weight: string
}

export interface OverlayImage {
  key: string
  label: string
  source: 'custom' | 'bundled' | 'fallback' | 'none'
  custom: boolean
}

export interface OverlayImageList {
  type: string
  set: string
  set_label: string
  fallback_label: string
  noun: string
  folder: string
  images: OverlayImage[]
}

export interface OverlayImageRemoved {
  success: true
  type: string
  key: string
  set: string
  custom: false
}

export interface OverlayImageStored {
  success: true
  type: string
  key: string
  set: string
  custom: true
  width: number
  height: number
}

export interface OverlayImportContents {
  file: string
  overlays: OverlayImportItem[]
  images: OverlayImportImages[]
  unknown: number
}

export interface OverlayImportImages {
  type: string
  label: string
  noun: string
  count: number
  replaces: number
}

export interface OverlayImportItem {
  index: number
  type: string
  type_label: string
  name: string
  badges: number | null
  images: number
  missing_images: number
  notes: string[]
}

export interface OverlayPlacement {
  horizontal_align: 'left' | 'center' | 'right'
  horizontal_offset: number
  vertical_align: 'top' | 'center' | 'bottom'
  vertical_offset: number
  font: string
  font_weight: string
  font_size: number
  font_color: string
  letter_spacing: number
  stroke_width: number
  stroke_color: string
  back_enabled: boolean
  back_style: 'solid' | 'gradient' | 'band'
  back_color: string
  back_padding: number
  back_min_width: number
  back_max_width: number
  back_radius: number
  back_line_color: string
  back_line_width: number
  gradient_start: string
  gradient_mode: 'linear' | 'center'
  gradient_angle: number
  gradient_spread: number
  gradient_band_offset: number
  gradient_band_height: number
  gradient_band_left: number
  gradient_band_right: number
  gradient_band_curve: 'linear' | 'soft'
  gradient_band_edge?: 'top' | 'bottom'
}

export interface OverlayPlacementLock {
  when: Record<string, unknown>
  note: string
}

export interface OverlayRuleField {
  key: string
  label: string
  group: string
  kind: 'tag' | 'text' | 'number' | 'days' | 'choice'
  ops: OverlayChoice[]
  options: OverlayChoice[]
  help: string
  placeholder: string
  step: number
  pattern: string
  needs: string[]
  suggest: '' | 'list' | 'search'
  multi: boolean
  start: number | string | null
  region: boolean
  offered: boolean
}

export interface OverlayRuleValue {
  value: string
  label: string
  note?: string
  instance?: string
}

export interface OverlayRuleValues {
  field: string
  values: OverlayRuleValue[]
  unreachable: string[]
}

export interface OverlayRunRequest {
  dry_run?: boolean
  mode?: string | null
}

export interface OverlayToggle {
  key: string
  label: string
  help?: string
}

export interface OverlayTypeConfig {
  enabled: boolean
  overlays: OverlayDefinition[]
}

export interface OverlayTypeInfo {
  canvases: ('poster' | 'card')[]
  card_schema: OverlayField[] | null
  card_placement: OverlayPlacement | null
  key: string
  label: string
  description: string
  order: number
  targets: string[]
  needs: string[]
  hidden_placement: string[]
  hidden_placement_when: Record<string, Record<string, unknown>> | null
  placement_lock: OverlayPlacementLock | null
  multi: boolean
  group_options: OverlayGroupOptions | null
  schema: OverlayField[]
  variants: OverlayVariant[]
  default_placement: OverlayPlacement
  default_options: Record<string, unknown>
}

export interface OverlayTypes {
  types: OverlayTypeInfo[]
}

export interface OverlayVariant {
  key: string
  label: string
  option?: string
  labels?: Record<string, string>
  group?: string
  item?: string
  server?: string
}

export interface OverlaysConfig {
  enabled: boolean
  all_libraries: boolean
  libraries: string[]
  badge_server_posters: boolean
  badge_server_cards: boolean
  badge_video_frames: boolean
  prune_plex_uploads: boolean
  types: Record<string, OverlayTypeConfig>
}

export interface OverlaysConfigSaved {
  success: true
  config: OverlaysConfig
  badged_count: number
}

export interface OverlaysImported {
  success: true
  overlays: ImportedOverlay[]
  images: Record<string, number>
}

export interface OverlaysRunQueued {
  success: true
  job_id: number
  message: string
}

export interface OverlaysSettings {
  config: OverlaysConfig
  has_tmdb_key: boolean
  library_configs: SavedLibraryConfig[]
  badged_count: number
  borders: OverlayBorderChoice[]
  server_types: Record<string, string>
}

export interface PhotoshopQueue {
  items: QueuedPsd[]
}

export interface PhotoshopQueueRequest {
  filename: string
  style?: string
  name?: string
}

export interface PhotoshopQueued {
  queued: boolean
  pending: number
}

export interface PickedExport {
  name: string
  poster: string
  age: string
}

export interface PlexImageResetSettings {
  kinds: ('poster' | 'background' | 'logo' | 'squareart' | 'card')[]
  posterflow_only: boolean
  check_all: boolean
}

export interface PlexLibraryOverrideSettingsRequest {
  enabled: boolean
  configs?: SaveLibraryConfigRequest[]
}

export interface PlexManualSettingsRequest {
  dry_run?: boolean
  reapply?: boolean
  remove_overlay_label?: boolean
  sync_before_upload?: boolean
  rename_before_upload?: boolean
  border_before_upload?: boolean
  upload_delay_ms?: number
  upload_artwork?: boolean
  upload_cards?: boolean
}

export interface PlexMetadataPathFound {
  ok: true
  reason: string
  verified_title: string | null
}

export interface PlexMetadataPathRefused {
  ok: false
  reason: string
}

export interface PlexMetadataPaths {
  instances: string[]
  paths: Record<string, string>
}

export interface PlexMetadataPathsSaved {
  success: boolean
  paths: Record<string, string>
}

export interface PlexPathCheckRequest {
  instance: string
  path: string
}

export interface PlexPathsRequest {
  paths: Record<string, string>
}

export interface PlexTestRequest {
  url: string
  token: string
}

export interface PlexWebhookDedupeClearRequest {
  clear_all?: boolean
  instance?: string | null
  source?: string | null
  event_type?: string | null
  media_type?: string | null
  title?: string | null
  year?: number | null
  season_number?: number | null
}

export interface PlexWebhookSettingsRequest {
  enabled: boolean
  remove_overlay_label?: boolean
  artwork?: boolean
  cards?: boolean
  rename_then_upload?: boolean
  adopt_existing_processed?: boolean
  retry_attempts?: number
  retry_delay_seconds?: number
  upload_delay_ms?: number
}

export interface PosterActivityStats {
  posters_matched_today: number
  posters_renamed_today: number
  posters_renamed_week: number
  posters_borders_replaced_today: number
  synced_new_today: number
  synced_replaced_today: number
  synced_deleted_today: number
  synced_new_week: number
  synced_replaced_week: number
  synced_deleted_week: number
  synced_new_month: number
  synced_replaced_month: number
  synced_deleted_month: number
}

export interface PosterCheckItem {
  tmdb_id?: number | null
  tvdb_id?: number | null
  title: string
  year?: string
  media_type?: string
}

export interface PosterCheckRequest {
  items: PosterCheckItem[]
}

export interface PosterExportFile {
  name: string
  source: 'poster' | 'cl2k' | 'mm2k'
  size: number
  mtime: number
  season: number | null
  collection: boolean
  match: 'exact' | 'item' | null
  requested: boolean
  selected: boolean
}

export interface PosterExportFolder {
  source: 'poster' | 'cl2k' | 'mm2k'
  folder: string
  exists: boolean
}

export interface PosterExportList {
  folders: PosterExportFolder[]
  files: PosterExportFile[]
  truncated: boolean
  seasons: number[]
}

export interface PosterOverrideInput {
  media_type: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  title: string
  year?: number | null
  domain?: string
  scope?: string
  season?: number | null
  slot?: string | null
  drive_id: string
  file?: string | null
}

export interface PosterRequestPayload {
  tmdb_id?: number | null
  media_type: string
  title: string
  year?: number | null
  season_number?: number | null
  poster_path?: string | null
  imdb_id?: string | null
  tvdb_id?: number | null
  notes?: string | null
  style_tags?: string[] | null
  requested_by?: string | null
  ping_discord_id?: string | null
  discord_token?: string | null
}

export interface PosterSearchDrive {
  drive_id: string
  drive_name: string
  drive_type: string
  style_type: string
  is_custom: boolean
  poster_id: number
  image_url: string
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

export interface PosterStyleEntry {
  style: string
  seasons: number[]
}

export interface PostersStaged {
  staged: number
}

export interface QueuedPsd {
  filename: string
  style: 'CL2K' | 'MM2K'
  name: string
  psd_url: string
}

export interface RecentSyncedItem {
  id: number
  file_name: string
  drive_id: string
  drive_name: string
  downloaded_at: string | null
  file_mtime: number | null
  image_url: string
}

export interface RecentSyncedItems {
  items: RecentSyncedItem[]
  count: number
}

export interface RecentUploadCacheEntry {
  file_path: string
  uploaded_to_libraries: string[]
  uploaded_to_library_keys: string[]
  uploaded_to_rating_keys: string[]
  uploaded_editions: string[]
  uploaded_media_types: string[]
  file_hash?: string
  server_libraries?: string[]
}

export interface ReminderInput {
  kind?: string
  media_type: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  title: string
  year?: string | null
  poster_url?: string | null
  homepage?: string | null
  note?: string
}

export interface ReminderNoteInput {
  note?: string
}

export interface ReminderOut {
  id: number
  kind: 'poster' | 'artwork'
  media_type: 'movie' | 'tv' | 'collection'
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  title: string
  year: string
  poster_url: string | null
  homepage: string | null
  note: string
  created_at: string | null
  updated_at: string | null
}

export interface RenameStats {
  total_posters: number
  matched_posters: number
  unmatched_posters: number
  collections: number
  movies: number
  shows: number
  last_scan: string | null
  style_counts: Record<string, number>
  drive_usage: DriveUsage[]
  artwork_drive_usage: ArtworkDriveUsage[]
}

export interface RenameStatsItems {
  style_fallbacks: Record<string, RenamedPoster[]>
  drive_outranked: Record<string, RenamedPoster[]>
  artwork_drive_items: Record<string, (RenamedArtwork | RenamedCards)[]>
  artwork_drive_outranked: Record<string, (RenamedArtwork | RenamedCards)[]>
}

export interface RenameTagRequest {
  instance: string
  tag: string
  add?: number[]
  remove?: number[]
}

export interface RenamedArtwork {
  title: string
  year: number | null
  type: 'movie' | 'show' | 'collection'
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  available?: boolean | null
  season: null
  slot: string
  file?: string
}

export interface RenamedCards {
  title: string
  year: number | null
  type: 'movie' | 'show' | 'collection'
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  available?: boolean | null
  season: number
  folder: string
  cards: Record<string, string>
}

export interface RenamedPoster {
  title: string
  year: number | null
  type: 'movie' | 'show' | 'collection'
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  available?: boolean | null
  season: number | null
  drive_id?: string | null
  file?: string
}

export interface RenamerConfig {
  destination: string
  default_destination: string
  is_docker: boolean
  action_type: string
  asset_folders: boolean
  dry_run: boolean
  match_threshold: number
}

export interface RenamerConfigRequest {
  destination?: string | null
  destination_dir?: string | null
  action_type?: string | null
  asset_folders?: boolean | null
  dry_run?: boolean | null
  match_threshold?: number | null
}

export interface RevealSensitiveSettingRequest {
  setting_key: string
  field?: string | null
  instance_name?: string | null
  index?: number | null
}

export interface SaveGalleryArtworkRequest {
  path: string
  subtype?: string
  title: string
  media_type?: string
  year?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  confirm_overwrite?: boolean
  crop_x?: number | null
  crop_y?: number | null
  crop_size?: number | null
}

export interface SaveLibraryConfigRequest {
  instance_name: string
  libraries: Record<string, unknown>[]
}

export interface SavedLibrary {
  title: string
  key: number | string
  type: 'movie' | 'show' | null
  enabled: boolean
}

export interface SavedLibraryConfig {
  instance_name: string
  libraries: SavedLibrary[]
}

export interface SavedLibraryConfigs {
  configs: SavedLibraryConfig[]
}

export interface SavedPosterOverride {
  id: number
  media_type: 'movie' | 'show' | 'collection'
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  title: string
  year: number | null
  domain: 'poster' | 'artwork'
  scope: 'slot' | 'set'
  season: number | null
  slot: string | null
  drive_id: string
  file: string | null
}

export interface ScheduleCreate {
  job_type: string
  name: string
  enabled: boolean
  drive_id?: number | null
  drive_group?: string | null
  schedule_type: string
  schedule_value?: string | null
  job_config?: string | null
}

export interface ScheduleDeleted {
  message: string
}

export interface ScheduleResponse {
  id: number
  job_type: string
  name: string
  enabled: boolean
  drive_id: number | null
  drive_group: string | null
  schedule_type: string
  schedule_value: string | null
  job_config: string | null
  last_run: string | null
  next_run: string | null
}

export interface ScheduleUpdate {
  job_type?: string | null
  name?: string | null
  enabled?: boolean | null
  drive_id?: number | null
  drive_group?: string | null
  schedule_type?: string | null
  schedule_value?: string | null
  job_config?: string | null
}

export interface ScriptLogging {
  enabled: boolean
}

export interface SensitiveSettingRevealed {
  setting_key: string
  field: string | null
  instance_name: string | null
  value: string
}

export interface ServerSearchItem {
  media_type: string
  title: string
  year: number | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  plex_rating_key: string | null
  plex_instance: string
  library_name: string
  thumb_url: string | null
}

export interface ServerSearchResults {
  query: string
  count: number
  items: ServerSearchItem[]
  error?: string
}

export interface ServiceAccountUploaded {
  message: string
  path: string
}

export interface SetLocalArtworkFolderRequest {
  folder: string
}

export interface SetPasswordRequest {
  current_password?: string
  new_password: string
}

export interface SettingsSaved {
  message: string
  count: number
}

export interface SetupStatus {
  setup_complete: boolean
}

export interface StagedClaimUploadResult {
  posted: number
  messages: number
  idarr: number
  drive: string
  idarr_job: ClaimIdarrRun | null
  warnings: string[]
  did: string
  skipped: string[]
}

export interface StartIdarrRequest {
  dry_run?: boolean
  sync_target_index?: number | null
  source_filenames?: string[] | null
  sync_after_run?: boolean
}

export interface StartIdarrSyncRequest {
  personal_drive_id?: string | null
  source_dir?: string | null
  sync_target_index?: number | null
  mode?: string | null
}

export interface StartSyncRequest {
  drive_id: number
}

export interface Succeeded {
  success: true
}

export interface SyncFlowJobConfigInput {
  enabled?: boolean
  stop_on_error?: boolean
  posters?: boolean
  artwork?: boolean
}

export interface SyncFlowJobConfigOutput {
  enabled: boolean
  stop_on_error: boolean
  posters: boolean
  artwork: boolean
}

export interface TextLogoFont {
  id: string
  label: string
  source: 'config' | 'bundled'
}

export interface TextLogoFonts {
  fonts: TextLogoFont[]
}

export interface TextLogoPreview {
  png_base64: string
  width: number
  height: number
}

export interface TextLogoRequest {
  top?: string
  main: string
  suffix?: string
  top_tracking?: number | null
  top_scale?: number | null
  main_tracking?: number | null
  main_scale?: number | null
  top_font?: string | null
  main_font?: string | null
}

export interface TmdbAppleStorefront {
  storefront: string
  iso: string
  sold_in: string[]
}

export interface TmdbCandidate {
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
  title: string
  year: number | null
  poster_url: string | null
  overview: string
  popularity: number
  media_type: 'movie' | 'show' | 'collection' | 'person'
  match_reason: string
  auto_matched?: boolean
  source?: 'tvdb'
}

export interface TmdbImage {
  file_path: string
  width: number
  height: number
  language: string | null
  vote_average: number
  url_thumb: string
  url_full: string
  origin: string | null
}

export interface TmdbImagesResponse {
  posters: TmdbImage[]
  backdrops: TmdbImage[]
  logos: TmdbImage[]
  season_posters: number[] | null
}

export interface TmdbOverview {
  overview: string
  poster_url: string | null
  original_language: string | null
  anime: boolean
}

export interface TmdbSearchResult {
  tmdb_id: number
  media_type: 'movie' | 'tv' | 'collection'
  title: string
  year: string
  overview: string
  poster_url: string
  homepage: string
  imdb_id: string | null
  tvdb_id: number | null
  auto_matched: boolean
}

export interface TmdbSearchResults {
  candidates: TmdbCandidate[]
}

export interface TmdbSeasonInfo {
  season_number: number
  name: string
  episode_count: number
  air_date: string | null
  poster_url: string | null
  has_air_date: boolean | null
}

export interface TmdbTvDetails {
  season_count: number
  seasons: TmdbSeasonInfo[]
  series_type: string | null
  season_source: 'tmdb' | 'tvdb'
  tmdb_found: boolean
  tmdb_seasons: TmdbSeasonInfo[]
  tvdb_seasons: TmdbSeasonInfo[]
}

export interface ToolCatalog {
  groups: ToolGroup[]
}

export interface ToolGroup {
  id: 'plex' | 'jellyfin' | 'tofa' | 'sonarr' | 'radarr'
  label: string
  instances: string[]
  tools: ToolInfo[]
}

export interface ToolInfo {
  id: string
  label: string
  description: string
  job_type: string
  group: 'plex' | 'jellyfin' | 'tofa' | 'sonarr' | 'radarr'
  confirm: string | null
  destructive: boolean
  dry_run: boolean
  kinds: ('poster' | 'background' | 'logo' | 'squareart' | 'card')[]
  run_label: string
  per_instance: boolean
  instances: string[]
  available: boolean
  reason: string
  active_job: number | null
  profiles: ToolProfileSchema[]
  defaults: ImageKindSettings | ImageResetSettings | PlexImageResetSettings | ArrRenameSettings | ArrUpgradeSettings | null
}

export interface ToolProfileCreateRequest {
  name: string
  settings?: Record<string, unknown> | null
  instance?: string | null
}

export interface ToolProfileSchema {
  id: number
  name: string
  instance: string | null
  is_default: boolean
  settings: ImageKindSettings | ImageResetSettings | PlexImageResetSettings | ArrRenameSettings | ArrUpgradeSettings
}

export interface ToolProfileUpdateRequest {
  name?: string | null
  settings?: Record<string, unknown> | null
  is_default?: boolean | null
}

export interface ToolRunQueued {
  success: boolean
  job_id: number
  message: string
}

export interface ToolRunRequest {
  dry_run?: boolean
  confirm?: boolean
  profile_id?: number | null
  settings?: Record<string, unknown> | null
  instance?: string | null
  profiles?: Record<string, number> | null
}

export interface UnknownInstanceToken {
  count: number
  source: string
  last_seen: string
}

export interface UnmatchedAttention {
  reason: string
  folder: string
  message: string
}

export interface UnmatchedCount {
  total: number
  unmatched: number
  percent_complete: number
}

export interface UnmatchedCountWithAttention {
  total: number
  unmatched: number
  percent_complete: number
  attention?: number
}

export interface UnmatchedIgnoreEntry {
  media_type: 'movie' | 'show' | 'collection'
  title: string
  year: number | null
  tmdb_id: number | null
  tvdb_id: number | null
  imdb_id: string | null
}

export interface UnmatchedIgnoreItem {
  media_type: string
  title: string
  year?: number | null
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
}

export interface UnmatchedIgnoreList {
  items: UnmatchedIgnoreEntry[]
}

export interface UnmatchedLibraryCollections {
  total: number
  unmatched: number
  percent_complete: number
  library_type?: string
}

export interface UnmatchedLibraryCounts {
  movies?: UnmatchedCount
  shows?: UnmatchedCount
  collections?: UnmatchedLibraryCollections
  episodes?: UnmatchedCount
}

export interface UnmatchedMovieCount {
  total: number
  unmatched: number
  percent_complete: number
  released: number
  unreleased: number
  attention?: number
}

export interface UnmatchedResults {
  summary: UnmatchedSummary
  unmatched: UnmatchedTitles
  last_run: string | null
}

export interface UnmatchedShow {
  title: string
  year: number | null
  instance: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  thumb_url?: string | null
  available?: boolean | null
  source?: string | null
  added?: string | null
  release_date?: string | null
  attention?: UnmatchedAttention
  missing_seasons: number[]
  missing_main_poster: boolean
  missing_episodes?: string[]
  episode_count?: number
}

export interface UnmatchedShowCount {
  total: number
  unmatched: number
  percent_complete: number
  continuing: number
  upcoming: number
  attention?: number
}

export interface UnmatchedSummary {
  movies: UnmatchedMovieCount
  shows: UnmatchedShowCount
  seasons: UnmatchedCount
  collections: UnmatchedCountWithAttention
  grand_total: UnmatchedCountWithAttention
  by_library: Record<string, UnmatchedLibraryCounts>
  episodes?: UnmatchedCount
}

export interface UnmatchedTitle {
  title: string
  year: number | null
  instance: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  thumb_url?: string | null
  available?: boolean | null
  source?: string | null
  added?: string | null
  release_date?: string | null
  attention?: UnmatchedAttention
}

export interface UnmatchedTitles {
  movies: UnmatchedTitle[]
  shows: UnmatchedShow[]
  collections: UnmatchedTitle[]
}

export interface UnmatchedTmdbSearchRequest {
  title: string
  year?: number | null
  type: string
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  tvdb_fallback?: boolean
}

export interface UploadCacheCleared {
  entries_count: number
  total_library_refs: number
  total_edition_refs: number
  entries: RecentUploadCacheEntry[]
  success: true
  removed: number
  cleared_file_path: string | null
}

export interface UploadCacheEntry {
  file_path: string
  uploaded_to_libraries: string[]
  uploaded_to_library_keys: string[]
  uploaded_editions: string[]
  uploaded_media_types: string[]
  server_libraries?: string[]
}

export interface UploadCachePage {
  query: string
  total: number
  offset: number
  limit: number
  has_more: boolean
  entries: UploadCacheEntry[]
}

export interface UploadCacheSummary {
  entries_count: number
  total_library_refs: number
  total_edition_refs: number
  entries: RecentUploadCacheEntry[]
}

export interface UploadLibraryOverride {
  enabled: boolean
  configs: SavedLibraryConfig[]
  global_configs: SavedLibraryConfig[]
}

export interface UploadLibraryOverrideSaved {
  enabled: boolean
  configs: SavedLibraryConfig[]
  global_configs: SavedLibraryConfig[]
  success: true
}

export interface VerifyPasswordRequest {
  password: string
}

export interface VerifyResult {
  valid: boolean
}

export interface WebhookDedupeCleared {
  success: true
  removed: number
  remaining: number
  window_seconds: number
  cleared_all: boolean
}

export interface WebhookDedupeEntries {
  query: string
  media_type: 'movie' | 'show' | null
  count: number
  total: number
  window_seconds: number
  items: WebhookDedupeEntry[]
}

export interface WebhookDedupeEntry {
  instance: string | null
  source: string
  event_type: string
  media_type: string
  media_id: string | null
  title: string
  year: number | null
  season_number: number | null
  dedupe_key: string
  last_seen_at: string
}

export interface WebhookStats {
  received: number
  queued: number
  duplicates: number
  joined: number
  skipped_test: number
  skipped_ignored: number
  skipped_cached: number
  skipped_no_asset: number
  rejected_disabled: number
  parse_errors: number
  internal_errors: number
  last_event_at: string | null
  last_queued_at: string | null
  last_error: string | null
  unknown_instance_tokens: Record<string, UnknownInstanceToken>
}

export interface WebhookStatsReset {
  received: number
  queued: number
  duplicates: number
  joined: number
  skipped_test: number
  skipped_ignored: number
  skipped_cached: number
  skipped_no_asset: number
  rejected_disabled: number
  parse_errors: number
  internal_errors: number
  last_event_at: string | null
  last_queued_at: string | null
  last_error: string | null
  unknown_instance_tokens: Record<string, UnknownInstanceToken>
  success: true
}

export interface WebhookToken {
  token: string
  password_set: boolean
}

export interface WebhookTokenReplaced {
  token: string
  password_set: boolean
  success: true
}

export interface WebhookUploadSettings {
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

export interface WebhookUploadSettingsSaved {
  enabled: boolean
  remove_overlay_label: boolean
  artwork: boolean
  cards: boolean
  rename_then_upload: boolean
  adopt_existing_processed: boolean
  retry_attempts: number
  retry_delay_seconds: number
  upload_delay_ms: number
  success: true
}

export interface WorkflowCreateRequest {
  name: string
  config?: FlowConfigInput | null
}

export interface WorkflowResponse {
  id: number
  name: string
  is_default: boolean
  config: FlowConfigOutput
}

export interface WorkflowUpdateRequest {
  name?: string | null
  config?: FlowConfigInput | null
  is_default?: boolean | null
}

// Every typed route: what it takes and what it answers
export interface ApiRoutes {
  'GET /api/artwork-drives/': { response: ArtworkDriveSchema[] }
  'POST /api/artwork-drives/custom': { body: CustomArtworkDriveRequest; response: ArtworkDriveSchema }
  'GET /api/artwork-drives/priority': { response: ArtworkDrivePriority }
  'POST /api/artwork-drives/priority': { body: ArtworkDrivePriorityRequest; response: Succeeded }
  'POST /api/artwork-drives/reload': { response: ArtworkDrivesReloaded | ArtworkDrivesReloadFailed }
  'POST /api/artwork-drives/sync-all': { response: ArtworkSyncStarted }
  'PATCH /api/artwork-drives/{drive_id}': { path: { drive_id: number }; body: ArtworkDriveUpdateRequest; response: ArtworkDriveSchema }
  'DELETE /api/artwork-drives/{drive_id}': { path: { drive_id: number }; query?: { delete_files?: boolean; confirm?: boolean }; response: ArtworkDriveDeleted }
  'POST /api/artwork-drives/{drive_id}/subscribe': { path: { drive_id: number }; query?: { add_to_priority?: boolean }; body?: ArtworkSubscribeRequest | null; response: ArtworkDriveSubscribed }
  'POST /api/artwork-drives/{drive_id}/sync': { path: { drive_id: number }; response: ArtworkSyncStarted }
  'POST /api/artwork-drives/{drive_id}/unsubscribe': { path: { drive_id: number }; response: ArtworkDriveUnsubscribed }
  'POST /api/artwork-finder/add': { body: AddArtworkRequest; response: ArtworkAdded }
  'POST /api/artwork-finder/add-card': { body: AddEpisodeCardRequest; response: ArtworkAdded }
  'POST /api/artwork-finder/add-local': { body: AddLocalArtworkRequest; response: ArtworkAdded }
  'POST /api/artwork-finder/batch-pull': { body: ArtworkPullRequest; response: ArtworkPullQueued }
  'GET /api/artwork-finder/candidates': { query: { tmdb_id: number; media_type: string; title: string; year?: number | null; tvdb_id?: number | null; imdb_id?: string | null; types?: string; evaluate_white?: boolean; source?: string; language?: string }; response: ArtworkCandidates }
  'POST /api/artwork-finder/crop-square': { body: CropSquareArtRequest; response: ArtworkAdded }
  'GET /api/artwork-finder/episodes': { query: { season: number; title: string; tmdb_id?: number | null; year?: number | null; tvdb_id?: number | null; imdb_id?: string | null; sync_target_index?: number | null; source?: string }; response: EpisodeStills }
  'GET /api/artwork-finder/local-folder': { response: LocalArtworkFolder }
  'PUT /api/artwork-finder/local-folder': { body: SetLocalArtworkFolderRequest; response: LocalArtworkFolder }
  'GET /api/artwork-finder/scope-items': { query: { sync_target_index: number; source?: string; item_scope_index?: number | null }; response: ArtworkScopeItems }
  'POST /api/artwork-finder/text-logo': { body: AddTextLogoRequest; response: ArtworkAdded }
  'GET /api/artwork-finder/text-logo/fonts': { response: TextLogoFonts }
  'POST /api/artwork-finder/text-logo/preview': { body: TextLogoRequest; response: TextLogoPreview }
  'POST /api/auth/clear': { body: ClearPasswordRequest; response: AuthActionResult }
  'POST /api/auth/set': { body: SetPasswordRequest; response: AuthActionResult }
  'GET /api/auth/status': { response: AuthStatus }
  'POST /api/auth/verify': { body: VerifyPasswordRequest; response: VerifyResult }
  'POST /api/backup/': { query?: { confirm?: boolean }; form: { file: File }; response: BackupRestored }
  'POST /api/backup/save': { response: BackupSaved }
  'POST /api/community/cache/clear': { response: CommunityCacheCleared }
  'POST /api/community/identity': { body: DiscordIdentityPayload; response: DiscordIdentityStored }
  'GET /api/community/lists/owners': { query?: { status?: string | null; media_type?: string | null }; response: CommunityListOwners }
  'POST /api/community/requests': { body: PosterRequestPayload; response: CommunityRequestSubmitted }
  'GET /api/community/requests/count': { response: CommunityRequestCount }
  'GET /api/community/requests/fulfilled-styles': { query: { media_type: string; tmdb_id?: number | null; season_number?: number | null; title?: string | null }; response: FulfilledRequestStyles }
  'GET /api/community/requests/my-counts': { query?: { discord_id?: string }; response: MyCommunityRequestCounts }
  'POST /api/database/cleanup/execute': { query?: { confirm?: boolean }; response: CleanupDone }
  'GET /api/database/cleanup/preview': { query?: { full?: boolean }; response: CleanupPreview }
  'GET /api/drives/': { response: DriveSchema[] }
  'POST /api/drives/custom': { body: CustomDriveRequest; response: DriveSchema }
  'GET /api/drives/new': { response: NewDrives }
  'POST /api/drives/new/dismiss': { response: Succeeded }
  'POST /api/drives/new/seen': { response: Succeeded }
  'POST /api/drives/reload': { response: DrivesReloaded | DrivesReloadFailed }
  'PATCH /api/drives/{drive_id}': { path: { drive_id: number }; body: DriveUpdateRequest; response: DriveSchema }
  'DELETE /api/drives/{drive_id}': { path: { drive_id: number }; query?: { delete_files?: boolean; confirm?: boolean }; response: DriveDeleted }
  'POST /api/drives/{drive_id}/subscribe': { path: { drive_id: number }; query?: { add_to_priority?: boolean }; response: DriveSubscribed }
  'POST /api/drives/{drive_id}/unsubscribe': { path: { drive_id: number }; query?: { delete_files?: boolean }; response: DriveUnsubscribed }
  'GET /api/idarr/': { response: IdarrConfig }
  'POST /api/idarr/': { body: MakerIdarrConfig; response: Succeeded }
  'POST /api/idarr/cache/maintenance': { body: IdarrCacheMaintenanceRequest; response: IdarrCacheCleaned }
  'GET /api/idarr/cache/stats': { query: { sync_target_index: number }; response: IdarrCacheStats }
  'GET /api/idarr/ignored-titles': { query: { sync_target_index: number }; response: IdarrIgnoredTitles }
  'POST /api/idarr/ignored-titles/add': { body: IdarrIgnoredTitleRequest; response: IdarrIgnoredTitleAdded }
  'POST /api/idarr/ignored-titles/import': { body: IdarrIgnoredTitlesBulkRequest; response: IdarrIgnoredTitlesImported }
  'POST /api/idarr/ignored-titles/remove': { body: IdarrIgnoredTitleRequest; response: IdarrIgnoredTitleRemoved }
  'POST /api/idarr/ignored-titles/replace': { body: IdarrIgnoredTitlesBulkRequest; response: IdarrIgnoredTitlesReplaced }
  'GET /api/idarr/last-run': { query: { sync_target_index: number }; response: IdarrLastRun }
  'GET /api/idarr/pending-matches': { query: { sync_target_index: number; limit?: number | null; offset?: number }; response: IdarrPendingMatches }
  'POST /api/idarr/pending-matches/candidates': { body: IdarrPendingCandidatesRequest; response: IdarrPendingCandidates }
  'POST /api/idarr/pending-matches/clear-all': { query: { sync_target_index: number }; response: IdarrPendingCleared }
  'GET /api/idarr/pending-matches/count': { response: IdarrPendingCount }
  'POST /api/idarr/pending-matches/ignore-and-upload': { body: IdarrPendingIgnoreUploadRequest; response: IdarrPendingIgnored }
  'POST /api/idarr/pending-matches/resolve': { body: IdarrPendingResolveRequest; response: IdarrPendingResolved }
  'POST /api/idarr/revert-latest': { body: IdarrRevertRequest; response: IdarrRunReverted }
  'GET /api/idarr/run-result/{job_id}': { path: { job_id: number }; response: IdarrRunResult }
  'POST /api/idarr/source-file/archive': { body: ArchiveIdarrSourceFileRequest; response: IdarrSourceFileArchived }
  'POST /api/idarr/upload': { form: { sync_target_index: number; files: File[] }; response: IdarrUploadsStored }
  'GET /api/job-logs/': { response: JobLogs }
  'GET /api/job-logs/{job_type}/{filename}': { path: { job_type: string; filename: string }; response: JobLogContent }
  'GET /api/jobs/': { response: JobSchema[] }
  'POST /api/jobs/idarr': { body: StartIdarrRequest; response: JobSchema }
  'POST /api/jobs/idarr-sync': { body: StartIdarrSyncRequest; response: JobSchema }
  'POST /api/jobs/sync': { body: StartSyncRequest; response: JobSchema }
  'POST /api/jobs/sync-all': { response: JobSchema }
  'GET /api/jobs/{job_id}': { path: { job_id: number }; response: JobSchema }
  'POST /api/jobs/{job_id}/cancel': { path: { job_id: number }; response: JobSchema }
  'GET /api/logs/': { query?: { lines?: number; level?: string | null }; response: LogEntry[] }
  'POST /api/logs/clear': { query?: { confirm?: boolean }; response: LogsCleared }
  'GET /api/logs/debug-status': { response: DebugStatus }
  'POST /api/logs/debug-toggle': { query: { enable: boolean }; response: DebugToggled }
  'GET /api/logs/history': { query: { end: number }; response: LogHistoryPage }
  'GET /api/logs/search': { query: { q: string; limit?: number }; response: LogSearchResult }
  'GET /api/maker-tools/apple/images': { query: { media_type: string; title: string; year?: number; tmdb_id?: number; language?: string }; response: TmdbImagesResponse }
  'GET /api/maker-tools/apple/season-images': { query: { title: string; season_number: number; year?: number; tmdb_id?: number; language?: string }; response: TmdbImagesResponse }
  'POST /api/maker-tools/artwork-exports': { body: SaveGalleryArtworkRequest; response: GalleryArtworkSaved }
  'GET /api/maker-tools/artwork-exports/{subtype}/{filename}': { path: { subtype: string; filename: string }; response: ArtworkExportExists }
  'PUT /api/maker-tools/background-exports/{filename}': { path: { filename: string }; file: Blob; response: ExportSaved }
  'GET /api/maker-tools/community/claim': { query: { name: string; kind?: string | null }; response: ClaimMatch | ClaimSeveral | ClaimDone | ClaimNone }
  'GET /api/maker-tools/community/upload': { query: { name: string }; response: ClaimMatchPicked | ClaimMatch | ClaimSeveral | ClaimDone | ClaimNone }
  'POST /api/maker-tools/community/{where}/{row_id}/posters': { path: { where: string; row_id: string }; response: StagedClaimUploadResult }
  'PUT /api/maker-tools/community/{where}/{row_id}/posters/{filename}': { path: { where: string; row_id: string; filename: string }; file: Blob; response: PostersStaged }
  'POST /api/maker-tools/community/{where}/{row_id}/upload': { path: { where: string; row_id: string }; body?: ClaimUploadRequest | null; response: ClaimUploadResult }
  'POST /api/maker-tools/community/{where}/{row_id}/upload-files': { path: { where: string; row_id: string }; form: { files: File[]; action?: string | null; drive?: string | null; token?: string | null; batch?: string | null; part?: number | null; of?: number | null }; response: ClaimUploadResult }
  'GET /api/maker-tools/fanart/images': { query: { media_type: string; tmdb_id?: number; tvdb_id?: number; imdb_id?: string; language?: string }; response: TmdbImagesResponse }
  'GET /api/maker-tools/fanart/season-images': { query: { tvdb_id: number; season_number: number; language?: string }; response: TmdbImagesResponse }
  'POST /api/maker-tools/gemini-image': { body: GeminiImageRequest; response: GeminiImageResponse }
  'POST /api/maker-tools/gemini-image/keep': { body: GeminiKeepRequest; response: KeptGeminiImage }
  'GET /api/maker-tools/gemini-image/kept': { query?: { title?: string; tmdb_id?: number | null; tvdb_id?: number | null }; response: KeptGeminiImage[] }
  'DELETE /api/maker-tools/gemini-image/kept': { query: { ref: string }; response: GeminiImageDeleted }
  'GET /api/maker-tools/gemini-image/prompts': { response: GeminiPrompts }
  'PUT /api/maker-tools/image-exports/{filename}': { path: { filename: string }; query?: { style?: string }; file: Blob; response: ExportSaved }
  'PUT /api/maker-tools/logo-exports/{filename}': { path: { filename: string }; file: Blob; response: ExportSaved }
  'POST /api/maker-tools/monitor/alert': { body: MonitorAlertRequest; response: MonitorAlert }
  'GET /api/maker-tools/monitor/config': { response: MakerMonitorConfigOutput }
  'POST /api/maker-tools/monitor/config': { body: MakerMonitorConfigInput; response: MakerMonitorConfigOutput }
  'GET /api/maker-tools/monitor/last-result': { response: MonitorResultWithAlerts | null }
  'GET /api/maker-tools/monitor/needed-count': { response: MonitorNeededCount }
  'POST /api/maker-tools/monitor/run': { body: MakerMonitorRunRequest; response: MakerMonitorRunQueuedResponse }
  'GET /api/maker-tools/photoshop-queue': { query?: { client?: string }; response: PhotoshopQueue }
  'POST /api/maker-tools/photoshop-queue': { body: PhotoshopQueueRequest; response: PhotoshopQueued }
  'GET /api/maker-tools/poster-exports': { query?: { tmdb_id?: number | null; tvdb_id?: number | null; title?: string; year?: number | null; media_type?: string; season_number?: number | null; notes?: string }; response: PosterExportList }
  'PUT /api/maker-tools/poster-exports/{filename}': { path: { filename: string }; file: Blob; response: ExportSaved }
  'PUT /api/maker-tools/psd-exports/{filename}': { path: { filename: string }; query?: { style?: string }; file: Blob; response: ExportSaved }
  'GET /api/maker-tools/reminders': { response: ReminderOut[] }
  'POST /api/maker-tools/reminders': { body: ReminderInput; response: ReminderOut }
  'PUT /api/maker-tools/reminders/{reminder_id}': { path: { reminder_id: number }; body: ReminderNoteInput; response: ReminderOut }
  'DELETE /api/maker-tools/reminders/{reminder_id}': { path: { reminder_id: number }; response: Succeeded }
  'PUT /api/maker-tools/squareart-exports/{filename}': { path: { filename: string }; file: Blob; response: ExportSaved }
  'GET /api/maker-tools/tmdb/apple-storefront': { query: { tmdb_id: number; media_type: string }; response: TmdbAppleStorefront }
  'GET /api/maker-tools/tmdb/collection-movies': { query: { tmdb_id: number }; response: TmdbSearchResult[] }
  'GET /api/maker-tools/tmdb/images': { query: { tmdb_id: number; media_type: string; language?: string }; response: TmdbImagesResponse }
  'GET /api/maker-tools/tmdb/overview': { query: { tmdb_id: number; media_type: string }; response: TmdbOverview }
  'POST /api/maker-tools/tmdb/poster-check': { body: PosterCheckRequest; response: Record<string, PosterStyleEntry[]> }
  'GET /api/maker-tools/tmdb/search': { query: { q: string; type?: string; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null }; response: TmdbSearchResult[] }
  'GET /api/maker-tools/tmdb/season-images': { query: { tmdb_id: number; season_number: number; language?: string }; response: TmdbImagesResponse }
  'GET /api/maker-tools/tv-details': { query?: { tmdb_id?: number; tvdb_id?: number }; response: TmdbTvDetails }
  'GET /api/maker-tools/tvdb/images': { query: { media_type: string; tvdb_id?: number; imdb_id?: string; language?: string }; response: TmdbImagesResponse }
  'GET /api/maker-tools/tvdb/season-images': { query: { tvdb_id: number; season_number: number; language?: string }; response: TmdbImagesResponse }
  'POST /api/overlays/badges': { form: { file: File }; response: CustomBadgeStored }
  'GET /api/overlays/config': { response: OverlaysSettings }
  'POST /api/overlays/config': { body: Record<string, unknown>; response: OverlaysConfigSaved }
  'GET /api/overlays/export/options': { response: OverlayExportOptions }
  'GET /api/overlays/fonts': { response: OverlayFonts }
  'GET /api/overlays/images/{type_key}': { path: { type_key: string }; query?: { set?: string | null }; response: OverlayImageList }
  'POST /api/overlays/images/{type_key}/{key}': { path: { type_key: string; key: string }; query?: { set?: string | null }; form: { file: File }; response: OverlayImageStored }
  'DELETE /api/overlays/images/{type_key}/{key}': { path: { type_key: string; key: string }; query?: { set?: string | null }; response: OverlayImageRemoved }
  'POST /api/overlays/import': { form: { file: File; overlays?: string; images?: string }; response: OverlaysImported }
  'POST /api/overlays/import/read': { form: { file: File }; response: OverlayImportContents }
  'GET /api/overlays/rule-values/{field}': { path: { field: string }; query?: { libraries?: string | null; q?: string | null }; response: OverlayRuleValues }
  'POST /api/overlays/run': { body?: OverlayRunRequest | null; response: OverlaysRunQueued }
  'GET /api/overlays/types': { response: OverlayTypes }
  'GET /api/posterflow/artwork-unmatched-stats': { response: ArtworkUnmatchedResults }
  'POST /api/posterflow/asset-rename': { body: AssetRenameRequest; response: AssetRenameStarted }
  'GET /api/posterflow/asset-upload/library-override': { response: UploadLibraryOverride }
  'POST /api/posterflow/asset-upload/library-override': { body: PlexLibraryOverrideSettingsRequest; response: UploadLibraryOverrideSaved }
  'GET /api/posterflow/asset-upload/manual-settings': { response: ManualUploadSettings }
  'POST /api/posterflow/asset-upload/manual-settings': { body: PlexManualSettingsRequest; response: ManualUploadSettingsSaved }
  'GET /api/posterflow/asset-upload/plex-search': { query: { q: string; media_type?: string | null; limit?: number }; response: ServerSearchResults }
  'POST /api/posterflow/asset-upload/run': { body?: AssetUploadRunRequest | null; response: JobStarted }
  'POST /api/posterflow/asset-upload/run-single': { body: AssetUploadSingleManualRequest; response: JobStarted }
  'GET /api/posterflow/asset-upload/upload-cache': { response: UploadCacheSummary }
  'POST /api/posterflow/asset-upload/upload-cache/clear': { body?: AssetUploadCacheClearRequest | null; response: UploadCacheCleared }
  'GET /api/posterflow/asset-upload/upload-cache/entries': { query?: { q?: string; limit?: number; offset?: number }; response: UploadCachePage }
  'POST /api/posterflow/asset-upload/webhook-dedupe/clear': { body?: PlexWebhookDedupeClearRequest | null; response: WebhookDedupeCleared }
  'GET /api/posterflow/asset-upload/webhook-dedupe/entries': { query?: { q?: string; media_type?: string | null; limit?: number }; response: WebhookDedupeEntries }
  'GET /api/posterflow/asset-upload/webhook-settings': { response: WebhookUploadSettings }
  'POST /api/posterflow/asset-upload/webhook-settings': { body: PlexWebhookSettingsRequest; response: WebhookUploadSettingsSaved }
  'GET /api/posterflow/asset-upload/webhook-stats': { response: WebhookStats }
  'POST /api/posterflow/asset-upload/webhook-stats/reset': { response: WebhookStatsReset }
  'GET /api/posterflow/asset-upload/webhook-token': { response: WebhookToken }
  'POST /api/posterflow/asset-upload/webhook-token/regenerate': { response: WebhookTokenReplaced }
  'GET /api/posterflow/border-replacer/overlays': { response: BorderOverlays }
  'POST /api/posterflow/border-replacer/overlays/upload': { form: { file: File }; response: BorderOverlayUploaded }
  'DELETE /api/posterflow/border-replacer/overlays/{name}': { path: { name: string }; response: BorderOverlayDeleted }
  'POST /api/posterflow/border-replacer/run': { body?: BorderReplacerRunRequest | null; response: JobStarted }
  'GET /api/posterflow/config': { response: RenamerConfig }
  'POST /api/posterflow/config': { body: RenamerConfigRequest; response: Succeeded }
  'POST /api/posterflow/detect-unmatched': { response: JobStarted }
  'POST /api/posterflow/flow/run': { body?: FlowRunRequest | null; response: JobStarted }
  'GET /api/posterflow/library-search': { query?: { q?: string; limit?: number; refresh?: boolean }; response: LibrarySearchResults }
  'GET /api/posterflow/manual-media': { response: ManualMediaList }
  'POST /api/posterflow/manual-media': { body: ManualMediaCreateRequest; response: ManualMediaAdded }
  'DELETE /api/posterflow/manual-media/{entry_id}': { path: { entry_id: number }; response: ManualMediaDeleted }
  'GET /api/posterflow/overrides': { response: SavedPosterOverride[] }
  'POST /api/posterflow/overrides': { body: PosterOverrideInput; response: SavedPosterOverride }
  'DELETE /api/posterflow/overrides/{override_id}': { path: { override_id: number }; response: Succeeded }
  'GET /api/posterflow/priority': { response: DrivePriority }
  'POST /api/posterflow/priority': { body: DrivePriority; response: Succeeded }
  'GET /api/posterflow/stats': { response: RenameStats }
  'GET /api/posterflow/stats/items': { response: RenameStatsItems }
  'GET /api/posterflow/unmatched-ignore-items': { response: UnmatchedIgnoreList }
  'POST /api/posterflow/unmatched-ignore-items': { body: UnmatchedIgnoreItem; response: UnmatchedIgnoreList }
  'POST /api/posterflow/unmatched-ignore-items/remove': { body: UnmatchedIgnoreItem; response: UnmatchedIgnoreList }
  'POST /api/posterflow/unmatched-match-report': { body: MatchReportRequest; response: JobStarted }
  'GET /api/posterflow/unmatched-match-report/{job_id}': { path: { job_id: number }; response: MatchReportStatus }
  'GET /api/posterflow/unmatched-stats': { response: UnmatchedResults }
  'POST /api/posterflow/unmatched-tmdb-search': { body: UnmatchedTmdbSearchRequest; response: TmdbSearchResults }
  'GET /api/posterflow/workflows': { response: WorkflowResponse[] }
  'POST /api/posterflow/workflows': { body: WorkflowCreateRequest; response: WorkflowResponse }
  'PUT /api/posterflow/workflows/{workflow_id}': { path: { workflow_id: number }; body: WorkflowUpdateRequest; response: WorkflowResponse }
  'DELETE /api/posterflow/workflows/{workflow_id}': { path: { workflow_id: number }; response: Succeeded }
  'GET /api/schedules/': { query?: { job_type?: string | null }; response: ScheduleResponse[] }
  'POST /api/schedules/': { body: ScheduleCreate; response: ScheduleResponse }
  'GET /api/schedules/{schedule_id}': { path: { schedule_id: number }; response: ScheduleResponse }
  'PUT /api/schedules/{schedule_id}': { path: { schedule_id: number }; body: ScheduleUpdate; response: ScheduleResponse }
  'DELETE /api/schedules/{schedule_id}': { path: { schedule_id: number }; response: ScheduleDeleted }
  'GET /api/scripts/available': { response: AvailableScripts }
  'GET /api/scripts/hooks': { response: HookSettings }
  'PUT /api/scripts/hooks': { body: HooksPayload; response: HooksSaved }
  'GET /api/scripts/logging': { response: ScriptLogging }
  'PUT /api/scripts/logging': { body: ScriptLogging; response: ScriptLogging }
  'GET /api/settings/': { response: Record<string, string> }
  'GET /api/settings/artwork-gdrive-storage': { response: DriveStorageFolder }
  'POST /api/settings/artwork-gdrive-storage': { body: GdriveStoragePathRequest; response: DriveStorageFolderSaved }
  'GET /api/settings/asset-upload-instance-map': { response: AssetUploadInstanceRouting }
  'POST /api/settings/asset-upload-instance-map': { body: AssetUploadInstanceRouting; response: AssetUploadInstanceRoutingSaved }
  'GET /api/settings/backup-storage': { response: BackupStorage }
  'POST /api/settings/backup-storage': { body: BackupStorageRequest; response: BackupStorageSaved }
  'POST /api/settings/bulk': { body: Record<string, string>; response: SettingsSaved }
  'GET /api/settings/gdrive-storage': { response: DriveStorageFolder }
  'POST /api/settings/gdrive-storage': { body: GdriveStoragePathRequest; response: DriveStorageFolderSaved }
  'GET /api/settings/notifications/apprise': { response: AppriseNotificationSettings }
  'POST /api/settings/notifications/apprise': { body: AppriseNotificationConfigRequest; response: NotificationSettingsSaved }
  'POST /api/settings/notifications/apprise/test': { body: AppriseNotificationConfigRequest; response: NotificationTestSent }
  'GET /api/settings/notifications/discord': { response: DiscordNotificationSettings }
  'POST /api/settings/notifications/discord': { body: DiscordNotificationConfigRequest; response: NotificationSettingsSaved }
  'POST /api/settings/notifications/discord/test': { body: DiscordNotificationConfigRequest; response: NotificationTestSent }
  'GET /api/settings/plex-libraries': { response: SavedLibraryConfigs }
  'POST /api/settings/plex-libraries': { body: SaveLibraryConfigRequest; response: LibraryConfigSaved }
  'POST /api/settings/reveal': { body: RevealSensitiveSettingRequest; response: SensitiveSettingRevealed }
  'POST /api/settings/service-account/upload': { form: { file: File }; response: ServiceAccountUploaded }
  'GET /api/settings/timezones': { response: string[] }
  'GET /api/setup/status': { response: SetupStatus }
  'GET /api/stats/': { response: DashboardStats }
  'GET /api/stats/artwork-search': { query: { q: string; types?: string | null; limit?: number }; response: ArtworkSearchResponse }
  'GET /api/stats/poster-daily-activity': { response: PosterActivityStats }
  'GET /api/stats/poster-search': { query: { q: string; limit?: number }; response: PosterSearchResponse }
  'GET /api/stats/recent-artwork': { query: { type: string; limit?: number }; response: RecentSyncedItems }
  'GET /api/stats/recent-posters': { query?: { limit?: number }; response: RecentSyncedItems }
  'POST /api/test/jellyfin': { body: PlexTestRequest; response: ConnectionTested }
  'POST /api/test/jellyfin/libraries': { body: PlexTestRequest; response: LibrariesFound }
  'POST /api/test/plex': { body: PlexTestRequest; response: ConnectionTested }
  'POST /api/test/plex/libraries': { body: PlexTestRequest; response: LibrariesFound }
  'POST /api/test/radarr': { body: ArrTestRequest; response: ConnectionTested }
  'POST /api/test/sonarr': { body: ArrTestRequest; response: ConnectionTested }
  'POST /api/test/tofa': { body: PlexTestRequest; response: ConnectionTested }
  'POST /api/test/tofa/libraries': { body: PlexTestRequest; response: LibrariesFound }
  'GET /api/tools': { response: ToolCatalog }
  'GET /api/tools/plex-metadata-paths': { response: PlexMetadataPaths }
  'PUT /api/tools/plex-metadata-paths': { body: PlexPathsRequest; response: PlexMetadataPathsSaved }
  'POST /api/tools/plex-metadata-paths/check': { body: PlexPathCheckRequest; response: PlexMetadataPathFound | PlexMetadataPathRefused }
  'GET /api/tools/{tool_id}/arr-options': { path: { tool_id: string }; query: { instance: string }; response: ArrFilterOptions }
  'POST /api/tools/{tool_id}/profiles': { path: { tool_id: string }; body: ToolProfileCreateRequest; response: ToolProfileSchema }
  'PUT /api/tools/{tool_id}/profiles/{profile_id}': { path: { tool_id: string; profile_id: number }; body: ToolProfileUpdateRequest; response: ToolProfileSchema }
  'DELETE /api/tools/{tool_id}/profiles/{profile_id}': { path: { tool_id: string; profile_id: number }; response: Succeeded }
  'POST /api/tools/{tool_id}/run': { path: { tool_id: string }; body?: ToolRunRequest | null; response: ToolRunQueued }
  'GET /api/tools/{tool_id}/tagged': { path: { tool_id: string }; query: { instance: string; tag: string }; response: ArrTaggedItems }
  'PUT /api/tools/{tool_id}/tagged': { path: { tool_id: string }; body: RenameTagRequest; response: ArrTagsChanged }
  'GET /api/tools/{tool_id}/titles': { path: { tool_id: string }; query: { instance: string }; response: ArrTitles }
}
