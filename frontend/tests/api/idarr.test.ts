import { describe, expect, it } from 'vitest'
import {
  addMakerIdarrIgnoredTitle,
  archiveIdarrSourceFile,
  clearMakerIdarrPendingMatches,
  getMakerIdarrCacheStats,
  getMakerIdarrConfig,
  getMakerIdarrIgnoredTitles,
  getMakerIdarrLastRun,
  getMakerIdarrPendingCandidates,
  getMakerIdarrPendingCount,
  getMakerIdarrPendingMatches,
  getMakerIdarrRunResult,
  ignoreAndUploadMakerIdarrPending,
  importMakerIdarrIgnoredTitles,
  removeMakerIdarrIgnoredTitle,
  replaceMakerIdarrIgnoredTitles,
  resolveMakerIdarrPendingMatch,
  revertMakerIdarrLatestRun,
  runMakerIdarrCacheMaintenance,
  saveMakerIdarrConfig,
} from '../../src/api/settings'
import { recordRequests } from './sentRequests'

const requests = recordRequests()
const CONFIG = {
  sync_targets: [
    { personal_drive_id: 'drive-1', source_dir: '/srv/posters', label: 'Posters', scope_token: 'one' },
    { personal_drive_id: 'drive-2', source_dir: '/srv/art', is_asset_drive: true },
  ],
  tmdb_api_key: '', auto_rename_quick_add: true, auto_upload_quick_add: false, remove_non_image_files: false, show_unmatched: true,
  pending_matches: true, skip_collections: false, limit: null, frequency_days: 30, recheck_limit: 200, tvdb_frequency: 7,
  duplicates_retention_days: 0, force_sync_after_run: false, show_in_workflow: true,
}

describe('what the IDarr settings, run, ignore list and cache calls send', () => {
  it('reads the settings and saves them as they were handed over', async () => {
    requests.answer = CONFIG
    expect(await getMakerIdarrConfig()).toEqual(CONFIG)
    requests.answer = { success: true }
    expect(await saveMakerIdarrConfig(CONFIG)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/idarr/', body: undefined },
      { call: 'post /api/idarr/', body: CONFIG },
    ])
  })

  it('names the sync target only when one is given, the first one included', async () => {
    requests.answer = {}
    await getMakerIdarrLastRun()
    await getMakerIdarrLastRun(0)
    await getMakerIdarrCacheStats()
    await getMakerIdarrCacheStats(2)
    await getMakerIdarrIgnoredTitles()
    await getMakerIdarrIgnoredTitles(0)

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/idarr/last-run',
      'get /api/idarr/last-run?sync_target_index=0',
      'get /api/idarr/cache/stats',
      'get /api/idarr/cache/stats?sync_target_index=2',
      'get /api/idarr/ignored-titles',
      'get /api/idarr/ignored-titles?sync_target_index=0',
    ])
  })

  it('answers what the reads answer', async () => {
    requests.answer = { completed_at: '2026-12-01T10:00:00+00:00', stats: { total_assets: 4 }, details: {}, warnings: ['one file was skipped'], unmatched_count: 3 }
    expect(await getMakerIdarrLastRun(1)).toEqual(requests.answer)
    requests.answer = { total: 4, matched: 2, unmatched: 2, never_checked: 1 }
    expect(await getMakerIdarrCacheStats(1)).toEqual(requests.answer)
    requests.answer = { items: [{ asset_key: 'movie::heat::1995', title: 'Heat', year: 1995, type: 'movie', created_at: '2026-01-01T00:00:00+00:00' }] }
    expect(await getMakerIdarrIgnoredTitles(1)).toEqual(requests.answer)
    requests.answer = { job_id: 7, status: 'completed', finished: true, outcomes: [], upload_job_id: null, error: '' }
    expect(await getMakerIdarrRunResult(7)).toEqual(requests.answer)

    expect(requests.sent[3]).toEqual({ call: 'get /api/idarr/run-result/7', body: undefined })
  })

  it('sends a cache cleanup and a revert as they were handed over', async () => {
    requests.answer = { success: true, action: 'prune_targeted', deleted: 1, remaining: 3, purged_items: [] }
    expect(await runMakerIdarrCacheMaintenance({ action: 'prune_targeted', title: 'Heat', tmdb_id: 949, sync_target_index: 0 })).toEqual(requests.answer)
    await runMakerIdarrCacheMaintenance({ action: 'purge_stale', days: 30, sync_target_index: 1 })
    requests.answer = { success: true, dry_run: true, run_id: 5, reverted: 2, skipped: 0, errors: 0, used_cache_rename_history: false, actions: [] }
    expect(await revertMakerIdarrLatestRun({ dry_run: true, sync_target_index: 1 })).toEqual(requests.answer)
    await revertMakerIdarrLatestRun()

    expect(requests.sent).toEqual([
      { call: 'post /api/idarr/cache/maintenance', body: { action: 'prune_targeted', title: 'Heat', tmdb_id: 949, sync_target_index: 0 } },
      { call: 'post /api/idarr/cache/maintenance', body: { action: 'purge_stale', days: 30, sync_target_index: 1 } },
      { call: 'post /api/idarr/revert-latest', body: { dry_run: true, sync_target_index: 1 } },
      { call: 'post /api/idarr/revert-latest', body: {} },
    ])
  })

  it('sends each change to the ignore list as it was handed over', async () => {
    const title = { title: 'Heat', year: 1995, type: 'movie', asset_key: 'movie::heat::1995', sync_target_index: 0 }
    requests.answer = { success: true, asset_key: 'movie::heat::1995' }
    expect(await addMakerIdarrIgnoredTitle(title)).toEqual(requests.answer)
    requests.answer = { success: true, asset_key: 'movie::heat::1995', restored_pending: true }
    expect(await removeMakerIdarrIgnoredTitle({ title: 'Heat', year: null, type: 'movie' })).toEqual(requests.answer)
    requests.answer = { success: true, requested_titles: 2, resolved_entries: 2, added: 1, total: 5 }
    expect(await importMakerIdarrIgnoredTitles({ titles: ['Heat (1995)', 'Alien Collection'], sync_target_index: 1 })).toEqual(requests.answer)
    requests.answer = { success: true, requested_titles: 1, resolved_entries: 1, total: 1 }
    expect(await replaceMakerIdarrIgnoredTitles({ titles: ['Alien (1979)'] })).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'post /api/idarr/ignored-titles/add', body: title },
      { call: 'post /api/idarr/ignored-titles/remove', body: { title: 'Heat', year: null, type: 'movie' } },
      { call: 'post /api/idarr/ignored-titles/import', body: { titles: ['Heat (1995)', 'Alien Collection'], sync_target_index: 1 } },
      { call: 'post /api/idarr/ignored-titles/replace', body: { titles: ['Alien (1979)'] } },
    ])
  })
})

