import { describe, expect, it } from 'vitest'
import { searchArtwork, searchPosters } from '../../src/api/assetManager'
import { getPosterActivityStats, getRecentSyncedArtwork, getRecentSyncedPosters, getStats } from '../../src/api/schedules'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the dashboard calls send', () => {
  it('asks for the counts and the activity card with nothing else', async () => {
    requests.answer = { total_posters: 4 }
    expect(await getStats()).toEqual({ total_posters: 4 })
    requests.answer = { posters_matched_today: 7 }
    expect(await getPosterActivityStats()).toEqual({ posters_matched_today: 7 })

    expect(requests.sent).toEqual([
      { call: 'get /api/stats/', body: undefined },
      { call: 'get /api/stats/poster-daily-activity', body: undefined },
    ])
  })

  it('asks for the recent posters, 100 unless told otherwise', async () => {
    requests.answer = { items: [], count: 0 }
    expect(await getRecentSyncedPosters()).toEqual({ items: [], count: 0 })
    await getRecentSyncedPosters(5)

    expect(requests.sent).toEqual([
      { call: 'get /api/stats/recent-posters?limit=100', body: undefined },
      { call: 'get /api/stats/recent-posters?limit=5', body: undefined },
    ])
  })

  it('asks for the recent artwork of one type', async () => {
    requests.answer = { items: [], count: 0 }
    expect(await getRecentSyncedArtwork('logo')).toEqual({ items: [], count: 0 })
    await getRecentSyncedArtwork('squareart', 12)

    expect(requests.sent).toEqual([
      { call: 'get /api/stats/recent-artwork?type=logo&limit=100', body: undefined },
      { call: 'get /api/stats/recent-artwork?type=squareart&limit=12', body: undefined },
    ])
  })
})

describe('what the search calls send', () => {
  it('searches posters by the words typed, 200 unless told otherwise', async () => {
    requests.answer = { query: 'heat & co', count: 0, items: [] }
    expect(await searchPosters('heat & co')).toEqual({ query: 'heat & co', count: 0, items: [] })
    await searchPosters('heat', 20)

    expect(requests.sent).toEqual([
      { call: 'get /api/stats/poster-search?q=heat+%26+co&limit=200', body: undefined },
      { call: 'get /api/stats/poster-search?q=heat&limit=20', body: undefined },
    ])
  })

  it('searches artwork, naming the types only when some are picked', async () => {
    requests.answer = { query: 'heat', count: 0, items: [] }
    expect(await searchArtwork('heat')).toEqual({ query: 'heat', count: 0, items: [] })
    await searchArtwork('heat', ['logo', 'card'])
    await searchArtwork('heat', [], 20)

    expect(requests.sent).toEqual([
      { call: 'get /api/stats/artwork-search?q=heat&limit=200', body: undefined },
      { call: 'get /api/stats/artwork-search?q=heat&limit=200&types=logo%2Ccard', body: undefined },
      { call: 'get /api/stats/artwork-search?q=heat&limit=20', body: undefined },
    ])
  })
})
