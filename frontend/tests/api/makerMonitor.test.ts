import { describe, expect, it } from 'vitest'
import {
  getMakerMonitorConfig,
  getMakerMonitorLastResult,
  getMakerMonitorNeededCount,
  runMakerMonitor,
  saveMakerMonitorConfig,
  setMakerMonitorAlert,
} from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const CONFIG = {
  tmdb_api_key: '',
  lookahead_days: 14,
  missing_retention_days: 2,
  drive_ids: [4, 2],
  enable_discovery: true,
  discovery_popularity: 1.5,
  discovery_vote_count: 10,
  discovery_max_results: 25,
  discovery_languages: ['en', 'ja'],
}

const requests = recordRequests()

describe('what the Maker Monitor calls send', () => {
  it('reads the settings, the last result and the count of posters still needed', async () => {
    requests.answer = CONFIG
    expect(await getMakerMonitorConfig()).toEqual(CONFIG)
    requests.answer = null
    expect(await getMakerMonitorLastResult()).toBeNull()
    requests.answer = { count: 3 }
    expect(await getMakerMonitorNeededCount()).toEqual({ count: 3 })

    expect(requests.sent).toEqual([
      { call: 'get /api/maker-tools/monitor/config', body: undefined },
      { call: 'get /api/maker-tools/monitor/last-result', body: undefined },
      { call: 'get /api/maker-tools/monitor/needed-count', body: undefined },
    ])
  })

  it('saves the settings whole and starts a run with them', async () => {
    requests.answer = CONFIG
    expect(await saveMakerMonitorConfig(CONFIG)).toEqual(CONFIG)
    requests.answer = { job_id: 7, message: 'queued' }
    expect(await runMakerMonitor({ config: CONFIG, save_config: true })).toEqual({ job_id: 7, message: 'queued' })

    expect(requests.sent).toEqual([
      { call: 'post /api/maker-tools/monitor/config', body: CONFIG },
      { call: 'post /api/maker-tools/monitor/run', body: { config: CONFIG, save_config: true } },
    ])
  })

  it("changes one premiere's alert, with the days only when it is held for later", async () => {
    const premiere = { library_name: 'My Drive', library_type: 'CL2K', tmdb_id: '20', season_number: 5 }
    const alert = { state: 'later', remind_on: '2026-07-13', remind_choices: [{ days: 7, on: '2026-07-13' }] }
    requests.answer = alert

    expect(await setMakerMonitorAlert({ ...premiere, action: 'later', remind_days: 7 })).toEqual(alert)
    await setMakerMonitorAlert({ ...premiere, action: 'dismiss', remind_days: undefined })

    expect(requests.sent).toEqual([
      { call: 'post /api/maker-tools/monitor/alert', body: { ...premiere, action: 'later', remind_days: 7 } },
      { call: 'post /api/maker-tools/monitor/alert', body: { ...premiere, action: 'dismiss' } },
    ])
  })
})
