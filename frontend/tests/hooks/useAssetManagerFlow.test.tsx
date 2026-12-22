import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { useAssetManagerFlow } from '../../src/hooks/useAssetManagerFlow'
import type { Workflow } from '../../src/api/client'

const mocks = vi.hoisted(() => ({ getJobs: vi.fn(), listWorkflows: vi.fn(), runFlow: vi.fn() }))

vi.mock('../../src/api/client', () => ({
  getJobs: mocks.getJobs,
  createWorkflow: vi.fn(),
  deleteWorkflow: vi.fn(),
  listWorkflows: mocks.listWorkflows,
  runFlow: mocks.runFlow,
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

describe('useAssetManagerFlow handleRunFlow', () => {
  const nightly: Workflow = {
    id: 7,
    name: 'Nightly',
    is_default: true,
    config: {
      idarr: { enabled: false, stop_on_error: false, scope_indices: [], sync_after_run: false },
      sync_drives: { enabled: true, stop_on_error: true, posters: true, artwork: false },
      rename_assets: { enabled: true, stop_on_error: true },
      detect_unmatched: { enabled: true, stop_on_error: true },
      border_replacer: { enabled: false, stop_on_error: true },
      asset_upload: { enabled: false, stop_on_error: false },
      cleanup_assets: { enabled: true, delete_unknown: false },
    },
  }

  it('starts the picked workflow and keeps the job it was queued as', async () => {
    const started = { success: true, job_id: 41, status: 'pending', message: 'Workflow queued in background.' }
    mocks.listWorkflows.mockResolvedValue([nightly])
    mocks.runFlow.mockResolvedValue(started)
    const trackedWorkflowJobRef = { current: null as number | null }
    const { result } = renderHook(() => useAssetManagerFlow({ setSaving: vi.fn(), showToast: vi.fn(), trackedWorkflowJobRef }))

    await act(async () => {
      await result.current.fetchFlowConfig()
    })
    expect(result.current.flowResult).toBeNull()
    await act(async () => {
      await result.current.handleRunFlow(true)
    })

    expect(mocks.runFlow).toHaveBeenCalledWith({ dry_run: true, workflow_id: 7 })
    expect(result.current.flowResult).toEqual(started)
    expect(result.current.flowRunning).toBe(true)
    expect(trackedWorkflowJobRef.current).toBe(41)
  })
})
