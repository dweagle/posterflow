import { describe, expect, it } from 'vitest'
import { startAssetRename } from '../../src/api/assetManager'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the Asset Renamer start sends', () => {
  it('starts a real run unless a dry run is asked for', async () => {
    const started = { jobs: [{ job_id: 7, type: 'assets' }], job_id: 7, status: 'queued', message: 'Asset rename queued (posters)' }
    requests.answer = started
    expect(await startAssetRename()).toEqual(started)
    await startAssetRename(true)

    expect(requests.sent).toEqual([
      { call: 'post /api/posterflow/asset-rename', body: { dry_run: false } },
      { call: 'post /api/posterflow/asset-rename', body: { dry_run: true } },
    ])
  })
})
