// Generated from the backend's models by backend/util/api_contract.py. Do not edit by hand.
// After changing a typed route, run from backend/:  python -m util.api_contract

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

// Every typed route: what it takes and what it answers
export interface ApiRoutes {
  'GET /api/maker-tools/reminders': { response: ReminderOut[] }
  'POST /api/maker-tools/reminders': { body: ReminderInput; response: ReminderOut }
  'PUT /api/maker-tools/reminders/{reminder_id}': { path: { reminder_id: number }; body: ReminderNoteInput; response: ReminderOut }
  'DELETE /api/maker-tools/reminders/{reminder_id}': { path: { reminder_id: number }; response: ReminderDeleted }
}
