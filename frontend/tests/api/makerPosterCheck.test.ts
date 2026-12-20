import { describe, expect, it } from 'vitest'
import { checkTmdbPosterAvailability } from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the poster check call sends', () => {
  it('sends every title as the card gave it, an id it lacks as null, and hands back what was found', async () => {
    const found = { 'tmdb-348': [{ style: 'CL2K', seasons: [] }], 'tvdb-78435': [{ style: 'Custom', seasons: [0, 1] }] }
    requests.answer = found
    const items = [
      { tmdb_id: 348, tvdb_id: null, title: 'Alien', year: '1979', media_type: 'movie' },
      { key: 'tvdb-78435', tmdb_id: null, tvdb_id: 78435, title: 'Popeye the Sailor', year: '', media_type: 'tv' },
    ]

    expect(await checkTmdbPosterAvailability(items)).toEqual(found)

    expect(requests.sent).toEqual([{ call: 'post /api/maker-tools/tmdb/poster-check', body: { items } }])
  })
})
