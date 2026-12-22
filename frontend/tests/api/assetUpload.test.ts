import { describe, expect, it } from 'vitest'
import {
  clearAssetUploadCache,
  clearPlexWebhookDedupe,
  getAssetUploadCache,
  getAssetUploadCacheEntries,
  getAssetUploadLibraryOverrideSettings,
  getPlexManualSettings,
  getPlexWebhookDedupeEntries,
  getPlexWebhookSettings,
  getPlexWebhookStats,
  getPlexWebhookToken,
  regeneratePlexWebhookToken,
  resetPlexWebhookStats,
  runAssetUpload,
  runPlexSingleUpload,
  saveAssetUploadLibraryOverrideSettings,
  savePlexManualSettings,
  savePlexWebhookSettings,
  searchPlexItems,
} from '../../src/api/assetUpload'
import { recordRequests } from './sentRequests'

const requests = recordRequests()
const STARTED = { success: true, job_id: 7, message: 'Asset upload queued in background. Monitor progress via job status.', status: 'pending' }
const WEBHOOK = {
  enabled: true, remove_overlay_label: true, artwork: false, cards: false, rename_then_upload: true, adopt_existing_processed: true,
  retry_attempts: 10, retry_delay_seconds: 30, upload_delay_ms: 50,
}
const MANUAL = {
  dry_run: true, reapply: false, remove_overlay_label: false, sync_before_upload: false, rename_before_upload: true,
  border_before_upload: false, upload_delay_ms: 50, upload_artwork: false, upload_cards: false,
}

describe('what the Asset Upload start and search calls send', () => {
  it('starts an upload with nothing, or with every option spelled out', async () => {
    requests.answer = STARTED
    expect(await runAssetUpload()).toEqual(STARTED)
    await runAssetUpload({ dry_run: true, sync_before_upload: true })

    expect(requests.sent).toEqual([
      { call: 'post /api/posterflow/asset-upload/run', body: undefined },
      {
        call: 'post /api/posterflow/asset-upload/run',
        body: { dry_run: true, reapply: false, remove_overlay_label: false, sync_before_upload: true, rename_before_upload: false, border_before_upload: false },
      },
    ])
  })

  it('starts a single upload with the title as it was handed over', async () => {
    const title = {
      media_type: 'movie', title: 'Heat', year: 1995, season_number: null, tmdb_id: 949, tvdb_id: null, imdb_id: 'tt0113277',
      plex_rating_key: '101', dry_run: false, reapply: true, remove_overlay_label: false, rename_before_upload: true,
    }
    requests.answer = { ...STARTED, message: 'Manual single upload queued for movie: Heat.' }
    expect(await runPlexSingleUpload(title)).toEqual(requests.answer)

    expect(requests.sent).toEqual([{ call: 'post /api/posterflow/asset-upload/run-single', body: title }])
  })

  it('searches the media servers, naming a kind only when one was given', async () => {
    requests.answer = { query: 'heat', count: 0, items: [] }
    expect(await searchPlexItems('heat')).toEqual(requests.answer)
    await searchPlexItems('the matrix & more', 'show', 5)
    await searchPlexItems('heat', undefined, 0)

    expect(requests.sent.map((request) => request.call)).toEqual([
      'get /api/posterflow/asset-upload/plex-search?q=heat&limit=25',
      'get /api/posterflow/asset-upload/plex-search?q=the+matrix+%26+more&limit=5&media_type=show',
      'get /api/posterflow/asset-upload/plex-search?q=heat&limit=0',
    ])
  })
})

describe('what the Asset Upload token, settings and library calls send', () => {
  it('reads the webhook token and asks for a new one', async () => {
    requests.answer = { token: 'abc', password_set: false }
    expect(await getPlexWebhookToken()).toEqual(requests.answer)
    requests.answer = { success: true, token: 'def', password_set: false }
    expect(await regeneratePlexWebhookToken()).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/asset-upload/webhook-token', body: undefined },
      { call: 'post /api/posterflow/asset-upload/webhook-token/regenerate', body: undefined },
    ])
  })

  it('reads the webhook and manual settings and saves them as they were handed over', async () => {
    requests.answer = WEBHOOK
    expect(await getPlexWebhookSettings()).toEqual(WEBHOOK)
    requests.answer = { success: true, ...WEBHOOK }
    expect(await savePlexWebhookSettings(WEBHOOK)).toEqual(requests.answer)
    requests.answer = MANUAL
    expect(await getPlexManualSettings()).toEqual(MANUAL)
    requests.answer = { success: true, ...MANUAL }
    expect(await savePlexManualSettings(MANUAL)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/asset-upload/webhook-settings', body: undefined },
      { call: 'post /api/posterflow/asset-upload/webhook-settings', body: WEBHOOK },
      { call: 'get /api/posterflow/asset-upload/manual-settings', body: undefined },
      { call: 'post /api/posterflow/asset-upload/manual-settings', body: MANUAL },
    ])
  })

  it('reads the page’s own libraries and saves them as they were handed over', async () => {
    const own = { enabled: true, configs: [{ instance_name: 'Plex', libraries: [{ title: 'Movies', key: '1', type: 'movie', enabled: true }] }] }
    requests.answer = { ...own, global_configs: [] }
    expect(await getAssetUploadLibraryOverrideSettings()).toEqual(requests.answer)
    requests.answer = { success: true, ...own, global_configs: [] }
    expect(await saveAssetUploadLibraryOverrideSettings(own)).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: 'get /api/posterflow/asset-upload/library-override', body: undefined },
      { call: 'post /api/posterflow/asset-upload/library-override', body: own },
    ])
  })
})

