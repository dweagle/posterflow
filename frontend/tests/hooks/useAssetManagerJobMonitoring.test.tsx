import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, renderHook } from '@testing-library/react'
import { useAssetManagerJobMonitoring } from '../../src/hooks/useAssetManagerJobMonitoring'

type TestJob = { id: number; job_type: string; status: string }

const mocks = vi.hoisted(() => ({ jobs: [] as TestJob[] }))

vi.mock('../../src/contexts/AppEventsContext', () => ({
  useAppEvents: () => ({ jobs: mocks.jobs }),
}))

const setFlowRunning = vi.fn()
const setDetectingUnmatched = vi.fn()
const refreshStats = vi.fn(async () => {})
const showToast = vi.fn()

// Watches one running job of a kind, then hands the hook the job's last status
const watchUntil = (jobType: string, status: string, tracked: number | null = 7) => {
  const trackedWorkflowJobRef = { current: jobType === 'workflow' ? tracked : null }
  const trackedUnmatchedJobRef = { current: jobType === 'unmatched_assets' ? tracked : null }
  mocks.jobs = [{ id: 7, job_type: jobType, status: 'running' }]
  const { rerender } = renderHook(() =>
    useAssetManagerJobMonitoring({ trackedWorkflowJobRef, trackedUnmatchedJobRef, setFlowRunning, setDetectingUnmatched, refreshStats, showToast }),
  )
  mocks.jobs = [{ id: 7, job_type: jobType, status }]
  rerender()
  return { trackedWorkflowJobRef, trackedUnmatchedJobRef }
}

afterEach(() => {
  vi.clearAllMocks()
  cleanup()
})

describe('useAssetManagerJobMonitoring', () => {
  it.each([
    ['completed', 'Workflow completed successfully', 'success'],
    ['failed', 'Workflow failed. Check Job Logs for details.', 'error'],
    ['cancelled', 'Workflow stopped', 'info'],
  ])('frees the Run Workflow button when the workflow is %s', (status, message, type) => {
    const { trackedWorkflowJobRef } = watchUntil('workflow', status)

    expect(setFlowRunning).toHaveBeenCalledExactlyOnceWith(false)
    expect(trackedWorkflowJobRef.current).toBeNull()
    expect(showToast).toHaveBeenCalledExactlyOnceWith(message, type)
  })

  it.each([
    ['completed', 'Unmatched detection completed!', 'success', 1],
    ['failed', 'Unmatched detection failed. Check logs for details.', 'error', 0],
    ['cancelled', 'Unmatched detection stopped', 'info', 0],
  ])('frees the detection button when the detection is %s', (status, message, type, refreshes) => {
    const { trackedUnmatchedJobRef } = watchUntil('unmatched_assets', status)

    expect(setDetectingUnmatched).toHaveBeenCalledExactlyOnceWith(false)
    expect(trackedUnmatchedJobRef.current).toBeNull()
    expect(showToast).toHaveBeenCalledExactlyOnceWith(message, type)
    expect(refreshStats).toHaveBeenCalledTimes(refreshes)
  })

  it('leaves the buttons alone while the job is still at work', () => {
    const { trackedWorkflowJobRef } = watchUntil('workflow', 'running')

    expect(setFlowRunning).not.toHaveBeenCalled()
    expect(trackedWorkflowJobRef.current).toBe(7)
    expect(showToast).not.toHaveBeenCalled()
  })

  it('ignores a job the page did not start', () => {
    watchUntil('workflow', 'cancelled', null)
    watchUntil('unmatched_assets', 'cancelled', 8)

    expect(setFlowRunning).not.toHaveBeenCalled()
    expect(setDetectingUnmatched).not.toHaveBeenCalled()
    expect(showToast).not.toHaveBeenCalled()
  })
})
