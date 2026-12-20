import { describe, expect, it } from 'vitest'
import {
  getAppleImages,
  getAppleSeasonImages,
  getFanartImages,
  getFanartSeasonImages,
  getSeasonImages,
  getTmdbAppleStorefront,
  getTmdbImageProxyUrl,
  getTmdbImages,
  getTmdbOverview,
  getTvDetails,
  getTvdbImageProxyUrl,
  getTvdbImages,
  getTvdbSeasonImages,
} from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const GALLERY = { posters: [], backdrops: [], logos: [], season_posters: null }
const BASE = '/api/maker-tools'

const requests = recordRequests()
const calls = () => requests.sent.map((sent) => sent.call)

describe('what the image browser calls send', () => {
  it("asks TMDB for a title's images, a season's images, its description and its seasons", async () => {
    requests.answer = GALLERY
    expect(await getTmdbImages(1396, 'tv')).toEqual(GALLERY)
    await getTmdbImages(348, 'movie', 'en+textless')
    await getSeasonImages(1396, 2)
    await getSeasonImages(1396, 0, 'all')

    const description = { overview: 'A chemistry teacher.', poster_url: 'https://image.tmdb.org/t/p/w185/bb.jpg', original_language: 'en', anime: false }
    requests.answer = description
    expect(await getTmdbOverview(1396, 'tv')).toEqual(description)

    await getTvDetails(1396)
    await getTvDetails(1396, 81189)
    await getTvDetails(0, 81189)
    await getTvDetails(1396, null)

    expect(calls()).toEqual([
      `get ${BASE}/tmdb/images?tmdb_id=1396&media_type=tv&language=en`,
      `get ${BASE}/tmdb/images?tmdb_id=348&media_type=movie&language=en%2Btextless`,
      `get ${BASE}/tmdb/season-images?tmdb_id=1396&season_number=2&language=en%2Btextless`,
      `get ${BASE}/tmdb/season-images?tmdb_id=1396&season_number=0&language=all`,
      `get ${BASE}/tmdb/overview?tmdb_id=1396&media_type=tv`,
      `get ${BASE}/tv-details?tmdb_id=1396`,
      `get ${BASE}/tv-details?tmdb_id=1396&tvdb_id=81189`,
      `get ${BASE}/tv-details?tmdb_id=0&tvdb_id=81189`,
      `get ${BASE}/tv-details?tmdb_id=1396`,
    ])
  })

  it('asks TheTVDB and fanart.tv by the ids a title carries, leaving out the ones it lacks', async () => {
    requests.answer = GALLERY
    await getTvdbImages({ media_type: 'tv', tvdb_id: 81189, imdb_id: 'tt0903747' })
    await getTvdbImages({ media_type: 'movie', tvdb_id: null, imdb_id: '' }, 'de')
    await getTvdbSeasonImages(81189, 2)
    await getFanartImages({ media_type: 'movie', tmdb_id: 348, tvdb_id: null, imdb_id: 'tt0078748' })
    await getFanartImages({ media_type: 'tv', tmdb_id: 0, tvdb_id: 81189 }, 'all')
    await getFanartSeasonImages(81189, 2)

    expect(calls()).toEqual([
      `get ${BASE}/tvdb/images?media_type=tv&language=en%2Btextless&tvdb_id=81189&imdb_id=tt0903747`,
      `get ${BASE}/tvdb/images?media_type=movie&language=de`,
      `get ${BASE}/tvdb/season-images?tvdb_id=81189&season_number=2&language=en%2Btextless`,
      `get ${BASE}/fanart/images?media_type=movie&language=en%2Btextless&tmdb_id=348&imdb_id=tt0078748`,
      `get ${BASE}/fanart/images?media_type=tv&language=all&tvdb_id=81189`,
      `get ${BASE}/fanart/season-images?tvdb_id=81189&season_number=2&language=en%2Btextless`,
    ])
  })

  it('asks Apple TV by title, with the year and TMDB id when the title has them', async () => {
    requests.answer = GALLERY
    const show = { media_type: 'tv', title: 'Deca-Dence: Part 2 & more', year: '2020', tmdb_id: 92588 }
    await getAppleImages(show)
    await getAppleImages({ media_type: 'movie', title: 'Alien', year: 1979 }, 'all')
    await getAppleImages({ media_type: 'movie', title: 'Alien', year: null, tmdb_id: null })
    await getAppleSeasonImages(show, 2)

    requests.answer = { storefront: '143444', iso: 'GB', sold_in: ['GB', 'AU'] }
    expect(await getTmdbAppleStorefront(92588, 'tv')).toEqual({ storefront: '143444', iso: 'GB', sold_in: ['GB', 'AU'] })

    expect(calls()).toEqual([
      `get ${BASE}/apple/images?media_type=tv&title=Deca-Dence%3A+Part+2+%26+more&language=en%2Btextless&year=2020&tmdb_id=92588`,
      `get ${BASE}/apple/images?media_type=movie&title=Alien&language=all&year=1979`,
      `get ${BASE}/apple/images?media_type=movie&title=Alien&language=en%2Btextless`,
      `get ${BASE}/apple/season-images?title=Deca-Dence%3A+Part+2+%26+more&language=en%2Btextless&year=2020&tmdb_id=92588&season_number=2`,
      `get ${BASE}/tmdb/apple-storefront?tmdb_id=92588&media_type=tv`,
    ])
  })

  it('writes the address of an image to open or save through the app', () => {
    expect(getTmdbImageProxyUrl('/abc 1.jpg')).toBe(`${BASE}/tmdb/image-proxy?path=%2Fabc%201.jpg`)
    expect(getTvdbImageProxyUrl('https://artworks.thetvdb.com/a b.jpg')).toBe(`${BASE}/tvdb/image-proxy?url=https%3A%2F%2Fartworks.thetvdb.com%2Fa%20b.jpg`)
  })
})
