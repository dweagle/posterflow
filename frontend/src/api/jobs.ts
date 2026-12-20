import type { JobSchema } from './generated/apiTypes'
import { downloadFile, getData } from './http'
import { openSocket } from './socket'
import { api } from './typedApi'

// A job, as the backend answers it
export type Job = JobSchema

// Jobs functions
export const getJobs = async (): Promise<Job[]> => {
  return api('GET /api/jobs/')
}

export const getJob = async (jobId: number): Promise<Job> => {
  return api('GET /api/jobs/{job_id}', { path: { job_id: jobId } })
}

// Request cancellation of a running or queued job. Queued jobs stop immediately;
// running jobs stop at their next checkpoint and finalize as 'cancelled'.
export const cancelJob = async (jobId: number): Promise<Job> => {
  return api('POST /api/jobs/{job_id}/cancel', { path: { job_id: jobId } })
}

export const startSync = async (driveId: number): Promise<Job> => {
  return api('POST /api/jobs/sync', { body: { drive_id: driveId } })
}

export const startSyncAll = async (): Promise<Job> => {
  return api('POST /api/jobs/sync-all')
}

export const startIdarr = async (
  dryRun: boolean = false,
  syncTargetIndex?: number,
  sourceFilenames?: string[],
  syncAfterRun: boolean = false,
): Promise<Job> => {
  return api('POST /api/jobs/idarr', {
    body: {
      dry_run: dryRun,
      sync_target_index: syncTargetIndex,
      source_filenames: Array.isArray(sourceFilenames) && sourceFilenames.length > 0 ? sourceFilenames : undefined,
      sync_after_run: syncAfterRun,
    },
  })
}

export const startIdarrSync = async (
  personalDriveId?: string,
  options?: { source_dir?: string; sync_target_index?: number }
): Promise<Job> => {
  return api('POST /api/jobs/idarr-sync', {
    body: {
      personal_drive_id: personalDriveId,
      source_dir: options?.source_dir,
      sync_target_index: options?.sync_target_index,
    },
  })
}

// Job Logs functions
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

export const getJobLogs = async (): Promise<JobLogs> => {
  return getData('/api/job-logs/')
}

export const getJobLogContent = async (jobType: string, filename: string): Promise<{ content: string; filename: string }> => {
  return getData(`/api/job-logs/${jobType}/${filename}`)
}

export const downloadJobLog = (jobType: string, filename: string): Promise<void> => {
  return downloadFile(`/api/job-logs/${jobType}/${filename}/download`, { name: filename })
}

export const connectJobLogLiveWS = (jobType: string): WebSocket => {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const wsUrl = `${protocol}//${window.location.hostname}:${window.location.port}/api/job-logs/${jobType}/live`
  return openSocket(wsUrl)
}
