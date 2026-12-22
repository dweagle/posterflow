import { describe, expect, it } from 'vitest'
import {
  addManualMedia,
  addUnmatchedIgnoreItem,
  createWorkflow,
  deleteBorderOverlay,
  deleteManualMedia,
  deletePosterOverride,
  deleteWorkflow,
  getDrivePriority,
  getPosterConfig,
  getPosterOverrides,
  getPosterStats,
  getPosterStatsItems,
  getUnmatchedIgnoreItems,
  getUnmatchedMatchReport,
  getUnmatchedStats,
  listBorderOverlays,
  listManualMedia,
  listWorkflows,
  removeUnmatchedIgnoreItem,
  runBorderReplacer,
  runFlow,
  saveDrivePriority,
  savePosterConfig,
  savePosterOverride,
  searchLibraryItems,
  searchUnmatchedTmdb,
  startUnmatchedDetection,
  startUnmatchedMatchReport,
  updateWorkflow,
} from '../../src/api/assetManager'
import { getArtworkUnmatchedStats } from '../../src/api/artwork_unmatched'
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

describe('what the rename stats calls send', () => {
  it('reads the counts, and the lists behind them with each packed episode card as its own item', async () => {
    requests.answer = { total_posters: 3, matched_posters: 2, unmatched_posters: 1, collections: 0, movies: 1, shows: 1, last_scan: null, style_counts: { CL2K: 2 }, drive_usage: [], artwork_drive_usage: [] }
    expect(await getPosterStats()).toEqual(requests.answer)
    const title = { title: 'Dark', year: 2017, type: 'show' as const, tmdb_id: 70523, tvdb_id: 334824, imdb_id: null, poster_url: null, available: true }
    const logo = { ...title, season: null, slot: 'logo', file: '/art/One/Dark (2017)/logo.png' }
    const poster = { ...title, season: 2, drive_id: 'd2', file: '/drives/Two/Dark (2017) - Season 2.jpg' }
    requests.answer = {
      style_fallbacks: { MM2K: [poster] }, drive_outranked: {},
      artwork_drive_items: { a1: [logo, { ...title, season: 1, folder: '/art/One/Dark (2017)', cards: { S01E01: 'S01E01.jpg', S01E02: 'S01E02.png' } }] },
      artwork_drive_outranked: { a2: [{ ...title, season: 1, folder: 'D:\\art\\Dark (2017)', cards: { S01E03: 'S01E03.jpg' } }] },
    }
    expect(await getPosterStatsItems()).toEqual({
      style_fallbacks: { MM2K: [poster] }, drive_outranked: {},
      artwork_drive_items: { a1: [
        logo,
        { ...title, season: null, slot: 'S01E01', file: '/art/One/Dark (2017)/S01E01.jpg' },
        { ...title, season: null, slot: 'S01E02', file: '/art/One/Dark (2017)/S01E02.png' },
      ] },
      artwork_drive_outranked: { a2: [{ ...title, season: null, slot: 'S01E03', file: 'D:\\art\\Dark (2017)\\S01E03.jpg' }] },
    })

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/stats', body: undefined },
      { call: 'get /api/posterflow/stats/items', body: undefined },
    ])
  })
})

describe('what the unmatched calls send', () => {
  const NOTHING = { total: 0, unmatched: 0, percent_complete: 100 }
  const RESULTS = {
    summary: { movies: { ...NOTHING, released: 0, unreleased: 0 }, shows: { ...NOTHING, continuing: 0, upcoming: 0 }, seasons: NOTHING, collections: NOTHING, grand_total: NOTHING, by_library: {} },
    unmatched: { movies: [], shows: [], collections: [] },
    last_run: null,
  }

  it('reads what the last detection found for posters and for artwork, and starts a detection with nothing', async () => {
    requests.answer = RESULTS
    expect(await getUnmatchedStats()).toEqual(RESULTS)
    requests.answer = { logo: RESULTS, background: RESULTS, squareart: RESULTS, last_run: null }
    expect(await getArtworkUnmatchedStats()).toEqual(requests.answer)
    requests.answer = { success: true, job_id: 9, message: 'Unmatched detection queued in background. Monitor progress via job status.', status: 'pending' }
    expect(await startUnmatchedDetection()).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/unmatched-stats', body: undefined },
      { call: 'get /api/posterflow/artwork-unmatched-stats', body: undefined },
      { call: 'post /api/posterflow/detect-unmatched', body: undefined },
    ])
  })

  it('reads the hidden titles, and hides or shows one as it was handed over', async () => {
    const heat = { media_type: 'movie' as const, title: 'Heat', year: 1995, tmdb_id: 949, tvdb_id: null, imdb_id: 'tt0113277' }
    const dark = { media_type: 'show' as const, title: 'Dark' }
    requests.answer = { items: [heat] }
    expect(await getUnmatchedIgnoreItems()).toEqual({ items: [heat] })
    expect(await addUnmatchedIgnoreItem(heat)).toEqual({ items: [heat] })
    expect(await removeUnmatchedIgnoreItem(dark)).toEqual({ items: [heat] })

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/unmatched-ignore-items', body: undefined },
      { call: 'post /api/posterflow/unmatched-ignore-items', body: heat },
      { call: 'post /api/posterflow/unmatched-ignore-items/remove', body: dark },
    ])
  })

  it('searches for a title with what it was handed, ids and all', async () => {
    requests.answer = { candidates: [] }
    expect(await searchUnmatchedTmdb({ title: 'Heat', year: 1995, type: 'movie' })).toEqual({ candidates: [] })
    await searchUnmatchedTmdb({ title: 'Dark', year: null, type: 'show', tmdb_id: null, tvdb_id: 334824, imdb_id: 'tt5753856', tvdb_fallback: true })

    expect(requests.sent).toEqual([
      { call: 'post /api/posterflow/unmatched-tmdb-search', body: { title: 'Heat', year: 1995, type: 'movie' } },
      { call: 'post /api/posterflow/unmatched-tmdb-search', body: { title: 'Dark', year: null, type: 'show', tmdb_id: null, tvdb_id: 334824, imdb_id: 'tt5753856', tvdb_fallback: true } },
    ])
  })

  it('asks for a match report for one row and reads its job by id', async () => {
    const row = { media_type: 'shows' as const, title: 'Dark', year: 2017, tmdb_id: null, tvdb_id: 334824, imdb_id: null, missing_seasons: [2], missing_main: false, artwork_type: 'logo' as const }
    requests.answer = { success: true, job_id: 12, message: 'Match report queued in background.', status: 'pending' }
    expect(await startUnmatchedMatchReport(row)).toEqual(requests.answer)
    requests.answer = { job_id: 12, status: 'running', progress: 40, message: 'Scanning drive 2/44: Solen', error: null, result: null }
    expect(await getUnmatchedMatchReport(12)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'post /api/posterflow/unmatched-match-report', body: row },
      { call: 'get /api/posterflow/unmatched-match-report/12', body: undefined },
    ])
  })
})

