import { useState, useEffect, useLayoutEffect, useRef, type CSSProperties } from 'react'
import { useHiddenPosterStyles } from '../hooks/useHiddenPosterStyles'
import { getStats, Stats, getSchedules, Schedule, getDrives, Drive, runFlow, runBorderReplacer, startUnmatchedDetection, startPosterRename, getPosterConfig, getApiErrorMessage, getRecentSyncedPosters, getRecentSyncedArtwork, RecentSyncedPoster, getMakerIdarrConfig, MakerIdarrSyncTarget, getPosterActivityStats, PosterActivityStats, formatJobType, cancelJob, getArtworkUnmatchedStats, type ArtworkUnmatchedStats, type ArtworkUnmatchedScope, type UnmatchedStats, type Job } from '../api/client'
import { describeToolSchedule, getTools, type ToolInfo } from '../api/tools'
import { useNavigate } from 'react-router-dom'
import { Play, Waves, AlertCircle, FolderSync, ChevronLeft, ChevronRight, ListOrdered, RefreshCw, X, CircleStop } from 'lucide-react'
import { useToast } from '../components/Toast'
import ConfirmDialog from '../components/ConfirmDialog'
import { useAppEvents } from '../contexts/AppEventsContext'
import { formatDateTime, formatNextRun } from '../utils/datetime'
import './Dashboard.css'

// Coverage card scopes — posters stays the default; the rest are the artwork types.
type CoverageScope = 'posters' | ArtworkUnmatchedScope
const COVERAGE_SCOPES: { key: CoverageScope; label: string; title: string; noun: string }[] = [
  { key: 'posters', label: 'Posters', title: 'Poster Coverage', noun: 'posters' },
  { key: 'logo', label: 'Logos', title: 'Logo Coverage', noun: 'logos' },
  { key: 'background', label: 'Backgrounds', title: 'Background Coverage', noun: 'backgrounds' },
  { key: 'squareart', label: 'Square Art', title: 'Square Art Coverage', noun: 'square art' },
  { key: 'card', label: 'Episode Cards', title: 'Episode Card Coverage', noun: 'episode cards' },
]

// Thumb shape per scope. Every scope's row is exactly one poster thumb tall (--row-h in Dashboard.css);
// a page holds the nearest whole number of thumbs of this aspect at that height, stretched to fill
// the track, so cover crops a few percent and contain letterboxes a little.
const CAROUSEL_LAYOUT: Record<CoverageScope, { aspect: [number, number]; fit: 'cover' | 'contain'; lightboxMax: string }> = {
  posters: { aspect: [2, 3], fit: 'cover', lightboxMax: '340px' },
  logo: { aspect: [16, 9], fit: 'contain', lightboxMax: '720px' },
  background: { aspect: [16, 9], fit: 'cover', lightboxMax: '720px' },
  squareart: { aspect: [1, 1], fit: 'cover', lightboxMax: '420px' },
  card: { aspect: [16, 9], fit: 'cover', lightboxMax: '720px' },
}

// Drive-sync jobs use dynamic type strings (see backend models/job.py job_type_sync_* helpers
// and the "Artwork Sync" jobs in api/artwork_drives.py)
const isDriveSyncJobType = (jobType: string): boolean =>
  jobType === 'gdrive_sync' ||
  jobType === 'sync' ||
  jobType.startsWith('Sync: ') ||
  jobType.startsWith('Sync All') ||
  jobType.startsWith('Sync Group') ||
  jobType.startsWith('Artwork Sync')

