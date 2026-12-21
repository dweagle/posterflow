import type { DashboardStats, PosterActivityStats, RecentSyncedItem, RecentSyncedItems, ScheduleCreate, ScheduleResponse, ScheduleUpdate } from './generated/apiTypes'
import { api } from './typedApi'
import type { ArtworkUnmatchedScope } from './artwork_unmatched'

// Stats functions
export type Stats = DashboardStats

export const getStats = async (): Promise<Stats> => {
  return api('GET /api/stats/')
}

// A recently synced poster or artwork file
export type RecentSyncedPoster = RecentSyncedItem
export type RecentSyncedPosterResponse = RecentSyncedItems

export const getRecentSyncedPosters = async (limit: number = 100): Promise<RecentSyncedPosterResponse> => {
  return api('GET /api/stats/recent-posters', { query: { limit } })
}

export const getRecentSyncedArtwork = async (artworkType: ArtworkUnmatchedScope, limit: number = 100): Promise<RecentSyncedPosterResponse> => {
  return api('GET /api/stats/recent-artwork', { query: { type: artworkType, limit } })
}

export type { PosterActivityStats }

export const getPosterActivityStats = async (): Promise<PosterActivityStats> => {
  return api('GET /api/stats/poster-daily-activity')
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
