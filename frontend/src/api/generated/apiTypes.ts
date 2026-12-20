// Generated from the backend's models by backend/util/api_contract.py. Do not edit by hand.
// After changing a typed route, run from backend/:  python -m util.api_contract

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

export interface PosterStyleEntry {
  style: string
  seasons: number[]
}

export interface ReminderDeleted {
  success: boolean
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

export interface SetupStatus {
  setup_complete: boolean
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

// Every typed route: what it takes and what it answers
export interface ApiRoutes {
  'GET /api/jobs/': { response: JobSchema[] }
  'POST /api/jobs/idarr': { body: StartIdarrRequest; response: JobSchema }
  'POST /api/jobs/idarr-sync': { body: StartIdarrSyncRequest; response: JobSchema }
  'POST /api/jobs/sync': { body: StartSyncRequest; response: JobSchema }
  'POST /api/jobs/sync-all': { response: JobSchema }
  'GET /api/jobs/{job_id}': { path: { job_id: number }; response: JobSchema }
  'POST /api/jobs/{job_id}/cancel': { path: { job_id: number }; response: JobSchema }
  'GET /api/maker-tools/reminders': { response: ReminderOut[] }
  'POST /api/maker-tools/reminders': { body: ReminderInput; response: ReminderOut }
  'PUT /api/maker-tools/reminders/{reminder_id}': { path: { reminder_id: number }; body: ReminderNoteInput; response: ReminderOut }
  'DELETE /api/maker-tools/reminders/{reminder_id}': { path: { reminder_id: number }; response: ReminderDeleted }
  'GET /api/maker-tools/tmdb/collection-movies': { query: { tmdb_id: number }; response: TmdbSearchResult[] }
  'POST /api/maker-tools/tmdb/poster-check': { body: PosterCheckRequest; response: Record<string, PosterStyleEntry[]> }
  'GET /api/maker-tools/tmdb/search': { query: { q: string; type?: string; tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null }; response: TmdbSearchResult[] }
  'GET /api/schedules/': { query?: { job_type?: string | null }; response: ScheduleResponse[] }
  'POST /api/schedules/': { body: ScheduleCreate; response: ScheduleResponse }
  'GET /api/schedules/{schedule_id}': { path: { schedule_id: number }; response: ScheduleResponse }
  'PUT /api/schedules/{schedule_id}': { path: { schedule_id: number }; body: ScheduleUpdate; response: ScheduleResponse }
  'DELETE /api/schedules/{schedule_id}': { path: { schedule_id: number }; response: ScheduleDeleted }
  'GET /api/setup/status': { response: SetupStatus }
}
