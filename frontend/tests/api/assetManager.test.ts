import { describe, expect, it } from 'vitest'
import {
  deleteBorderOverlay,
  deletePosterOverride,
  getDrivePriority,
  getPosterConfig,
  getPosterOverrides,
  listBorderOverlays,
  runBorderReplacer,
  saveDrivePriority,
  savePosterConfig,
  savePosterOverride,
  searchLibraryItems,
} from '../../src/api/assetManager'
import { recordRequests } from './sentRequests'

const requests = recordRequests()
const CONFIG = {
  destination: '/kometa/assets', default_destination: '/config/posters/assets', is_docker: true, action_type: 'hardlink',
  asset_folders: true, dry_run: false, match_threshold: 0.8,
}
const PICK = {
  media_type: 'show' as const, tmdb_id: 1396, tvdb_id: 81189, imdb_id: 'tt0903747', title: 'Breaking Bad', year: 2008,
  domain: 'poster' as const, scope: 'slot' as const, season: 2, slot: null, drive_id: 'cl-1', file: '/drives/cl/Breaking Bad (2008) - Season 2.jpg',
}

describe('what the border calls send', () => {
  it('starts a border run with nothing, or as a dry run', async () => {
    requests.answer = { success: true, job_id: 7, message: 'Border replacer queued in background. Monitor progress via job status.', status: 'pending' }
    expect(await runBorderReplacer()).toEqual(requests.answer)
    await runBorderReplacer({ dry_run: true })
    await runBorderReplacer({ dry_run: false })

    expect(requests.sent).toEqual([
      { call: 'post /api/posterflow/border-replacer/run', body: undefined },
      { call: 'post /api/posterflow/border-replacer/run', body: { dry_run: true } },
      { call: 'post /api/posterflow/border-replacer/run', body: undefined },
    ])
  })

  it('lists the border frames and deletes one by its file name', async () => {
    requests.answer = { overlays: [{ name: 'mine.png', source: 'user' }, { name: 'Classic.png', source: 'preset' }] }
    expect(await listBorderOverlays()).toEqual(requests.answer)
    requests.answer = { success: true, deleted: 'my frame #2.png' }
    expect(await deleteBorderOverlay('my frame #2.png')).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/border-replacer/overlays', body: undefined },
      { call: 'delete /api/posterflow/border-replacer/overlays/my%20frame%20%232.png', body: undefined },
    ])
  })
})

describe('what the Asset Renamer settings calls send', () => {
  it('reads the settings and saves them as the page holds them', async () => {
    requests.answer = CONFIG
    expect(await getPosterConfig()).toEqual(CONFIG)
    requests.answer = { success: true }
    expect(await savePosterConfig({ ...CONFIG, destination: '/elsewhere' })).toEqual({ success: true })

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/config', body: undefined },
      { call: 'post /api/posterflow/config', body: { ...CONFIG, destination: '/elsewhere' } },
    ])
  })

  it('reads the drive order and saves it as it was handed over', async () => {
    const order = { drive_ids: [3, 1, 2], enabled_styles: ['CL2K', 'Custom'] }
    requests.answer = order
    expect(await getDrivePriority()).toEqual(order)
    requests.answer = { success: true }
    expect(await saveDrivePriority(order)).toEqual({ success: true })

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/priority', body: undefined },
      { call: 'post /api/posterflow/priority', body: order },
    ])
  })
})

describe('what the poster pick calls send', () => {
  it('reads the picks, saves one as it was handed over and removes one by its id', async () => {
    requests.answer = [{ id: 4, ...PICK }]
    expect(await getPosterOverrides()).toEqual(requests.answer)
    requests.answer = { id: 4, ...PICK }
    expect(await savePosterOverride(PICK)).toEqual(requests.answer)
    requests.answer = { success: true }
    expect(await deletePosterOverride(4)).toBeUndefined()

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/overrides', body: undefined },
      { call: 'post /api/posterflow/overrides', body: PICK },
      { call: 'delete /api/posterflow/overrides/4', body: undefined },
    ])
  })

  it('saves a pick of a whole drive without naming a file', async () => {
    const whole = { media_type: 'movie' as const, tmdb_id: 949, tvdb_id: null, imdb_id: null, title: 'Heat', year: 1995, domain: 'artwork' as const, scope: 'set' as const, season: null, slot: null, drive_id: 'art-a' }
    requests.answer = { id: 5, ...whole, file: null }
    expect(await savePosterOverride(whole)).toEqual(requests.answer)

    expect(requests.sent).toEqual([{ call: 'post /api/posterflow/overrides', body: whole }])
  })

  it('searches the library with a limit of 50 unless told, and asks for a fresh read only when told', async () => {
    requests.answer = { query: 'heat', count: 0, total: 12, items: [] }
    expect(await searchLibraryItems('heat')).toEqual(requests.answer)
    await searchLibraryItems('the matrix & more', { limit: 5, refresh: true })
    await searchLibraryItems('', { limit: 0, refresh: false })

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/posterflow/library-search?q=heat&limit=50',
      'get /api/posterflow/library-search?q=the+matrix+%26+more&limit=5&refresh=true',
      'get /api/posterflow/library-search?q=&limit=0',
    ])
  })
})
