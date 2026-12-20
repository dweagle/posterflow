import { describe, expect, it } from 'vitest'
import { cancelJob, getJob, getJobs, startIdarr, startIdarrSync, startSync, startSyncAll } from '../../src/api/jobs'
import { recordRequests } from './sentRequests'

const JOB = {
  id: 12,
  job_type: 'sync_all',
  target: 'All Drives',
  status: 'pending',
  progress: 0,
  message: 'Queued',
  error: null,
  started_at: '2026-12-20T06:30:00Z',
  completed_at: null,
}

const requests = recordRequests()

describe('what the job calls send', () => {
  it('asks for the jobs, or for one by its id', async () => {
    requests.answer = [JOB]
    expect(await getJobs()).toEqual([JOB])

    requests.answer = JOB
    expect(await getJob(12)).toEqual(JOB)

    expect(requests.sent).toEqual([
      { call: 'get /api/jobs/', body: undefined },
      { call: 'get /api/jobs/12', body: undefined },
    ])
  })

  it('asks a job to stop, with no body', async () => {
    requests.answer = JOB

    expect(await cancelJob(12)).toEqual(JOB)

    expect(requests.sent).toEqual([{ call: 'post /api/jobs/12/cancel', body: undefined }])
  })

  it('starts a sync of one drive or of all of them', async () => {
    requests.answer = JOB

    expect(await startSync(3)).toEqual(JOB)
    expect(await startSyncAll()).toEqual(JOB)

    expect(requests.sent).toEqual([
      { call: 'post /api/jobs/sync', body: { drive_id: 3 } },
      { call: 'post /api/jobs/sync-all', body: undefined },
    ])
  })

  it('starts an IDarr run with what was picked, and leaves out what was not', async () => {
    requests.answer = JOB

    expect(await startIdarr()).toEqual(JOB)
    await startIdarr(true, 2, ['A (2020).jpg'], true)
    await startIdarr(false, 0, [])

    expect(requests.sent).toEqual([
      { call: 'post /api/jobs/idarr', body: { dry_run: false, sync_after_run: false } },
      { call: 'post /api/jobs/idarr', body: { dry_run: true, sync_target_index: 2, source_filenames: ['A (2020).jpg'], sync_after_run: true } },
      { call: 'post /api/jobs/idarr', body: { dry_run: false, sync_target_index: 0, sync_after_run: false } },
    ])
  })

  it('starts an IDarr sync for a drive, a folder or a sync target', async () => {
    requests.answer = JOB

    expect(await startIdarrSync()).toEqual(JOB)
    await startIdarrSync('drive-id', { source_dir: '/posters', sync_target_index: 1 })

    expect(requests.sent).toEqual([
      { call: 'post /api/jobs/idarr-sync', body: {} },
      { call: 'post /api/jobs/idarr-sync', body: { personal_drive_id: 'drive-id', source_dir: '/posters', sync_target_index: 1 } },
    ])
  })
})
