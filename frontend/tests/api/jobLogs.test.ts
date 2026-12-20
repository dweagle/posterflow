import { describe, expect, it } from 'vitest'
import { getJobLogContent, getJobLogs } from '../../src/api/jobs'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the job log calls send', () => {
  it('asks for the list of log files, and for one log by its type and file name', async () => {
    const list = { workflow: [{ name: 'workflow.log', path: 'workflow/workflow.log', size: 12, modified: 1766243109.5, job_id: 42, started_at: '12/20 14:05' }] }
    requests.answer = list
    expect(await getJobLogs()).toEqual(list)

    const log = { content: 'a line\n', filename: 'workflow.1.log' }
    requests.answer = log
    expect(await getJobLogContent('workflow', 'workflow.1.log')).toEqual(log)

    expect(requests.sent).toEqual([
      { call: 'get /api/job-logs/', body: undefined },
      { call: 'get /api/job-logs/workflow/workflow.1.log', body: undefined },
    ])
  })
})