describe('what the IDarr pending calls send', () => {
  it('asks for a page of the pending list, naming only what was given', async () => {
    requests.answer = { items: [], total: 0, limit: null, offset: 0 }
    expect(await getMakerIdarrPendingMatches()).toEqual(requests.answer)
    await getMakerIdarrPendingMatches(0)
    await getMakerIdarrPendingMatches(1, 25, 0)
    await getMakerIdarrPendingMatches(undefined, 1, 50)
    requests.answer = { count: 3 }
    expect(await getMakerIdarrPendingCount()).toEqual(requests.answer)

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/idarr/pending-matches',
      'get /api/idarr/pending-matches?sync_target_index=0',
      'get /api/idarr/pending-matches?sync_target_index=1&limit=25&offset=0',
      'get /api/idarr/pending-matches?limit=1&offset=50',
      'get /api/idarr/pending-matches/count',
    ])
  })

  it('clears the pending list of the sync target it was given, the first one included', async () => {
    requests.answer = { success: true, deleted: 2 }
    expect(await clearMakerIdarrPendingMatches(0)).toEqual(requests.answer)
    await clearMakerIdarrPendingMatches()

    expect(requests.sent).toEqual([
      { call: 'post /api/idarr/pending-matches/clear-all?sync_target_index=0', body: undefined },
      { call: 'post /api/idarr/pending-matches/clear-all', body: undefined },
    ])
  })

  it('sends each way of settling a pending title as it was handed over', async () => {
    const picked = { asset_key: 'pending::heat::1995', action: 'resolve' as const, tmdb_id: 949, tvdb_id: null, imdb_id: 'tt0113277', tmdb_type: 'movie' as const, sync_target_index: 0, mark_as_renamed: true }
    requests.answer = { success: true, action: 'resolve', asset_key: 'pending::heat::1995' }
    expect(await resolveMakerIdarrPendingMatch(picked)).toEqual(requests.answer)
    await resolveMakerIdarrPendingMatch({ asset_key: 'movie::ronin::1998', action: 'dismiss' })
    requests.answer = { success: true, asset_key: 'pending::whoknows::2021', upload_job_id: 12 }
    expect(await ignoreAndUploadMakerIdarrPending({ asset_key: 'pending::whoknows::2021', relative_path: 'who knows.jpg', sync_target_index: 0, upload: true })).toEqual(requests.answer)
    requests.answer = { success: true, filename: 'Heat (1995).jpg', archived_path: '/config/idarr/duplicates/Heat (1995).jpg' }
    expect(await archiveIdarrSourceFile({ filename: 'Heat (1995).jpg', sync_target_index: 1 })).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'post /api/idarr/pending-matches/resolve', body: picked },
      { call: 'post /api/idarr/pending-matches/resolve', body: { asset_key: 'movie::ronin::1998', action: 'dismiss' } },
      { call: 'post /api/idarr/pending-matches/ignore-and-upload', body: { asset_key: 'pending::whoknows::2021', relative_path: 'who knows.jpg', sync_target_index: 0, upload: true } },
      { call: 'post /api/idarr/source-file/archive', body: { filename: 'Heat (1995).jpg', sync_target_index: 1 } },
    ])
  })

  it('asks for a pending title’s candidates by what it was handed', async () => {
    requests.answer = { asset_key: 'pending::heat::1995', title: 'Heat', year: 1995, type: 'pending', candidates: [], resolution_history: [] }
    expect(await getMakerIdarrPendingCandidates({ asset_key: 'pending::heat::1995', title: 'Heat', year: 1995, type: 'pending', sync_target_index: 0 })).toEqual(requests.answer)
    await getMakerIdarrPendingCandidates({ title: 'Alien Collection', year: null, type: 'collection' })

    expect(requests.sent).toEqual([
      { call: 'post /api/idarr/pending-matches/candidates', body: { asset_key: 'pending::heat::1995', title: 'Heat', year: 1995, type: 'pending', sync_target_index: 0 } },
      { call: 'post /api/idarr/pending-matches/candidates', body: { title: 'Alien Collection', year: null, type: 'collection' } },
    ])
  })
})
