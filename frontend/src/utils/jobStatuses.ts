// The statuses a job goes through. A backend test keeps this equal to the backend list.
export const JOB_STATUSES = ['pending', 'running', 'completed', 'failed', 'cancelled'] as const
export type JobStatus = (typeof JOB_STATUSES)[number]
// A job that is queued or at work
export const ACTIVE_JOB_STATUSES = ['running', 'pending'] as const
// A job that is over, however it went
export const ENDED_JOB_STATUSES = ['completed', 'failed', 'cancelled'] as const

const among = (statuses: readonly string[], status: string | null | undefined) => status != null && statuses.includes(status)
export const jobIsActive = (status: string | null | undefined): boolean => among(ACTIVE_JOB_STATUSES, status)
export const jobHasEnded = (status: string | null | undefined): boolean => among(ENDED_JOB_STATUSES, status)
