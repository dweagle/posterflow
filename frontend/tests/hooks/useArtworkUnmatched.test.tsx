import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, renderHook } from '@testing-library/react'
import { useArtworkUnmatched } from '../../src/hooks/useArtworkUnmatched'

type TestJob = { id: number; job_type: string; status: string }

const mocks = vi.hoisted(() => ({ jobs: [] as TestJob[], getArtworkUnmatchedStats: vi.fn() }))

vi.mock('../../src/contexts/AppEventsContext', () => ({
  useAppEvents: () => ({ jobs: mocks.jobs }),
}))

vi.mock('../../src/api/client', () => ({
  getArtworkUnmatchedStats: mocks.getArtworkUnmatchedStats,
}))

// Shows the hook one job at work, then the same job with its last status
const watchUntil = (jobType: string, status: string) => {
  mocks.jobs = []
  const { rerender } = renderHook(() => useArtworkUnmatched('logo'))
  mocks.jobs = [{ id: 7, job_type: jobType, status: 'running' }]
  rerender()
  mocks.jobs = [{ id: 7, job_type: jobType, status }]
  rerender()
}

beforeEach(() => {
  mocks.getArtworkUnmatchedStats.mockResolvedValue({})
})

afterEach(() => {
  vi.clearAllMocks()
  cleanup()
})

describe('useArtworkUnmatched', () => {
  it.each(['completed', 'failed', 'cancelled'])('reads the stats again when the detection is %s', (status) => {
    watchUntil('unmatched_assets', status)

    expect(mocks.getArtworkUnmatchedStats).toHaveBeenCalledTimes(2)
  })

  it('reads the stats once while the detection is still at work', () => {
    watchUntil('unmatched_assets', 'running')

    expect(mocks.getArtworkUnmatchedStats).toHaveBeenCalledTimes(1)
  })

  it('does not read them again for another kind of job', () => {
    watchUntil('sync_all', 'cancelled')

    expect(mocks.getArtworkUnmatchedStats).toHaveBeenCalledTimes(1)
  })
})
