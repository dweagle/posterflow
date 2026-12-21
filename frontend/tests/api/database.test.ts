import { describe, expect, it } from 'vitest'
import { cleanupDatabase, getDatabaseStats } from '../../src/api/maintenance'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the database cleanup calls send', () => {
  it('asks for every record whose file is gone, and cleans up only with a yes', async () => {
    const preview = {
      total_records: 3,
      orphaned_count: 1,
      by_location: { Maker: 1 },
      by_drive: { Maker: 1 },
      would_delete: 1,
      orphaned_records: [{
        id: 2, asset_type: 'poster', file_name: 'gone.jpg', file_path: '/no/such/Movies/gone.jpg', drive_id: 'drv-1',
        drive_name: 'Maker', reason: 'File deleted from disk', downloaded_at: '2026-02-15T10:00:00+00:00', last_processed: null,
      }],
      sample_records: null,
    }
    requests.answer = preview
    expect(await getDatabaseStats()).toEqual(preview)

    const done = {
      success: true, deleted_count: 1, poster_records_deleted: 1, artwork_records_deleted: 0, deleted_ids: [2],
      by_location: { other: 1 }, drive_counters_refreshed: 1, message: 'Successfully deleted 1 orphaned records (1 poster, 0 artwork)',
    }
    requests.answer = done
    expect(await cleanupDatabase()).toEqual(done)

    expect(requests.sent).toEqual([
      { call: 'get /api/database/cleanup/preview?full=true', body: undefined },
      { call: 'post /api/database/cleanup/execute?confirm=true', body: undefined },
    ])
  })
})
