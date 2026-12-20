import type { ScheduleCreate, ScheduleResponse, ScheduleUpdate } from './generated/apiTypes'
import { getData } from './http'
import { api } from './typedApi'
import type { ArtworkUnmatchedScope } from './artwork_unmatched'
import type { DriveStyleKey } from '../utils/posterStyles'

// Stats functions
export interface Stats {
  total_posters: number
  subscribed_posters: number
  posters_by_type: Record<DriveStyleKey, number>
  drives: {
    total: number
    subscribed: number
    synced: number
    by_type: Record<DriveStyleKey, number>
  }
  subscribed_drives_by_type: Record<DriveStyleKey, number>
}

export const getStats = async (): Promise<Stats> => {
  return getData('/api/stats/')
}

export interface RecentSyncedPoster {
  id: number
  file_name: string
  drive_id: string
  drive_name: string
  downloaded_at: string | null
  image_url: string
}

export interface RecentSyncedPosterResponse {
  items: RecentSyncedPoster[]
  count: number
}

export const getRecentSyncedPosters = async (limit: number = 100): Promise<RecentSyncedPosterResponse> => {
  return getData(`/api/stats/recent-posters?limit=${limit}`)
}

export const getRecentSyncedArtwork = async (artworkType: ArtworkUnmatchedScope, limit: number = 100): Promise<RecentSyncedPosterResponse> => {
  return getData(`/api/stats/recent-artwork?type=${artworkType}&limit=${limit}`)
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

export const getPosterActivityStats = async (): Promise<PosterActivityStats> => {
  return getData('/api/stats/poster-daily-activity')
}

// A saved schedule, as the backend answers it
export type Schedule = ScheduleResponse

export const getSchedules = async (jobType?: string): Promise<Schedule[]> => {
  return api('GET /api/schedules/', jobType ? { query: { job_type: jobType } } : undefined)
}

export const createSchedule = async (data: ScheduleCreate): Promise<Schedule> => {
  return api('POST /api/schedules/', { body: data })
}

export const updateSchedule = async (scheduleId: number, scheduleUpdate: ScheduleUpdate): Promise<Schedule> => {
  return api('PUT /api/schedules/{schedule_id}', { path: { schedule_id: scheduleId }, body: scheduleUpdate })
}

export const deleteSchedule = async (scheduleId: number): Promise<void> => {
  await api('DELETE /api/schedules/{schedule_id}', { path: { schedule_id: scheduleId } })
}
