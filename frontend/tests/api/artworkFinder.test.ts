import { describe, expect, it } from 'vitest'
import {
  addArtwork,
  addEpisodeCard,
  addLocalArtwork,
  addTextLogo,
  cropArtworkSquare,
  getArtworkCandidates,
  getArtworkScopeItems,
  getEpisodeStills,
  getLocalArtworkFolder,
  listTextLogoFonts,
  previewTextLogo,
  setLocalArtworkFolder,
  startArtworkPull,
} from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const requests = recordRequests()
const ANDOR = { tmdb_id: 83867, media_type: 'tv' as const, title: 'Andor', year: '2022', tvdb_id: 393189, imdb_id: 'tt9253284' }
const ALIEN = { tmdb_id: 8091, media_type: 'collection' as const, title: 'Alien Collection', year: '' }
const ADDED = { success: true, status: 'added', written: 'Andor (2022) - logo.png', subfolder: 'logos', archived: false, source_dir: '/art' }

describe('what the Artwork Finder calls send', () => {
  it('asks for a title\'s candidates with the ids it has, every type and TMDB unless told otherwise', async () => {
    requests.answer = { logos: [], backgrounds: [], squareart: [], posters: [], plex_available: false }
    expect(await getArtworkCandidates(ALIEN)).toEqual(requests.answer)
    await getArtworkCandidates(ANDOR, ['logo', 'poster'], false, 'fanart', 'all')
    await getArtworkCandidates({ ...ANDOR, year: 2022, tvdb_id: null, imdb_id: null })

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/artwork-finder/candidates?tmdb_id=8091&media_type=collection&title=Alien+Collection&types=logo%2Cbackground%2Csquareart%2Cposter&evaluate_white=true&source=tmdb&language=en%2Btextless',
      'get /api/artwork-finder/candidates?tmdb_id=83867&media_type=tv&title=Andor&types=logo%2Cposter&evaluate_white=false&source=fanart&language=all&year=2022&tvdb_id=393189&imdb_id=tt9253284',
      'get /api/artwork-finder/candidates?tmdb_id=83867&media_type=tv&title=Andor&types=logo%2Cbackground%2Csquareart%2Cposter&evaluate_white=true&source=tmdb&language=en%2Btextless&year=2022',
    ])
  })

  it('adds, crops and renders artwork with the request as it was handed over', async () => {
    requests.answer = ADDED
    const add = { ...ANDOR, sync_target_index: 0, subtype: 'logo' as const, source: 'tmdb' as const, ref: '/l.png', make_white: true }
    const crop = { ...ALIEN, sync_target_index: 1, source: 'apple' as const, ref: 'https://is1-ssl.mzstatic.com/p.jpg', x: 10, y: 0, size: 600, confirm_overwrite: true }
    const local = { media_type: 'collection' as const, title: 'Own Collection', sync_target_index: 0, subtype: 'background' as const, path: 'sub/wide.jpg', source: 'art' as const }
    const logo = { ...ALIEN, sync_target_index: 0, top: 'THE', main: 'ALIEN', suffix: 'COLLECTION', main_scale: 90, main_font: 'BebasNeue-Regular' }

    expect(await addArtwork(add)).toEqual(ADDED)
    expect(await cropArtworkSquare(crop)).toEqual(ADDED)
    expect(await addLocalArtwork(local)).toEqual(ADDED)
    expect(await addTextLogo(logo)).toEqual(ADDED)

    expect(requests.sent).toEqual([
      { call: 'post /api/artwork-finder/add', body: add },
      { call: 'post /api/artwork-finder/crop-square', body: crop },
      { call: 'post /api/artwork-finder/add-local', body: local },
      { call: 'post /api/artwork-finder/text-logo', body: logo },
    ])
  })

  it('lists a season\'s stills from the source asked, and looks in a scope only when one is chosen', async () => {
    requests.answer = { season: 1, episodes: [] }
    expect(await getEpisodeStills(ANDOR, 1, 0)).toEqual({ season: 1, episodes: [] })
    await getEpisodeStills({ tmdb_id: 0, title: 'Andor', tvdb_id: 393189 }, 2, null, 'tvdb')

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/artwork-finder/episodes?tmdb_id=83867&season=1&source=tmdb&title=Andor&year=2022&tvdb_id=393189&imdb_id=tt9253284&sync_target_index=0',
      'get /api/artwork-finder/episodes?season=2&source=tvdb&title=Andor&tvdb_id=393189',
    ])
  })

  it('adds an episode card with the request as it was handed over', async () => {
    requests.answer = ADDED
    const card = { tmdb_id: 83867, title: 'Andor', year: '2022', tvdb_id: 393189, sync_target_index: 0, season: 1, episode: 3, ref: '/one.jpg', source: 'tmdb' as const }
    expect(await addEpisodeCard(card)).toEqual(ADDED)

    expect(requests.sent).toEqual([{ call: 'post /api/artwork-finder/add-card', body: card }])
  })

  it('starts a batch pull with the request as it was handed over', async () => {
    requests.answer = { job_id: 12, message: 'Artwork Pull queued (list)' }
    const pull = { sync_target_index: 0, source: 'list' as const, paste: 'Dune (2021)', types: ['logo' as const, 'background' as const], dry_run: true }
    expect(await startArtworkPull(pull)).toEqual({ job_id: 12, message: 'Artwork Pull queued (list)' })

    expect(requests.sent).toEqual([{ call: 'post /api/artwork-finder/batch-pull', body: pull }])
  })

  it('lists a scope\'s items from the source asked, naming a poster scope only for that source', async () => {
    requests.answer = { items: [], total: 0, scope_label: 'My Artwork', source: 'scope' }
    expect(await getArtworkScopeItems(0)).toEqual(requests.answer)
    await getArtworkScopeItems(1, 'poster_scope', 2)
    await getArtworkScopeItems(1, 'poster_scope', null)
    await getArtworkScopeItems(1, 'poster_drives', 2)

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/artwork-finder/scope-items?sync_target_index=0&source=scope',
      'get /api/artwork-finder/scope-items?sync_target_index=1&source=poster_scope&item_scope_index=2',
      'get /api/artwork-finder/scope-items?sync_target_index=1&source=poster_scope',
      'get /api/artwork-finder/scope-items?sync_target_index=1&source=poster_drives',
    ])
  })

  it('reads and saves the picker folder', async () => {
    requests.answer = { folder: '/art', art_dir: '/config/artwork/art', backgrounds: [], squareart: [], truncated: false, error: null }
    expect(await getLocalArtworkFolder()).toEqual(requests.answer)
    expect(await setLocalArtworkFolder('/art')).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/artwork-finder/local-folder', body: undefined },
      { call: 'put /api/artwork-finder/local-folder', body: { folder: '/art' } },
    ])
  })

  it('lists the text logo fonts and previews a logo with the lines and styling it was given', async () => {
    requests.answer = { fonts: [{ id: 'BebasNeue-Regular', label: 'Bebas Neue Regular', source: 'bundled' }] }
    expect(await listTextLogoFonts()).toEqual(requests.answer)
    requests.answer = { png_base64: 'AAAA', width: 900, height: 300 }
    const lines = { top: '', main: 'ALIEN', suffix: 'COLLECTION', top_tracking: 20, main_font: 'MyCustom' }
    expect(await previewTextLogo(lines)).toEqual({ png_base64: 'AAAA', width: 900, height: 300 })

    expect(requests.sent).toEqual([
      { call: 'get /api/artwork-finder/text-logo/fonts', body: undefined },
      { call: 'post /api/artwork-finder/text-logo/preview', body: lines },
    ])
  })
})