function Dashboard() {
  const hiddenStyles = useHiddenPosterStyles()
  const SETTINGS_TAB_STORAGE_KEY = 'posterflow.settings.activeTab'
  const navigate = useNavigate()
  const { jobs, unmatchedStats } = useAppEvents()
  const [stats, setStats] = useState<Stats | null>(null)
  const [schedules, setSchedules] = useState<Schedule[]>([])
  const [tools, setTools] = useState<ToolInfo[]>([])  // for the Tool schedules' summaries
  const [recentItems, setRecentItems] = useState<Partial<Record<CoverageScope, RecentSyncedPoster[]>>>({})
  const [recentRefreshTick, setRecentRefreshTick] = useState(0)
  const [posterFilter, setPosterFilter] = useState<'all' | 'movie' | 'season' | 'collection'>('all')
  const [carouselPage, setCarouselPage] = useState(0)
  const [windowWidth, setWindowWidth] = useState(window.innerWidth)
  const [trackGeometry, setTrackGeometry] = useState({ width: 0, gap: 8 })
  const carouselClipRef = useRef<HTMLDivElement | null>(null)
  const [expandedPoster, setExpandedPoster] = useState<RecentSyncedPoster | null>(null)
  const [drives, setDrives] = useState<Drive[]>([])
  const [idarrTargets, setIdarrTargets] = useState<MakerIdarrSyncTarget[]>([])
  const [activityStats, setActivityStats] = useState<PosterActivityStats | null>(null)
  const [flowRunning, setFlowRunning] = useState(false)
  const [borderRunning, setBorderRunning] = useState(false)
  const [unmatchedRunning, setUnmatchedRunning] = useState(false)
  const [artworkUnmatched, setArtworkUnmatched] = useState<ArtworkUnmatchedStats | null>(null)
  const [coverageScope, setCoverageScope] = useState<CoverageScope>('posters')
  const [renameRunning, setRenameRunning] = useState(false)
  const [queuePopoverOpen, setQueuePopoverOpen] = useState(false)
  const [displayJobProgress, setDisplayJobProgress] = useState(0)
  const [jobToStop, setJobToStop] = useState<Job | null>(null)
  const [stoppingJobId, setStoppingJobId] = useState<number | null>(null)
  const [hoveredSchedule, setHoveredSchedule] = useState<{ data: Schedule; rect: DOMRect } | null>(null)
  const scheduleHoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const lastDisplayJobIdRef = useRef<number | null>(null)
  const lastSyncJobStatusRef = useRef<Record<string, string>>({})
  const { showToast } = useToast()

  const formatPercent = (percent: number): string => {
    if (percent === 100) return '100.0'
    if (percent >= 99.95) return percent.toFixed(2)
    return percent.toFixed(1)
  }

  useEffect(() => {
    fetchStats()
    fetchSchedules()
    fetchToolLabels()
    fetchDrives()
    fetchIdarrTargets()
    fetchActivityStats()
    getArtworkUnmatchedStats().then(setArtworkUnmatched).catch(() => {})
    return undefined
  }, [])

  // The carousel follows the coverage scope; the tick re-fetches on manual refresh or a finished sync
  useEffect(() => {
    fetchRecentItems(coverageScope)
  }, [coverageScope, recentRefreshTick])

  // Refresh the recently-synced carousel when a workflow or drive sync finishes
  useEffect(() => {
    let shouldRefresh = false
    let shouldRefreshArtwork = false
    jobs.forEach(job => {
      const key = `${job.job_type}_${job.id}`
      const previousStatus = lastSyncJobStatusRef.current[key]
      const isTerminal = job.status === 'completed' || job.status === 'failed'
      if (isTerminal && previousStatus && previousStatus !== job.status) {
        if (job.job_type === 'Poster Workflow' || isDriveSyncJobType(job.job_type)) {
          shouldRefresh = true
        }
        // The unified detection refreshes artwork coverage too.
        if (job.job_type === 'Poster Workflow' || job.job_type === 'Unmatched Detection') {
          shouldRefreshArtwork = true
        }
      }
      lastSyncJobStatusRef.current[key] = job.status
    })
    if (shouldRefresh) {
      setRecentRefreshTick(t => t + 1)
    }
    if (shouldRefreshArtwork) {
      getArtworkUnmatchedStats().then(setArtworkUnmatched).catch(() => {})
    }
  }, [jobs])

  const runWithLoadingState = async (
    setLoadingState: (value: boolean) => void,
    action: () => Promise<void>
  ) => {
    setLoadingState(true)
    try {
      await action()
    } finally {
      setLoadingState(false)
    }
  }

  const fetchWithLogging = async (action: () => Promise<void>, errorMessage: string) => {
    try {
      await action()
    } catch (error) {
      console.error(errorMessage, error)
    }
  }

  const fetchStats = async () => {
    await fetchWithLogging(async () => {
      const data = await getStats()
      setStats(data)
    }, 'Error fetching stats:')
  }

  const fetchSchedules = async () => {
    await fetchWithLogging(async () => {
      const data = await getSchedules()
      setSchedules(data)
    }, 'Error fetching schedules:')
  }

  const fetchToolLabels = async () => {
    await fetchWithLogging(async () => {
      const { groups } = await getTools()
      setTools(groups.flatMap((g) => g.tools))
    }, 'Error fetching tools:')
  }

  const fetchDrives = async () => {
    await fetchWithLogging(async () => {
      const data = await getDrives()
      setDrives(data)
    }, 'Error fetching drives:')
  }

  const fetchIdarrTargets = async () => {
    await fetchWithLogging(async () => {
      const config = await getMakerIdarrConfig()
      const targets = Array.isArray(config.sync_targets) ? config.sync_targets : []
      setIdarrTargets(targets)
    }, 'Error fetching IDarr targets:')
  }

  const fetchRecentItems = async (scope: CoverageScope) => {
    await fetchWithLogging(async () => {
      const data = scope === 'posters' ? await getRecentSyncedPosters(100) : await getRecentSyncedArtwork(scope, 100)
      setRecentItems(prev => ({ ...prev, [scope]: data.items }))
    }, `Error fetching recent ${scope}:`)
  }

  const fetchActivityStats = async () => {
    await fetchWithLogging(async () => {
      const data = await getPosterActivityStats()
      setActivityStats(data)
    }, 'Error fetching activity stats:')
  }

  const handleRunFlow = async () => {
    await runWithLoadingState(setFlowRunning, async () => {
      try {
        showToast('Starting workflow...', 'info')
        const result = await runFlow()
        if (result.success && result.job_id) {
          showToast('Workflow started! Check Job Logs for progress.', 'success')
        }
      } catch (error) {
        console.error('Error running flow:', error)
        showToast(getApiErrorMessage(error, 'Failed to start workflow'), 'error')
      }
    })
  }

  const handleRunBorderReplacer = async () => {
    await runWithLoadingState(setBorderRunning, async () => {
      try {
        const result = await runBorderReplacer()
        if (result.success) {
          showToast(`Border replacer started (Job ID: ${result.job_id})`, 'success')
        }
      } catch (error) {
        console.error('Error running border replacer:', error)
        showToast(getApiErrorMessage(error, 'Failed to start border replacer'), 'error')
      }
    })
  }

  const handleRunUnmatched = async () => {
    await runWithLoadingState(setUnmatchedRunning, async () => {
      try {
        const result = await startUnmatchedDetection()
        if (result.job_id) {
          showToast('Unmatched detection started!', 'success')
        }
      } catch (error) {
        console.error('Error starting unmatched detection:', error)
        showToast(getApiErrorMessage(error, 'Failed to start detection'), 'error')
      }
    })
  }

  const handleRunPosterRename = async () => {
    await runWithLoadingState(setRenameRunning, async () => {
      try {
        const config = await getPosterConfig()
        const result = await startPosterRename(config)
        if (result.job_id) {
          showToast('Asset Renamer started!', 'success')
        }
      } catch (error) {
        console.error('Error starting Asset Renamer:', error)
        showToast(getApiErrorMessage(error, 'Failed to start Asset Renamer'), 'error')
      }
    })
  }


  const formatTimeValue = (value: string) => {
    const normalized = value.trim()
    if (!normalized) return ''

    const match = normalized.match(/^(\d{1,2}):(\d{2})$/)
    if (!match) {
      return normalized
    }

    const hour = Number(match[1])
    const minute = Number(match[2])

    if (Number.isNaN(hour) || Number.isNaN(minute) || hour < 0 || hour > 23 || minute < 0 || minute > 59) {
      return normalized
    }

    const meridiem = hour >= 12 ? 'PM' : 'AM'
    const hour12 = hour % 12 || 12
    return `${hour12}:${String(minute).padStart(2, '0')} ${meridiem}`
  }

  const formatTimes = (value: string) => {
    return value
      .split(',')
      .map(time => formatTimeValue(time))
      .filter(Boolean)
      .join(', ')
  }

  const getScheduleCadence = (schedule: Schedule) => {
    if (!schedule.enabled) {
      return 'Disabled'
    }

    const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
    const scheduleValue = schedule.schedule_value || ''

    switch (schedule.schedule_type) {
      case 'hourly': {
        const minute = scheduleValue || '0'
        const paddedMinute = minute.padStart(2, '0')
        return `Every hour at :${paddedMinute}`
      }
      case 'daily': {
        if (!scheduleValue) return 'Daily'
        return `Daily at ${formatTimeValue(scheduleValue)}`
      }
      case 'multiple_daily': {
        if (!scheduleValue) return 'Daily'
        return `Daily at ${formatTimes(scheduleValue)}`
      }
      case 'weekly': {
        if (!scheduleValue) return 'Weekly'
        const parts = scheduleValue.split(':')
        const dayIndex = Number(parts[0])
        const dayName = Number.isNaN(dayIndex) ? parts[0] : (dayNames[dayIndex] || parts[0])
        const times = formatTimes(parts.slice(1).join(':'))
        return times ? `${dayName} at ${times}` : `${dayName}`
      }
      case 'multiple_days': {
        if (!scheduleValue) return 'Multiple days'
        const daySchedules = scheduleValue
          .split('|')
          .map(segment => segment.trim())
          .filter(Boolean)
          .map(segment => {
            const parts = segment.split(':')
            const dayIndex = Number(parts[0])
            const dayName = Number.isNaN(dayIndex) ? parts[0] : (dayNames[dayIndex] || parts[0])
            const times = formatTimes(parts.slice(1).join(':'))
            return times ? `${dayName} ${times}` : dayName
          })

        return daySchedules.length > 0 ? daySchedules.join(' · ') : 'Multiple days'
      }
      case 'monthly': {
        if (!scheduleValue) return 'Monthly'
        const parts = scheduleValue.split(':')
        const dayOfMonth = parts[0]
        const times = formatTimes(parts.slice(1).join(':'))
        return times ? `Day ${dayOfMonth} at ${times}` : `Day ${dayOfMonth}`
      }
      case 'cron':
        return scheduleValue ? `Cron: ${scheduleValue}` : 'Cron schedule'
      default:
        return scheduleValue || 'Not configured'
    }
  }

  const getScheduleTaskLabel = (jobType: string) => formatJobType(jobType)

  const isSyncSchedule = (jobType: string) => jobType === 'gdrive_sync' || jobType === 'sync'
  const isIdarrSchedule = (jobType: string) => jobType === 'idarr'

  const getDriveScope = (driveId: number | null, driveGroup: string | null) => {
    if (driveId !== null) {
      const drive = drives.find(d => d.id === driveId)
      if (drive) {
        return drive.display_name || drive.name
      }
      if (driveGroup) {
        return `All ${driveGroup}`
      }
      return 'All Subscribed Drives'
    }
    if (driveGroup) return `All ${driveGroup}`
    return 'All Subscribed Drives'
  }

  const getIdarrScope = (driveGroup: string | null) => {
    const rawScope = String(driveGroup || '').trim()
    if (!rawScope.startsWith('idarr_target_')) {
      return 'IDarr Default Target'
    }

    const index = Number(rawScope.replace('idarr_target_', ''))
    if (Number.isNaN(index) || index < 0) {
      return 'IDarr Default Target'
    }

    const target = idarrTargets[index]
    if (!target) {
      return `Target ${index + 1}`
    }

    const label = String(target.label || '').trim()
    return label || `Target ${index + 1}`
  }

  const getScheduleScope = (schedule: Schedule) => {
    if (isSyncSchedule(schedule.job_type)) {
      return getDriveScope(schedule.drive_id, schedule.drive_group)
    }
    if (isIdarrSchedule(schedule.job_type)) {
      return getIdarrScope(schedule.drive_group)
    }
    if (schedule.job_type === 'tools') {
      return describeToolSchedule(schedule.job_config, tools)
    }
    return null
  }

  const truncateText = (value: string, maxLength: number) => {
    const normalized = String(value || '')
    if (normalized.length <= maxLength) {
      return normalized
    }
    return `${normalized.slice(0, maxLength)}…`
  }

  const getStatusColor = (status: string) => {
    switch (status) {
      case 'running': return 'var(--color-accent)'
      case 'pending': return 'var(--color-warning-strong)'
      case 'completed': return 'var(--color-success)'
      case 'failed': return 'var(--color-danger)'
      case 'cancelled': return 'var(--color-text-dim)'
      default: return 'var(--color-text-secondary)'
    }
  }

  const handleStopJob = async (job: Job) => {
    setStoppingJobId(job.id)
    try {
      await cancelJob(job.id)
      showToast(`Stopping ${formatJobType(job.job_type)}…`, 'success')
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to stop job'), 'error')
      setStoppingJobId(null)
    }
  }

  const getRecentPosterImageUrl = (poster: RecentSyncedPoster, thumbWidth?: number) => {
    const versionToken = poster.downloaded_at || String((poster as { file_mtime?: number }).file_mtime || poster.id)
    const thumbParam = thumbWidth ? `&w=${thumbWidth}` : ''
    return `${poster.image_url}?v=${encodeURIComponent(versionToken)}${thumbParam}`
  }

  const getPosterMediaType = (poster: RecentSyncedPoster): 'season' | 'collection' | 'movie' => {
    const name = poster.file_name
    if (/season\s*\d+|specials/i.test(name)) return 'season'
    if (!/\(\d{4}\)/.test(name)) return 'collection'
    return 'movie'
  }

  useEffect(() => {
    const onResize = () => setWindowWidth(window.innerWidth)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const recentPosters = recentItems[coverageScope] ?? []
  const carouselLayout = CAROUSEL_LAYOUT[coverageScope]
  const filteredPosters = posterFilter === 'all'
    ? recentPosters
    : recentPosters.filter(p => getPosterMediaType(p) === posterFilter)

  // A scope shows placeholder thumbs until its first load lands, so the card keeps its height.
  // The clip only exists while the row shows; its width decides how many artwork thumbs share a page.
  const scopeLoaded = recentItems[coverageScope] !== undefined
  const showCarousel = filteredPosters.length > 0 || !scopeLoaded
  useLayoutEffect(() => {
    const clip = carouselClipRef.current
    if (!clip || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => {
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
      const next = { width: entry.contentRect.width, gap: rem * 0.5 }
      setTrackGeometry(prev => (prev.width === next.width && prev.gap === next.gap ? prev : next))
    })
    observer.observe(clip)
    return () => observer.disconnect()
  }, [showCarousel])

  // Mirrors --row-h in Dashboard.css: the poster count per breakpoint fixes the row height, and an
  // artwork page holds the nearest whole number of poster-height thumbs of its aspect.
  const postersPerPage = windowWidth <= 550 ? 2 : windowWidth <= 980 ? 5 : 10
  const { width: trackWidth, gap } = trackGeometry
  const rowHeight = (trackWidth - (postersPerPage - 1) * gap) / postersPerPage * 1.5
  const [aspectW, aspectH] = carouselLayout.aspect
  const itemsPerPage = coverageScope === 'posters'
    ? postersPerPage
    : Math.max(1, Math.round((trackWidth + gap) / (rowHeight * aspectW / aspectH + gap)))
  const totalPages = Math.ceil(filteredPosters.length / itemsPerPage)
  const clampedPage = Math.min(carouselPage, Math.max(0, totalPages - 1))
  const pagePosters = filteredPosters.slice(clampedPage * itemsPerPage, (clampedPage + 1) * itemsPerPage)
  // Paging wraps: past the last page returns to the first and vice versa
  const goCarouselPage = (dir: 'prev' | 'next') => {
    if (totalPages <= 1) return
    setCarouselPage(p => {
      const current = Math.min(p, totalPages - 1)
      return dir === 'prev' ? (current - 1 + totalPages) % totalPages : (current + 1) % totalPages
    })
  }

  // Close lightbox on Escape
  useEffect(() => {
    if (!expandedPoster) return
    const handler = (e: KeyboardEvent) => { if (e.key === 'Escape') setExpandedPoster(null) }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [expandedPoster])

  const runningJobs = jobs
    .filter(job => job.status === 'running')
    .sort((a, b) => b.id - a.id)
  const queuedJobs = jobs
    .filter(job => job.status === 'pending')
    .sort((a, b) => a.id - b.id)
  const displayJob = runningJobs[0] || queuedJobs[0] || null

  // Coverage card: posters is front-and-center; the switch buttons swap in the artwork types.
  const activeScope = COVERAGE_SCOPES.find(s => s.key === coverageScope) ?? COVERAGE_SCOPES[0]
  const activeCoverage: UnmatchedStats | null = coverageScope === 'posters'
    ? (unmatchedStats ?? null)
    : (artworkUnmatched ? artworkUnmatched[coverageScope] ?? null : null)
  const coverageAvailable = Boolean(unmatchedStats?.last_run) || Boolean(artworkUnmatched?.last_run)
  const coverageRows = activeCoverage?.summary
    ? [
        { label: 'Movies', s: activeCoverage.summary.movies },
        { label: 'Series', s: activeCoverage.summary.series },
        { label: 'Seasons', s: activeCoverage.summary.seasons },
        { label: 'Collections', s: activeCoverage.summary.collections },
        { label: 'Episodes', s: activeCoverage.summary.episodes },
      ].filter((r): r is { label: string; s: NonNullable<typeof r.s> } => Boolean(r.s && r.s.total > 0))
    : []

  const sortedSchedules = [...schedules].sort((a, b) => {
    // Sort chronologically by next_run, nulls (disabled/no schedule) at end
    const aTime = a.next_run ? new Date(a.next_run).getTime() : Number.POSITIVE_INFINITY
    const bTime = b.next_run ? new Date(b.next_run).getTime() : Number.POSITIVE_INFINITY
    return aTime - bTime
  })

  useEffect(() => {
    if (!displayJob || displayJob.status !== 'running') {
      lastDisplayJobIdRef.current = null
      setDisplayJobProgress(0)
      return
    }

    const incomingProgress = Math.max(0, Math.min(100, Number(displayJob.progress || 0)))

    if (lastDisplayJobIdRef.current !== displayJob.id) {
      lastDisplayJobIdRef.current = displayJob.id
      setDisplayJobProgress(incomingProgress)
      return
    }

    setDisplayJobProgress(prev => Math.max(prev, incomingProgress))
  }, [displayJob?.id, displayJob?.status, displayJob?.progress])

  // Clear the "stopping" state once the stopped job has left the active view.
  useEffect(() => {
    if (stoppingJobId !== null && (!displayJob || displayJob.id !== stoppingJobId)) {
      setStoppingJobId(null)
    }
  }, [displayJob?.id, stoppingJobId])

  const driveCountsByType = drives.reduce(
    (acc, drive) => {
      const normalizedStyleType = String(drive.style_type || '').toUpperCase()
      const driveType = drive.is_custom
        ? 'custom'
        : normalizedStyleType === 'CL2K'
          ? 'cl2k'
          : normalizedStyleType === 'MM2K'
            ? 'mm2k'
            : 'custom'

      acc.all[driveType] += 1
      if (drive.subscribed) {
        acc.subscribed[driveType] += 1
      }

      return acc
    },
    {
      all: { cl2k: 0, mm2k: 0, custom: 0 },
      subscribed: { cl2k: 0, mm2k: 0, custom: 0 },
    }
  )

  const openSchedulingSettings = () => {
    localStorage.setItem(SETTINGS_TAB_STORAGE_KEY, 'scheduling')
    navigate('/settings')
  }

  return (
    <div className="page-container dashboard">
      <div className="page-header dashboard-header">
        <h1>Dashboard</h1>
        <div className="dashboard-header-actions">
          <button className="btn-toolbar quick-action-btn" onClick={handleRunFlow} disabled={flowRunning}>
            <Waves size={18} className="icon-workflow" />
            <span className="action-title">Run Workflow</span>
          </button>
          <button className="btn-toolbar quick-action-btn" onClick={handleRunPosterRename} disabled={renameRunning}>
            <FolderSync size={18} className="icon-rename" />
            <span className="action-title">Asset Renamer</span>
          </button>
          <button className="btn-toolbar quick-action-btn" onClick={handleRunBorderReplacer} disabled={borderRunning}>
            <Play size={18} className="icon-border" />
            <span className="action-title">Border Replacer</span>
          </button>
          <button className="btn-toolbar quick-action-btn" onClick={handleRunUnmatched} disabled={unmatchedRunning}>
            <AlertCircle size={18} className="icon-unmatched" />
            <span className="action-title">Detect Unmatched</span>
          </button>
        </div>
      </div>

      {coverageAvailable && (
        <div className="poster-coverage-card">
          <div className="coverage-tabs pf-subtabs" role="tablist" aria-label="Coverage type">
            {COVERAGE_SCOPES.map(s => (
              <button
                key={s.key}
                role="tab"
                aria-selected={coverageScope === s.key}
                className={`coverage-scope-btn ${coverageScope === s.key ? 'active' : ''}`}
                onClick={() => { setCoverageScope(s.key); setCarouselPage(0) }}
              >
                {s.label}
              </button>
            ))}
          </div>
          <div className="card-header">
            <div className="coverage-header-left">
              <h2>{activeScope.title}</h2>
              <p className="last-checked">
                {activeCoverage?.last_run ? `Last checked: ${formatDateTime(activeCoverage.last_run)}` : 'Not checked yet'}
              </p>
              {coverageScope === 'posters' && (activeCoverage?.summary?.grand_total?.attention ?? 0) > 0 && (
                <p className="coverage-attention" title="These items have a placed folder detection can't use: no year in the name, a stale id tag, or a name it can't look up.">
                  {activeCoverage!.summary.grand_total.attention} unmatched {activeCoverage!.summary.grand_total.attention === 1 ? 'item needs' : 'items need'} attention: a placed folder exists but its name keeps it unmatched. Open the Match Report on each for the fix.
                </p>
              )}
            </div>
            <div className="coverage-header-center">
              {activeCoverage?.summary && (
                <div className="coverage-total-inline">
                  <div className="total-percent">{formatPercent(activeCoverage.summary.grand_total.percent_complete)}%</div>
                  <div className="total-stats">
                    <span>{activeCoverage.summary.grand_total.total - activeCoverage.summary.grand_total.unmatched} / {activeCoverage.summary.grand_total.total} items</span>
                  </div>
                </div>
              )}
            </div>
            <div className="coverage-header-right">
              <button
                type="button"
                className="btn-secondary btn-sm view-details-link"
                onClick={() => navigate('/poster-manager', { state: { activeTab: 'unmatched', unmatchedScope: coverageScope } })}
              >
                View Details →
              </button>
            </div>
          </div>
          {coverageRows.length > 0 ? (
            <div className="coverage-grid">
              {coverageRows.map(r => (
                <div key={r.label} className="coverage-item">
                  <div className="coverage-label">{r.label}</div>
                  <div className="coverage-bar"><div className="coverage-fill" style={{ width: `${r.s.percent_complete}%` }} /></div>
                  <div className="coverage-stats">
                    <span className="matched">{r.s.total - r.s.unmatched} with {activeScope.noun}</span>
                    <span className="missing">{r.s.unmatched} missing</span>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="coverage-empty">
              No {activeScope.label.toLowerCase()} coverage yet — enable {activeScope.label} in the Asset Renamer's Include, then run Detect Unmatched.
            </div>
          )}
        </div>
      )}

      {/* Recently Synced Posters – full-width carousel */}
      {/* Poster lightbox */}
      {expandedPoster && (
        <div className="poster-lightbox-overlay" onClick={() => setExpandedPoster(null)}>
          <div
            className="poster-lightbox-content"
            style={{ '--lightbox-max': carouselLayout.lightboxMax } as CSSProperties}
            onClick={e => e.stopPropagation()}
          >
            <button
              type="button"
              className="poster-lightbox-close"
              onClick={() => setExpandedPoster(null)}
              aria-label="Close"
            >
              <X size={20} />
            </button>
            <img
              src={getRecentPosterImageUrl(expandedPoster)}
              alt={expandedPoster.file_name}
              className="poster-lightbox-img"
            />
            <div className="poster-lightbox-meta">
              <span className="poster-lightbox-name">{expandedPoster.file_name.replace(/\.[^.]+$/, '')}</span>
              <span className="poster-lightbox-drive">{expandedPoster.drive_name}</span>
            </div>
          </div>
        </div>
      )}

      {/* Recently synced carousel – paged, follows the coverage scope */}
      <div className="poster-carousel-section stat-card">
        <div className="poster-carousel-header">
          <h3>{`Recently Synced ${activeScope.label}`}</h3>
          <div className="poster-carousel-header-right">
            <div className="poster-filter-bar pf-subtabs">
              {(['all', 'movie', 'season', 'collection'] as const).map(f => (
                <button
                  key={f}
                  type="button"
                  className={posterFilter === f ? 'active' : ''}
                  onClick={() => { setPosterFilter(f); setCarouselPage(0) }}
                >
                  {f === 'all' ? 'All' : f === 'movie' ? 'Movie / Show' : f === 'season' ? 'Season' : 'Collection'}
                </button>
              ))}
            </div>
            <span className="poster-carousel-count">
              {!scopeLoaded ? '…' : filteredPosters.length > 0 ? `${clampedPage + 1} / ${totalPages}` : '0 results'}
            </span>
            <button
              className="recent-posters-refresh-btn"
              onClick={() => setRecentRefreshTick(t => t + 1)}
              aria-label={`Refresh recently synced ${activeScope.noun}`}
              title="Refresh"
            >
              <RefreshCw size={14} />
            </button>
          </div>
        </div>
        {showCarousel ? (
          <div className="poster-carousel-outer">
            <button
              type="button"
              className="poster-carousel-nav poster-carousel-nav-left"
              onClick={() => goCarouselPage('prev')}
              aria-label="Previous page"
              disabled={totalPages <= 1}
            >
              <ChevronLeft size={22} />
            </button>
            <div className="poster-carousel-track-clip" ref={carouselClipRef}>
              <div
                className="poster-carousel-track"
                style={{ '--per-page': itemsPerPage, '--thumb-fit': carouselLayout.fit } as CSSProperties}
              >
              {!scopeLoaded && Array.from({ length: itemsPerPage }, (_, i) => (
                <div key={`placeholder-${i}`} className="poster-carousel-item poster-carousel-item--placeholder" aria-hidden="true">
                  <div className="poster-carousel-thumb-wrap">
                    <div className="poster-carousel-thumb" />
                  </div>
                  <span className="poster-carousel-label">&nbsp;</span>
                </div>
              ))}
              {pagePosters.map(poster => (
                <div
                  key={poster.id}
                  className="poster-carousel-item"
                  onClick={() => setExpandedPoster(poster)}
                  title={poster.file_name.replace(/\.[^.]+$/, '')}
                >
                  <div className="poster-carousel-thumb-wrap">
                    <img
                      src={getRecentPosterImageUrl(poster, 320)}
                      alt={poster.file_name}
                      className="poster-carousel-thumb"
                      loading="lazy"
                    />
                  </div>
                  <span className="poster-carousel-label" title={poster.drive_name}>
                    {poster.drive_name}
                  </span>
                </div>
              ))}
              </div>
            </div>
            <button
              type="button"
              className="poster-carousel-nav poster-carousel-nav-right"
              onClick={() => goCarouselPage('next')}
              aria-label="Next page"
              disabled={totalPages <= 1}
            >
              <ChevronRight size={22} />
            </button>
          </div>
        ) : (
          <div className="poster-carousel-empty">
            {recentPosters.length === 0 ? `No recently synced ${activeScope.noun}` : `No ${posterFilter} ${activeScope.noun} in recent history`}
          </div>
        )}
      </div>

      {/* Three-column grid: Active Jobs | Scheduled Tasks | Poster Stats */}
      <div className="dashboard-three-col-grid">

        {/* Active Jobs */}
        <div className="active-jobs-bar stat-card">
          <div className="active-jobs-header">
            <h2>Active Jobs</h2>
            <div className="active-jobs-summary">
              <div className={`active-slot-indicator ${runningJobs.length > 0 ? 'busy' : 'idle'}`}>
                <span className="slot-label">Slot</span>
                <span className="slot-value">{runningJobs.length > 0 ? '1/1 Busy' : '0/1 Idle'}</span>
              </div>
              <div
                className="queue-popover-wrap"
                onMouseEnter={() => setQueuePopoverOpen(true)}
                onMouseLeave={() => setQueuePopoverOpen(false)}
              >
                <button
                  type="button"
                  className={`queued-count-indicator queue-trigger ${queuedJobs.length === 0 ? 'empty' : ''}`}
                  onClick={() => setQueuePopoverOpen(prev => !prev)}
                  aria-label="Show queued jobs"
                >
                  <ListOrdered size={14} />
                  <span>{queuedJobs.length} queued</span>
                </button>
                {queuePopoverOpen && (
                  <div className="queue-popover">
                    <div className="queue-popover-title">Queued Jobs</div>
                    {queuedJobs.length === 0 ? (
                      <div className="queue-empty">No queued jobs</div>
                    ) : (
                      <ul className="queue-list">
                        {queuedJobs.map((job, index) => (
                          <li key={job.id} className="queue-item">
                            <span className="queue-index">#{index + 1}</span>
                            <div className="queue-content">
                              <span className="queue-type">{formatJobType(job.job_type)}</span>
                              <span className="queue-message">{job.message || 'Waiting for available slot...'}</span>
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>
          {displayJob ? (
            <div className="jobs-list">
              <div key={displayJob.id} className={`job-item ${displayJob.status === 'pending' ? 'queued' : 'running'}`}>
                <div className="job-header">
                  <div className="job-header-left">
                    <button
                      type="button"
                      className="job-stop-btn"
                      onClick={() => setJobToStop(displayJob)}
                      disabled={stoppingJobId === displayJob.id}
                      title="Stop this job"
                      aria-label="Stop this job"
                    >
                      <CircleStop size={14} />
                      <span>{stoppingJobId === displayJob.id ? 'Stopping…' : 'Stop'}</span>
                    </button>
                    <span className="job-type">{formatJobType(displayJob.job_type).toUpperCase()}</span>
                  </div>
                  <span className="job-status" style={{ color: getStatusColor(displayJob.status) }}>
                    {displayJob.status === 'pending' ? 'queued' : displayJob.status}
                  </span>
                </div>
                <div className="job-message">{displayJob.message}</div>
                {displayJob.status === 'pending' ? (
                  <div className="job-progress queued-indicator">
                    <span className="queue-icon">⏳</span>
                    <span className="progress-text">Waiting for available slot...</span>
                  </div>
                ) : (
                  <div className="job-progress">
                    <div className="progress-bar" style={{ width: `${displayJobProgress}%` }} />
                    <span className="progress-text">{displayJobProgress}%</span>
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="no-active-jobs">
              <span className="no-active-jobs-dot" />
              <span className="no-active-jobs-label">No active jobs</span>
            </div>
          )}
        </div>

        <ConfirmDialog
          isOpen={jobToStop !== null}
          title="Stop Job"
          message={jobToStop ? `Stop "${formatJobType(jobToStop.job_type)}"? Any work in progress will be halted.` : ''}
          confirmText="Stop Job"
          cancelText="Keep Running"
          variant="danger"
          onConfirm={() => {
            if (jobToStop) void handleStopJob(jobToStop)
            setJobToStop(null)
          }}
          onCancel={() => setJobToStop(null)}
        />

        {/* Poster Stats – drives & counts */}
        <div className="stat-card poster-drives-card">
          <h3>Poster Stats</h3>
          <div className="poster-stats-table">
            {/* Column headers */}
            <span />
            <span className="pst-col-head">Drives</span>
            <span className="pst-col-head">Posters</span>
            {/* Totals row */}
            <span className="pst-total-label">Total</span>
            <span className="pst-total-val">{stats?.drives.subscribed || 0} / {stats?.drives.total || 0}</span>
            <span className="pst-total-val">{stats?.subscribed_posters || 0}</span>
            {/* Separator */}
            <span className="pst-sep" />
            {/* CL2K */}
            {!hiddenStyles.has('CL2K') && (
              <>
                <span className="stat-badge cl2k">CL2K</span>
                <span className="pst-val">{driveCountsByType.subscribed.cl2k} / {driveCountsByType.all.cl2k}</span>
                <span className="pst-val">{stats?.posters_by_type.cl2k || 0}</span>
              </>
            )}
            {/* MM2K */}
            {!hiddenStyles.has('MM2K') && (
              <>
                <span className="stat-badge mm2k">MM2K</span>
                <span className="pst-val">{driveCountsByType.subscribed.mm2k} / {driveCountsByType.all.mm2k}</span>
                <span className="pst-val">{stats?.posters_by_type.mm2k || 0}</span>
              </>
            )}
            {/* Custom */}
            <span className="stat-badge custom">Custom</span>
            <span className="pst-val">{driveCountsByType.subscribed.custom} / {driveCountsByType.all.custom}</span>
            <span className="pst-val">{stats?.posters_by_type.custom || 0}</span>
          </div>
        </div>

        {/* Poster Activity – new/replaced/deleted over time */}
        <div className="stat-card poster-activity-card">
          <h3>Poster Activity</h3>
          <div className="poster-activity-grid">
            {/* Header row */}
            <span />
            <span className="psg-col-head">Today</span>
            <span className="psg-col-head">Week</span>
            <span className="psg-col-head">Month</span>
            {/* Row separator */}
            <span className="psg-row-sep" />
            {/* New Synced row */}
            <span className="psg-act-label">New Synced</span>
            <span className="psg-act-val">{activityStats?.synced_new_today ?? '—'}</span>
            <span className="psg-act-val">{activityStats?.synced_new_week ?? '—'}</span>
            <span className="psg-act-val">{activityStats?.synced_new_month ?? '—'}</span>
            {/* Replaced row */}
            <span className="psg-act-label">Replaced</span>
            <span className="psg-act-val">{activityStats?.synced_replaced_today ?? '—'}</span>
            <span className="psg-act-val">{activityStats?.synced_replaced_week ?? '—'}</span>
            <span className="psg-act-val">{activityStats?.synced_replaced_month ?? '—'}</span>
            {/* Deleted row */}
            <span className="psg-act-label">Deleted</span>
            <span className="psg-act-val">{activityStats?.synced_deleted_today ?? '—'}</span>
            <span className="psg-act-val">{activityStats?.synced_deleted_week ?? '—'}</span>
            <span className="psg-act-val">{activityStats?.synced_deleted_month ?? '—'}</span>
          </div>
        </div>

        {/* Scheduled Tasks */}
        <div className="stat-card schedule-stat-card">
          <div className="schedule-card-header-row">
            <div className="schedule-card-title-inline">
              <h3>Scheduled Tasks:</h3>
              <span className="schedule-count-inline">{schedules.length}</span>
            </div>
            <button type="button" className="btn-secondary btn-sm schedule-settings-link" onClick={openSchedulingSettings}>
              Manage
            </button>
          </div>
          <div className="schedule-stat-details">
            <div className="schedule-breakdown-scroll">
              {schedules.length > 0 ? (
                sortedSchedules.map((schedule) => (
                  <div
                    key={schedule.id}
                    className="schedule-row"
                    onMouseEnter={(e) => {
                      const el = e.currentTarget
                      if (scheduleHoverTimerRef.current) clearTimeout(scheduleHoverTimerRef.current)
                      scheduleHoverTimerRef.current = setTimeout(() => {
                        setHoveredSchedule({ data: schedule, rect: el.getBoundingClientRect() })
                      }, 400)
                    }}
                    onMouseLeave={() => {
                      if (scheduleHoverTimerRef.current) clearTimeout(scheduleHoverTimerRef.current)
                      setHoveredSchedule(null)
                    }}
                  >
                    <span className={`sched-dot ${schedule.enabled ? 'enabled' : 'disabled'}`} />
                    <span className="sched-name">{truncateText(schedule.name, 22)}</span>
                    <span className="sched-meta">
                      <span className="sched-task">{getScheduleTaskLabel(schedule.job_type)}</span>
                      {getScheduleScope(schedule) ? (
                        <>
                          <span className="sched-sep"> · </span>
                          <span className="sched-scope">{getScheduleScope(schedule)}</span>
                        </>
                      ) : null}
                    </span>
                    <span className="sched-next">
                      {schedule.next_run ? formatNextRun(schedule.next_run) : '—'}
                    </span>
                  </div>
                ))
              ) : (
                <div className="stat-item">
                  <span className="text-faint text-italic">No schedules configured</span>
                </div>
              )}
            </div>
          </div>
        </div>

      {hoveredSchedule && (() => {
        const { data: s, rect } = hoveredSchedule
        const tooltipWidth = 290
        let left = rect.left
        if (left + tooltipWidth > window.innerWidth - 8) {
          left = window.innerWidth - tooltipWidth - 8
        }
        const spaceBelow = window.innerHeight - rect.bottom
        const top = spaceBelow > 140 ? rect.bottom + 6 : rect.top - 6
        const above = spaceBelow <= 140
        return (
          <div
            className={`sched-tooltip-popup${above ? ' above' : ''}`}
            style={{ left, top, width: tooltipWidth }}
          >
            <div className="scht-header">
              <span className="scht-name">{s.name}</span>
              <span className={`scht-status ${s.enabled ? 'enabled' : 'disabled'}`}>
                {s.enabled ? 'Enabled' : 'Disabled'}
              </span>
            </div>
            <div className="scht-row">
              <span className="scht-label">Task</span>
              <span className="scht-value scht-task">{getScheduleTaskLabel(s.job_type)}</span>
            </div>
            {getScheduleScope(s) && (
              <div className="scht-row">
                <span className="scht-label">Scope</span>
                <span className="scht-value">{getScheduleScope(s)}</span>
              </div>
            )}
            <div className="scht-row">
              <span className="scht-label">Schedule</span>
              <span className="scht-value scht-cadence">{getScheduleCadence(s)}</span>
            </div>
            {s.next_run && (
              <div className="scht-row">
                <span className="scht-label">Next run</span>
                <span className="scht-value scht-next">{formatNextRun(s.next_run)}</span>
              </div>
            )}
          </div>
        )
      })()}
      </div>
    </div>
  )
}

export default Dashboard