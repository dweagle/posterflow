import { useEffect, useRef } from 'react'
import { useAppEvents } from '../contexts/AppEventsContext'
import { jobHasEnded } from '../utils/jobStatuses'

interface UseAssetManagerJobMonitoringOptions {
  trackedWorkflowJobRef: React.MutableRefObject<number | null>
  trackedUnmatchedJobRef: React.MutableRefObject<number | null>
  setFlowRunning: (running: boolean) => void
  setDetectingUnmatched: (detecting: boolean) => void
  refreshStats: () => Promise<void>
  showToast: (message: string, type?: 'success' | 'error' | 'info') => void
}

export function useAssetManagerJobMonitoring({
  trackedWorkflowJobRef,
  trackedUnmatchedJobRef,
  setFlowRunning,
  setDetectingUnmatched,
  refreshStats,
  showToast,
}: UseAssetManagerJobMonitoringOptions) {
  const { jobs } = useAppEvents()
  const lastJobStatusRef = useRef<{ [key: string]: string }>({})
  const refreshStatsRef = useRef(refreshStats)
  const showToastRef = useRef(showToast)

  useEffect(() => {
    refreshStatsRef.current = refreshStats
  }, [refreshStats])

  useEffect(() => {
    showToastRef.current = showToast
  }, [showToast])

  useEffect(() => {
    jobs.forEach((job) => {
      const jobKey = `${job.job_type}_${job.id}`
      // Over, however it went: completed, failed or stopped
      const justEnded = jobHasEnded(job.status) && lastJobStatusRef.current[jobKey] !== job.status

      if (justEnded && trackedWorkflowJobRef.current === job.id && job.job_type === 'workflow') {
        setFlowRunning(false)
        trackedWorkflowJobRef.current = null
        if (job.status === 'completed') {
          showToastRef.current('Workflow completed successfully', 'success')
        } else if (job.status === 'failed') {
          showToastRef.current('Workflow failed. Check Job Logs for details.', 'error')
        } else {
          showToastRef.current('Workflow stopped', 'info')
        }
      }

      if (justEnded && trackedUnmatchedJobRef.current === job.id && job.job_type === 'unmatched_assets') {
        setDetectingUnmatched(false)
        trackedUnmatchedJobRef.current = null
        if (job.status === 'completed') {
          refreshStatsRef.current()
          showToastRef.current('Unmatched detection completed!', 'success')
        } else if (job.status === 'failed') {
          showToastRef.current('Unmatched detection failed. Check logs for details.', 'error')
        } else {
          showToastRef.current('Unmatched detection stopped', 'info')
        }
      }

      lastJobStatusRef.current[jobKey] = job.status
    })
  }, [jobs, setDetectingUnmatched, setFlowRunning, trackedUnmatchedJobRef, trackedWorkflowJobRef])
}