describe('what the Asset Upload webhook count, duplicate lock and cache calls send', () => {
  const BASE = '/api/posterflow/asset-upload'

  it('reads the webhook counts and resets them', async () => {
    const counts = {
      received: 9, queued: 4, duplicates: 2, joined: 1, skipped_test: 1, skipped_ignored: 0, skipped_cached: 0, skipped_no_asset: 0,
      rejected_disabled: 0, parse_errors: 1, internal_errors: 0, last_event_at: '2026-12-01T10:00:00+00:00', last_queued_at: null,
      last_error: null, unknown_instance_tokens: { 'Old Radarr': { count: 3, source: 'radarr', last_seen: '2026-12-01T10:00:00+00:00' } },
    }
    requests.answer = counts
    expect(await getPlexWebhookStats()).toEqual(counts)
    requests.answer = { ...counts, success: true }
    expect(await resetPlexWebhookStats()).toEqual(requests.answer)

    expect(requests.sent).toEqual([
      { call: `get ${BASE}/webhook-stats`, body: undefined },
      { call: `post ${BASE}/webhook-stats/reset`, body: undefined },
    ])
  })

  it('clears duplicate locks by what was handed over, leaving out what was not', async () => {
    requests.answer = { success: true, removed: 1, remaining: 0, window_seconds: 600, cleared_all: false }
    expect(await clearPlexWebhookDedupe({ media_type: 'show', title: 'Dark', year: 2017, season_number: 2 })).toEqual(requests.answer)
    await clearPlexWebhookDedupe({ media_type: 'movie', title: 'Heat', year: undefined, season_number: undefined })
    await clearPlexWebhookDedupe({ clear_all: true, instance: 'Radarr 4K', source: 'radarr', event_type: 'download' })

    expect(requests.sent).toEqual([
      { call: `post ${BASE}/webhook-dedupe/clear`, body: { media_type: 'show', title: 'Dark', year: 2017, season_number: 2 } },
      { call: `post ${BASE}/webhook-dedupe/clear`, body: { media_type: 'movie', title: 'Heat' } },
      { call: `post ${BASE}/webhook-dedupe/clear`, body: { clear_all: true, instance: 'Radarr 4K', source: 'radarr', event_type: 'download' } },
    ])
  })

  it('searches the duplicate locks, naming a kind only when one was given', async () => {
    requests.answer = { query: 'dark', media_type: null, count: 0, total: 0, window_seconds: 600, items: [] }
    expect(await getPlexWebhookDedupeEntries('dark')).toEqual(requests.answer)
    await getPlexWebhookDedupeEntries('the matrix & more', 'movie', 10)
    await getPlexWebhookDedupeEntries('', undefined, 0)

    expect(requests.sent.map((request) => request.call)).toEqual([
      `get ${BASE}/webhook-dedupe/entries?q=dark&limit=25`,
      `get ${BASE}/webhook-dedupe/entries?q=the+matrix+%26+more&limit=10&media_type=movie`,
      `get ${BASE}/webhook-dedupe/entries?q=&limit=0`,
    ])
  })

  it('reads the upload cache and lists it a page at a time, with words to look for only when there are some', async () => {
    requests.answer = { entries_count: 0, total_library_refs: 0, total_edition_refs: 0, entries: [] }
    expect(await getAssetUploadCache()).toEqual(requests.answer)
    requests.answer = { query: '', total: 0, offset: 0, limit: 25, has_more: false, entries: [] }
    expect(await getAssetUploadCacheEntries()).toEqual(requests.answer)
    await getAssetUploadCacheEntries({ q: 'heat & more', limit: 50, offset: 0 })
    await getAssetUploadCacheEntries({ q: '', limit: 50, offset: 100 })
    await getAssetUploadCacheEntries({ offset: 5 })

    expect(requests.sent.map((request) => request.call)).toEqual([
      `get ${BASE}/upload-cache`,
      `get ${BASE}/upload-cache/entries`,
      `get ${BASE}/upload-cache/entries?q=heat+%26+more&limit=50&offset=0`,
      `get ${BASE}/upload-cache/entries?limit=50&offset=100`,
      `get ${BASE}/upload-cache/entries?offset=5`,
    ])
  })

  it('clears the whole upload cache, or one file of it', async () => {
    requests.answer = { success: true, removed: 2, cleared_file_path: null, entries_count: 0, total_library_refs: 0, total_edition_refs: 0, entries: [] }
    expect(await clearAssetUploadCache()).toEqual(requests.answer)
    await clearAssetUploadCache({ file_path: '/posters/Heat (1995).jpg' })

    expect(requests.sent).toEqual([
      { call: `post ${BASE}/upload-cache/clear`, body: undefined },
      { call: `post ${BASE}/upload-cache/clear`, body: { file_path: '/posters/Heat (1995).jpg' } },
    ])
  })
})
