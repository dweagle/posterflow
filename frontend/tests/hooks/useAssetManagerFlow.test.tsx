import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useAssetManagerFlow } from '../../src/hooks/useAssetManagerFlow'

const mocks = vi.hoisted(() => ({ getJobs: vi.fn() }))

vi.mock('../../src/api/client', () => ({
  getJobs: mocks.getJobs,
  createWorkflow: vi.fn(),
  deleteWorkflow: vi.fn(),
  listWorkflows: vi.fn(),
  runFlow: vi.fn(),
  updateWorkflow: vi.fn(),
  getMakerIdarrConfig: vi.fn(),
  getApiErrorMessage: vi.fn(() => 'error'),
}))

const check = async (jobs: Array<{ id: number; job_type: string; status: string }>) => {
  mocks.getJobs.mockResolvedValue(jobs)
  const trackedWorkflowJobRef = { current: null as number | null }
  const { result } = renderHook(() => useAssetManagerFlow({ setSaving: vi.fn(), showToast: vi.fn(), trackedWorkflowJobRef }))
  await act(async () => {
    await result.current.checkActiveWorkflow()
  })
  return { flowRunning: result.current.flowRunning, tracked: trackedWorkflowJobRef.current }
}

afterEach(() => {
  vi.clearAllMocks()
  cleanup()
})

describe('useAssetManagerFlow checkActiveWorkflow', () => {
  it.each(['running', 'pending'])('counts a %s workflow as running and follows it', async (status) => {
    const found = await check([{ id: 3, job_type: 'sync_all', status: 'running' }, { id: 4, job_type: 'workflow', status }])

    expect(found).toEqual({ flowRunning: true, tracked: 4 })
  })

  it.each(['completed', 'failed', 'cancelled'])('does not count a %s workflow', async (status) => {
    const found = await check([{ id: 3, job_type: 'sync_all', status: 'running' }, { id: 4, job_type: 'workflow', status }])

    expect(found).toEqual({ flowRunning: false, tracked: null })
  })
})
