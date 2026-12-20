import { describe, expect, it } from 'vitest'
import { createSchedule, deleteSchedule, getSchedules, updateSchedule } from '../../src/api/schedules'
import { recordRequests } from './sentRequests'

const SAVED = {
  id: 7,
  job_type: 'sync',
  name: 'Nightly sync',
  enabled: true,
  drive_id: null,
  drive_group: 'CL2K',
  schedule_type: 'daily',
  schedule_value: '03:00',
  job_config: null,
  last_run: null,
  next_run: '2026-12-21T03:00:00',
}

const requests = recordRequests()

describe('what the schedule calls send', () => {
  it('asks for every schedule, or for one job type', async () => {
    requests.answer = [SAVED]

    expect(await getSchedules()).toEqual([SAVED])
    expect(await getSchedules('sync')).toEqual([SAVED])

    expect(requests.sent).toEqual([
      { call: 'get /api/schedules/', body: undefined },
      { call: 'get /api/schedules/?job_type=sync', body: undefined },
    ])
  })

  it('posts a new schedule as it stands in the editor', async () => {
    requests.answer = SAVED
    const draft = { ...SAVED, id: -1 }

    expect(await createSchedule(draft)).toEqual(SAVED)

    expect(requests.sent).toEqual([{ call: 'post /api/schedules/', body: draft }])
  })

  it('puts a change to the schedule with that id', async () => {
    requests.answer = SAVED
    const changed = { ...SAVED, enabled: false }

    expect(await updateSchedule(7, changed)).toEqual(SAVED)

    expect(requests.sent).toEqual([{ call: 'put /api/schedules/7', body: changed }])
  })

  it('deletes the schedule with that id and hands nothing back', async () => {
    requests.answer = { message: 'Schedule deleted successfully' }

    expect(await deleteSchedule(7)).toBeUndefined()

    expect(requests.sent).toEqual([{ call: 'delete /api/schedules/7', body: undefined }])
  })
})
