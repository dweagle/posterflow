import { describe, expect, it } from 'vitest'
import { listPosterExports, saveGalleryArtworkToFolder } from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the maker export calls send', () => {
  it('saves a gallery image with the title it belongs to, and a crop and an overwrite only when asked', async () => {
    requests.answer = { status: 'added', written: 'Dark (2017) {tmdb-70523} - logo.png' }
    const item = { title: 'Dark', media_type: 'tv', year: '2017', tmdb_id: 70523, tvdb_id: null, imdb_id: 'tt5753856' }
    expect(await saveGalleryArtworkToFolder(item, '/logo.png', 'logo')).toEqual({ status: 'added', written: 'Dark (2017) {tmdb-70523} - logo.png' })
    await saveGalleryArtworkToFolder({ title: 'Own Film', media_type: 'movie' }, 'https://img.example/p.jpg', 'squareart', { confirmOverwrite: true, crop: { x: 10, y: 0, size: 600 } })

    expect(requests.sent).toEqual([
      { call: 'post /api/maker-tools/artwork-exports', body: { path: '/logo.png', subtype: 'logo', title: 'Dark', media_type: 'tv', year: 2017, tmdb_id: 70523, imdb_id: 'tt5753856', confirm_overwrite: false } },
      { call: 'post /api/maker-tools/artwork-exports', body: { path: 'https://img.example/p.jpg', subtype: 'squareart', title: 'Own Film', media_type: 'movie', confirm_overwrite: true, crop_x: 10, crop_y: 0, crop_size: 600 } },
    ])
  })

  it('lists the exports for a request by what the request says, leaving out what it does not', async () => {
    requests.answer = { folders: [], files: [], truncated: false, seasons: [0] }
    expect(await listPosterExports({ tmdb_id: 70523, tvdb_id: 1, title: 'Dark', year: 2017, media_type: 'season', season_number: 0, notes: 'Seasons: 0, 1\nany style' }))
      .toEqual({ folders: [], files: [], truncated: false, seasons: [0] })
    await listPosterExports({ tmdb_id: null, tvdb_id: null, title: '', year: null, media_type: 'person', season_number: null, notes: null })
    await listPosterExports({})

    expect(requests.sent).toEqual([
      { call: 'get /api/maker-tools/poster-exports?tmdb_id=70523&tvdb_id=1&title=Dark&year=2017&media_type=season&season_number=0&notes=Seasons%3A+0%2C+1', body: undefined },
      { call: 'get /api/maker-tools/poster-exports?media_type=person', body: undefined },
      { call: 'get /api/maker-tools/poster-exports', body: undefined },
    ])
  })
})
