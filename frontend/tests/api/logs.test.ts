import { describe, expect, it } from 'vitest'
import { clearLogs, getDebugStatus, getLogHistory, getLogs, searchLogs, toggleDebug } from '../../src/api/logs'
import { recordRequests } from './sentRequests'

const LINE = { timestamp: '26/02/15 10:00:00', level: 'INFO', message: '[ RENAMER ] Placed The Aviator (2004)' }

const requests = recordRequests()
const calls = () => requests.sent.map((sent) => sent.call)

describe('what the log calls send', () => {
  it('reads the newest lines, of one level when asked, an older page and a search of the whole file', async () => {
    requests.answer = [LINE]
    expect(await getLogs()).toEqual([LINE])
    await getLogs(1000, 'ERROR')
    await getLogs(50, '')

    requests.answer = { entries: [LINE], cursor: 0 }
    expect(await getLogHistory(4096)).toEqual({ entries: [LINE], cursor: 0 })

    requests.answer = { entries: [LINE], total: 1, truncated: false }
    expect(await searchLogs('The Aviator (2004) & more')).toEqual({ entries: [LINE], total: 1, truncated: false })

    expect(calls()).toEqual([
      'get /api/logs/?lines=100',
      'get /api/logs/?lines=1000&level=ERROR',
      'get /api/logs/?lines=50',
      'get /api/logs/history?end=4096',
      'get /api/logs/search?q=The+Aviator+%282004%29+%26+more',
    ])
  })

  it('reads and switches debug mode, and clears the log only with a yes', async () => {
    requests.answer = { debug_enabled: true }
    expect(await getDebugStatus()).toEqual({ debug_enabled: true })

    requests.answer = { debug_enabled: false, message: 'Debug mode disabled' }
    await toggleDebug(false)
    await toggleDebug(true)

    requests.answer = { message: 'Logs cleared successfully' }
    expect(await clearLogs()).toBeUndefined()

    expect(calls()).toEqual([
      'get /api/logs/debug-status',
      'post /api/logs/debug-toggle?enable=false',
      'post /api/logs/debug-toggle?enable=true',
      'post /api/logs/clear?confirm=true',
    ])
    expect(requests.sent.map((sent) => sent.body)).toEqual([undefined, undefined, undefined, undefined])
  })
})
