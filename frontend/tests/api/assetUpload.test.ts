import { describe, expect, it } from 'vitest'
import {
  getAssetUploadLibraryOverrideSettings,
  getPlexManualSettings,
  getPlexWebhookSettings,
  getPlexWebhookToken,
  regeneratePlexWebhookToken,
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
