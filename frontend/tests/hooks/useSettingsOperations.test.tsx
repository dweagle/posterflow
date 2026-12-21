import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useSettingsOperations } from '../../src/hooks/useSettingsOperations'

const cleanupDatabaseMock = vi.hoisted(() => vi.fn())
const getDatabaseStatsMock = vi.hoisted(() => vi.fn())

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  cleanupDatabase: (...args: unknown[]) => cleanupDatabaseMock(...args),
  getDatabaseStats: (...args: unknown[]) => getDatabaseStatsMock(...args),
}))

afterEach(() => {
  cleanup()
  cleanupDatabaseMock.mockReset()
  getDatabaseStatsMock.mockReset()
})

describe('useSettingsOperations database cleanup', () => {
  it('says how many records the cleanup removed, then reads the counts again', async () => {
    // The cleanup route's answer, as the backend sends it
    cleanupDatabaseMock.mockResolvedValue({
      success: true,
      deleted_count: 3,
      poster_records_deleted: 2,
      artwork_records_deleted: 1,
      deleted_ids: [4, 9, 2],
      by_location: { other: 2, artwork: 1 },
      drive_counters_refreshed: 1,
      message: 'Successfully deleted 3 orphaned records (2 poster, 1 artwork)',
    })
    getDatabaseStatsMock.mockResolvedValue({ total_records: 10, orphaned_count: 0, by_location: {}, by_drive: {}, would_delete: 0, orphaned_records: [] })
    const showToast = vi.fn()
    const { result } = renderHook(() => useSettingsOperations({ showToast }))

    await act(async () => {
      await result.current.handleDatabaseCleanup()
    })

    expect(showToast.mock.calls).toEqual([['Successfully cleaned 3 orphaned records', 'success']])
    expect(result.current.databaseStats?.orphaned_count).toBe(0)
  })
})
