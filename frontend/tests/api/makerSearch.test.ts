import { describe, expect, it } from 'vitest'
import { getCollectionMovies, searchTmdb } from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const ALIEN = {
  tmdb_id: 348,
  media_type: 'movie',
  title: 'Alien',
  year: '1979',
  overview: 'One of them.',
  poster_url: '',
  homepage: 'https://www.themoviedb.org/movie/348',
  imdb_id: 'tt0078748',
  tvdb_id: null,
  auto_matched: false,
}

const requests = recordRequests()

describe('what the title search calls send', () => {
  it('searches every kind by what was typed, signs and all', async () => {
    requests.answer = [ALIEN]

    expect(await searchTmdb('Alien: Romulus & more (2024)')).toEqual([ALIEN])

    expect(requests.sent).toEqual([{ call: 'get /api/maker-tools/tmdb/search?q=Alien%3A+Romulus+%26+more+%282024%29&type=all', body: undefined }])
  })

  it('names the kind picked and the ids carried, and leaves out an id that is empty or 0', async () => {
    requests.answer = []

    await searchTmdb('Alien', 'movie', { tmdb_id: 348, tvdb_id: 12, imdb_id: 'tt0078748' })
    await searchTmdb('Alien', 'tv', { tmdb_id: 0, tvdb_id: null, imdb_id: '' })
    await searchTmdb('Alien', 'collection', { tvdb_id: 12 })

    expect(requests.sent.map((sent) => sent.call)).toEqual([
      'get /api/maker-tools/tmdb/search?q=Alien&type=movie&tmdb_id=348&tvdb_id=12&imdb_id=tt0078748',
      'get /api/maker-tools/tmdb/search?q=Alien&type=tv',
      'get /api/maker-tools/tmdb/search?q=Alien&type=collection&tvdb_id=12',
    ])
  })

  it("asks for a collection's movies by its TMDB id", async () => {
    requests.answer = [ALIEN]

    expect(await getCollectionMovies(8091)).toEqual([ALIEN])

    expect(requests.sent).toEqual([{ call: 'get /api/maker-tools/tmdb/collection-movies?tmdb_id=8091', body: undefined }])
  })
})