describe('what the manual media calls send', () => {
  it('lists the titles added by hand, adds one as the form holds it and removes one by its id', async () => {
    const entry = {
      id: 3, title: 'Dark', year: 2017, media_type: 'show' as const, tmdb_id: null, tvdb_id: 334824, imdb_id: null,
      seasons: [0, 1, 2], created_at: '2026-08-05T12:00:00+00:00',
    }
    const form = { title: 'Dark', year: 2017, media_type: 'show' as const, seasons_count: 2, include_specials: true, tmdb_id: null, tvdb_id: 334824, imdb_id: null }
    requests.answer = { entries: [entry] }
    expect(await listManualMedia()).toEqual(requests.answer)
    requests.answer = { success: true, entry }
    expect(await addManualMedia(form)).toEqual(requests.answer)
    requests.answer = { success: true, deleted_id: 3 }
    expect(await deleteManualMedia(3)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/manual-media', body: undefined },
      { call: 'post /api/posterflow/manual-media', body: form },
      { call: 'delete /api/posterflow/manual-media/3', body: undefined },
    ])
  })
})

describe('what the workflow calls send', () => {
  const STEPS = {
    idarr: { enabled: true, stop_on_error: false, scope_indices: [0, 2], sync_after_run: true },
    sync_drives: { enabled: true, stop_on_error: true, posters: true, artwork: false },
    rename_assets: { enabled: true, stop_on_error: true },
    detect_unmatched: { enabled: true, stop_on_error: true },
    border_replacer: { enabled: false, stop_on_error: true },
    asset_upload: { enabled: false, stop_on_error: false },
    cleanup_assets: { enabled: true, delete_unknown: false },
  }
  const SAVED = { id: 2, name: 'Nightly', is_default: true, config: STEPS }

  it('lists the workflows, makes one by its name alone or with its steps, saves one and deletes one by its id', async () => {
    requests.answer = [SAVED]
    expect(await listWorkflows()).toEqual([SAVED])
    requests.answer = SAVED
    expect(await createWorkflow('Nightly')).toEqual(SAVED)
    await createWorkflow('Nightly', STEPS)
    expect(await updateWorkflow(2, { name: 'Weekly', config: STEPS })).toEqual(SAVED)
    await updateWorkflow(2, { is_default: true })
    requests.answer = { success: true }
    expect(await deleteWorkflow(2)).toBeUndefined()

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/workflows', body: undefined },
      { call: 'post /api/posterflow/workflows', body: { name: 'Nightly' } },
      { call: 'post /api/posterflow/workflows', body: { name: 'Nightly', config: STEPS } },
      { call: 'put /api/posterflow/workflows/2', body: { name: 'Weekly', config: STEPS } },
      { call: 'put /api/posterflow/workflows/2', body: { is_default: true } },
      { call: 'delete /api/posterflow/workflows/2', body: undefined },
    ])
  })

  it('runs the default workflow with nothing, and a picked one by its id, as a dry run only when asked', async () => {
    requests.answer = { success: true, job_id: 9, message: 'Workflow queued in background. Monitor progress via job status.', status: 'pending' }
    expect(await runFlow()).toEqual(requests.answer)
    await runFlow({})
    await runFlow({ dry_run: false, workflow_id: null })
    await runFlow({ dry_run: true, workflow_id: 4 })
    await runFlow({ workflow_id: 4 })

    expect(requests.sent).toEqual([
      { call: 'post /api/posterflow/flow/run', body: undefined },
      { call: 'post /api/posterflow/flow/run', body: undefined },
      { call: 'post /api/posterflow/flow/run', body: undefined },
      { call: 'post /api/posterflow/flow/run', body: { dry_run: true, workflow_id: 4 } },
      { call: 'post /api/posterflow/flow/run', body: { workflow_id: 4 } },
    ])
  })
})
