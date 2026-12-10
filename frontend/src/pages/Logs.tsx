import { useState, useEffect, useRef, useMemo, useCallback, memo } from 'react'
import LogPane, { type LogPaneHandle } from '../components/LogPane'
import { getLogs, getLogHistory, searchLogs, clearLogs, LogEntry, getJobLogs, getJobLogContent, downloadJobLog, connectJobLogLiveWS, JobLogs as JobLogsData, JobLogFile } from '../api/client'
import { openSocket, WS_UNAUTHORIZED } from '../api/socket'
import { useToast } from '../components/Toast'
import ConfirmDialog from '../components/ConfirmDialog'
import { Trash2, RefreshCw, Download, FileText, ChevronDown, ChevronUp, Monitor, Briefcase, Radio, Search, X } from 'lucide-react'
import './Logs.css'
import Tabs from '../components/Tabs'

const LOGS_TAB_STORAGE_KEY = 'posterflow.logs.activeTab'
type LogsTab = 'system' | 'job'

// Job-log search keeps the newest N matches, mirroring the system search's server-side cap.
const JOB_SEARCH_LIMIT = 10000

// Plain-DOM panes freeze the tab when a whole 100k-line file mounts in one commit, so the
// viewer and the search results each mount a window of rows and extend it on scroll
// (slicing is instant — the file is already in memory).
const JOB_PANE_WINDOW = 2000

const escapeRegExp = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

const isLogsTab = (value: string): value is LogsTab => {
  return ['system', 'job'].includes(value)
}

// Entries carry a stable id so appends don't re-render every existing row.
type DisplayLogEntry = LogEntry & { id: number }

type HistoryStatus = 'idle' | 'loading' | 'done'

const LogsHistoryHeader = ({ status }: { status: HistoryStatus }) => {
  if (status === 'loading') return <div className="logs-history-note">Loading older logs…</div>
  if (status === 'done') return <div className="logs-history-note">— beginning of log file —</div>
  return null
}

const getLevelColor = (level: string) => {
  switch (level) {
    case 'DEBUG': return 'var(--color-accent)'
    case 'INFO': return 'var(--color-success)'
    case 'WARNING': return 'var(--color-warning-strong)'
    case 'ERROR': return 'var(--color-danger)'
    default: return 'var(--color-text-secondary)'
  }
}

// Text with every case-insensitive occurrence of `term` wrapped in a highlight mark.
const HighlightedText = memo(({ text, term }: { text: string; term: string }) => {
  if (!term) return <>{text}</>
  const lower = text.toLowerCase()
  const needle = term.toLowerCase()
  const parts: React.ReactNode[] = []
  let pos = 0
  for (let hit = lower.indexOf(needle, pos); hit !== -1; hit = lower.indexOf(needle, pos)) {
    if (hit > pos) parts.push(text.slice(pos, hit))
    parts.push(<mark key={hit} className="log-match">{text.slice(hit, hit + needle.length)}</mark>)
    pos = hit + needle.length
  }
  parts.push(text.slice(pos))
  return <>{parts}</>
})

// One raw job-log line with the 42ch hanging indent (timestamp 17 + " | " + level 7 +
// " | " + tag block 12), optional term highlighting, and focused-match tint.
const VirtualLogLine = memo(({ line, term, active }: { line: string; term?: string; active?: boolean }) => (
  <div className={`log-hang-line${active ? ' log-hang-line-active' : ''}`}>
    {line === '' ? '\u00A0' : term ? <HighlightedText text={line} term={term} /> : line}
  </div>
))

const LogRow = memo(({ log }: { log: DisplayLogEntry }) => (
  <div className="log-entry">
    <span className="log-timestamp">{log.timestamp}</span>
    <span className="log-level" style={{ color: getLevelColor(log.level) }}>
      {log.level}
    </span>
    <span className="log-message">{log.message}</span>
  </div>
))

// A whole-file search result row: the term highlighted, the focused match tinted.
const SearchLogRow = memo(({ log, term, active }: { log: DisplayLogEntry; term: string; active: boolean }) => (
  <div className={`log-entry${active ? ' log-entry-active-match' : ''}`}>
    <span className="log-timestamp">{log.timestamp}</span>
    <span className="log-level" style={{ color: getLevelColor(log.level) }}>
      {log.level}
    </span>
    <span className="log-message"><HighlightedText text={log.message} term={term} /></span>
  </div>
))

function Logs() {
  const [activeTab, setActiveTab] = useState<LogsTab>(() => {
    const savedTab = localStorage.getItem(LOGS_TAB_STORAGE_KEY)
    if (savedTab && isLogsTab(savedTab)) {
      return savedTab
    }
    return 'system'
  })
  
  const [logs, setLogs] = useState<DisplayLogEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState<string>('all')
  // Search is whole-file only (Enter / button) — typing never filters the live list.
  const [searchInput, setSearchInput] = useState('')
  const [autoRefresh, setAutoRefresh] = useState(true)
  const [showConfirm, setShowConfirm] = useState(false)
  const wsRef = useRef<WebSocket | null>(null)
  const reconnectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const nextLogIdRef = useRef(0)
  const isMountedRef = useRef<boolean>(true)
  const logPaneRef = useRef<LogPaneHandle | null>(null)
  const [followLatest, setFollowLatest] = useState(true)
  const followLatestRef = useRef(true)
  const handlePinnedChange = useCallback((pinned: boolean) => {
    followLatestRef.current = pinned
    setFollowLatest(pinned)
  }, [])
  const jumpToLatest = useCallback(() => logPaneRef.current?.jumpToLatest(), [])
  // Older-history paging: byte cursor from the WS backlog frame; ids grow downward so
  // prepended rows keep stable keys distinct from live ones.
  const historyCursorRef = useRef<number | null>(null)
  const historyLoadingRef = useRef(false)
  const historyIdRef = useRef(-1)
  const [historyStatus, setHistoryStatus] = useState<HistoryStatus>('idle')
  // Whole-file search (Enter in the search box); non-null replaces the live list.
  const [fileSearch, setFileSearch] = useState<{ term: string; entries: DisplayLogEntry[]; total: number; truncated: boolean } | null>(null)
  const [fileSearchLoading, setFileSearchLoading] = useState(false)
  // Which result row is focused while cycling with the ▲▼ buttons.
  const [fileMatchIdx, setFileMatchIdx] = useState(0)
  const searchPaneRef = useRef<LogPaneHandle | null>(null)
  
  // Job logs state
  const [jobLogs, setJobLogs] = useState<JobLogsData>({
    sync_one: [],
    sync_all: [],
    asset_upload: [],
    workflow: [],
    asset_renamer: [],
    border_replacer: [],
    overlays: [],
    tools: [],
    unmatched_assets: [],
    idarr: [],
    artwork_pull: [],
  })
  const [jobLogsLoading, setJobLogsLoading] = useState(false)
  const [selectedLog, setSelectedLog] = useState<{ type: string; file: JobLogFile } | null>(null)
  const [logContent, setLogContent] = useState<string>('')
  const [loadingContent, setLoadingContent] = useState(false)
  // Find-in-file for the job log viewer — same shape as the system tab's whole-file search:
  // typing does nothing, Enter/Search swaps the viewer for the matching lines only.
  const [jobSearch, setJobSearch] = useState('')
  const [jobFileSearch, setJobFileSearch] = useState<{ term: string; lines: number[]; total: number; truncated: boolean } | null>(null)
  const [jobMatchIdx, setJobMatchIdx] = useState(0)
  const jobSearchPaneRef = useRef<LogPaneHandle | null>(null)
  // Mounted-row windows: file viewer grows from the top of the file, search results
  // grow upward from the newest match.
  const [jobViewCount, setJobViewCount] = useState(JOB_PANE_WINDOW)
  const [jobResultCount, setJobResultCount] = useState(JOB_PANE_WINDOW)
  // A match above the mounted window can't be scrolled to until its row commits.
  const pendingMatchScrollRef = useRef<number | null>(null)
  const [collapsedSections, setCollapsedSections] = useState<{ [key: string]: boolean }>({
    sync_one: true,
    sync_all: true,
    asset_upload: true,
    workflow: false,  // Workflow section open by default
    asset_renamer: true,
    border_replacer: true,
    unmatched_assets: true,
    idarr: true,
    artwork_pull: true,
    overlays: true,
    tools: true,
  })

  // Live-tail state
  const [liveJobType, setLiveJobType] = useState<string | null>(null)
  const [liveContent, setLiveContent] = useState<string>('')
  const [liveConnected, setLiveConnected] = useState(false)
  const liveWsRef = useRef<WebSocket | null>(null)
  const livePaneRef = useRef<LogPaneHandle | null>(null)
  const [liveFollowLatest, setLiveFollowLatest] = useState(true)
  const jumpLiveToLatest = useCallback(() => livePaneRef.current?.jumpToLatest(), [])
  
  const { showToast } = useToast()

  useEffect(() => {
    localStorage.setItem(LOGS_TAB_STORAGE_KEY, activeTab)
  }, [activeTab])

  const fetchWithLogging = async (action: () => Promise<void>, errorMessage: string) => {
    try {
      await action()
    } catch (error) {
      console.error(errorMessage, error)
    }
  }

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

  const toggleSection = (section: string) => {
    setCollapsedSections(prev => {
      const isCurrentlyCollapsed = prev[section]
      
      if (isCurrentlyCollapsed) {
        // Expanding this section - collapse all others
        return {
          sync_one: true,
          sync_all: true,
          asset_upload: true,
          workflow: true,
          asset_renamer: true,
          border_replacer: true,
          unmatched_assets: true,
          idarr: true,
          artwork_pull: true,
          overlays: true,
          tools: true,
          [section]: false
        }
      } else {
        // Collapsing this section
        return {
          ...prev,
          [section]: true
        }
      }
    })
  }

  // System logs functions
  const fetchLogs = async () => {
    await fetchWithLogging(async () => {
      const level = filter === 'all' ? undefined : filter
      const data = await getLogs(1000, level)
      historyCursorRef.current = null // REST mode carries no history cursor
      setHistoryStatus('idle')
      setLogs(data.map(e => ({ ...e, id: nextLogIdRef.current++ })))
    }, 'Error fetching logs:')
    if (loading) {
      setLoading(false)
    }
  }

  // Scrolled to the top: pull the previous window of the log file in front of the list.
  const loadOlderHistory = async () => {
    const cursor = historyCursorRef.current
    if (!cursor || historyLoadingRef.current) return
    historyLoadingRef.current = true
    setHistoryStatus('loading')
    try {
      const page = await getLogHistory(cursor)
      historyCursorRef.current = page.cursor > 0 ? page.cursor : null
      const stamped = page.entries.map(e => ({ ...e, id: historyIdRef.current-- }))
      if (stamped.length > 0) {
        setLogs(prev => [...stamped, ...prev])
      }
      setHistoryStatus(page.cursor > 0 ? 'idle' : 'done')
    } catch (error) {
      console.error('Error loading older logs:', error)
      setHistoryStatus('idle')
    } finally {
      historyLoadingRef.current = false
    }
  }

  const connectLogWebSocket = () => {
    // Close existing connection if any
    if (wsRef.current) {
      teardownSocket(wsRef.current)
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const wsUrl = `${protocol}//${window.location.hostname}:${window.location.port}/api/logs/ws`
    const ws = openSocket(wsUrl)
    wsRef.current = ws

    ws.onopen = () => {
      if (wsRef.current !== ws) return // superseded before opening
      // The server replays the recent backlog on every connect; start from a clean
      // slate so a reconnect can't append older lines after newer ones.
      historyCursorRef.current = null
      setHistoryStatus('idle')
      setLogs([])
      setLoading(false)
    }

    // Entries apply the moment a frame arrives — no buffering or pacing. The server
    // already coalesces each ~0.5s of new lines into one batch frame. The 20k head-trim
    // only runs while following the tail, so loaded history isn't eaten out from under
    // a reader who scrolled up.
    const appendLogEntries = (entries: LogEntry[]) => {
      if (entries.length === 0) return
      const stamped = entries.map(e => ({ ...e, id: nextLogIdRef.current++ }))
      setLogs(prev => {
        const items = [...prev, ...stamped]
        return items.length > 20000 && followLatestRef.current ? items.slice(items.length - 20000) : items
      })
    }

    const isLogEntry = (m: Partial<LogEntry>): m is LogEntry =>
      typeof m.timestamp === 'string' && typeof m.level === 'string' && typeof m.message === 'string'

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) return // superseded — never mix streams from a dying socket
      try {
        const message = JSON.parse(event.data) as Partial<LogEntry> & {
          type?: string
          heartbeat?: number
          entries?: LogEntry[]
          history_cursor?: number
        }

        if (message.type === 'heartbeat' || typeof message.heartbeat === 'number') {
          return
        }

        if (message.type === 'batch' && Array.isArray(message.entries)) {
          if (typeof message.history_cursor === 'number') {
            historyCursorRef.current = message.history_cursor > 0 ? message.history_cursor : null
            setHistoryStatus(message.history_cursor > 0 ? 'idle' : 'done')
          }
          appendLogEntries(message.entries.filter(isLogEntry))
          return
        }

        if (isLogEntry(message)) {
          appendLogEntries([message])
        }
      } catch (error) {
        console.error('Error parsing log message:', error)
      }
    }

    ws.onerror = (error) => {
      console.error('[Logs] WebSocket error:', error)
    }

    ws.onclose = (event) => {
      // An old socket's close fires AFTER its replacement is stored — only clear the
      // ref (and consider reconnecting) if this socket is still the current one.
      if (wsRef.current !== ws) return
      wsRef.current = null
      // Only reconnect if auto-refresh is still enabled, on system tab, not refused for the password, and mounted
      if (autoRefresh && activeTab === 'system' && event.code !== 1000 && event.code !== WS_UNAUTHORIZED && isMountedRef.current) {
        reconnectTimeoutRef.current = setTimeout(connectLogWebSocket, 2000)
      }
    }
  }

  // Closing a socket mid-handshake makes the browser log a connection failure and
  // fires onerror (StrictMode's dev double-mount does this on every page load), so
  // detach handlers and let a still-connecting socket close itself once it opens.
  const teardownSocket = (ws: WebSocket) => {
    ws.onmessage = null
    ws.onerror = null
    ws.onclose = null
    if (ws.readyState === WebSocket.CONNECTING) {
      ws.onopen = () => ws.close()
    } else {
      ws.onopen = null
      ws.close()
    }
  }

  const disconnectLogWebSocket = () => {
    if (reconnectTimeoutRef.current) {
      clearTimeout(reconnectTimeoutRef.current)
      reconnectTimeoutRef.current = null
    }
    if (wsRef.current) {
      teardownSocket(wsRef.current)
      wsRef.current = null
    }
  }

  const handleClearLogs = async () => {
    setShowConfirm(false)
    try {
      await clearLogs()
      historyCursorRef.current = null
      setHistoryStatus('idle')
      setLogs([])
      showToast('Logs cleared successfully')
      // WebSocket will automatically detect file truncation and reset
      if (!autoRefresh) {
        fetchLogs() // Only fetch if not using WebSocket
      }
    } catch (error) {
      console.error('Error clearing logs:', error)
      showToast('Failed to clear logs', 'error')
    }
  }

  // Job logs functions
  const fetchJobLogs = async () => {
    await runWithLoadingState(setJobLogsLoading, async () => {
      try {
        const data = await getJobLogs()
        setJobLogs({
          ...data,
          asset_renamer: data.asset_renamer ?? [],
          idarr: data.idarr ?? [],
          artwork_pull: data.artwork_pull ?? [],
        })
      } catch (error) {
        console.error('Failed to fetch job logs:', error)
        showToast('Failed to load job logs', 'error')
      }
    })
  }

  const viewLog = async (jobType: string, file: JobLogFile) => {
    setSelectedLog({ type: jobType, file })
    await runWithLoadingState(setLoadingContent, async () => {
      try {
        const data = await getJobLogContent(jobType, file.name)
        setLogContent(data.content)
      } catch (error) {
        console.error('Failed to fetch log content:', error)
        showToast('Failed to load log content', 'error')
        setLogContent('Error loading log content')
      }
    })
  }

  const handleDownload = (jobType: string, filename: string) => {
    downloadJobLog(jobType, filename)
      .then(() => showToast('Download started', 'success'))
      .catch(() => showToast('Failed to download log', 'error'))
  }

  const stopLiveTail = () => {
    if (liveWsRef.current) {
      liveWsRef.current.close()
      liveWsRef.current = null
    }
    setLiveJobType(null)
    setLiveContent('')
    setLiveConnected(false)
  }

  const startLiveTail = (jobType: string) => {
    // Stop any existing live session
    if (liveWsRef.current) {
      liveWsRef.current.close()
      liveWsRef.current = null
    }
    setLiveContent('')
    setLiveConnected(false)
    // Re-pin in case a previous session was left detached (no-op on first open).
    livePaneRef.current?.jumpToLatest()
    setLiveFollowLatest(true)
    setLiveJobType(jobType)
    // Clear selected static log so the viewer panel shows live content
    setSelectedLog(null)

    const ws = connectJobLogLiveWS(jobType)
    liveWsRef.current = ws

    ws.onopen = () => setLiveConnected(true)

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data)
        if (msg.type === 'heartbeat') return
        if (msg.type === 'content' || msg.type === 'reset') {
          setLiveContent(msg.content ?? '')
        } else if (msg.type === 'append') {
          setLiveContent(prev => prev + (msg.content ?? ''))
        }
      } catch {
        // ignore parse errors
      }
    }

    ws.onerror = () => setLiveConnected(false)
    ws.onclose = () => setLiveConnected(false)
  }

  const liveLines = useMemo(() => (liveContent || 'Waiting for log output...').split('\n'), [liveContent])

  // Job log viewer: split the file once; searching only ever reads this array.
  const jobLines = useMemo(() => logContent.split('\n'), [logContent])

  // Runs on Enter / the Search button only. A case-insensitive regex avoids the per-line
  // lowercase copies a 100k-line debug log would otherwise churn through.
  const runJobSearch = () => {
    const term = jobSearch.trim()
    if (term.length < 2) return
    const re = new RegExp(escapeRegExp(term), 'i')
    const hits: number[] = []
    for (let i = 0; i < jobLines.length; i++) {
      if (re.test(jobLines[i])) hits.push(i)
    }
    const truncated = hits.length > JOB_SEARCH_LIMIT
    const lines = truncated ? hits.slice(-JOB_SEARCH_LIMIT) : hits
    setJobFileSearch({ term, lines, total: hits.length, truncated })
    setJobResultCount(JOB_PANE_WINDOW)
    setJobMatchIdx(Math.max(0, lines.length - 1)) // start at the newest match
  }

  const handleJobSearchChange = (value: string) => {
    setJobSearch(value)
    if (jobFileSearch) {
      setJobFileSearch(null) // edited term — results are stale, back to the file
      setJobViewCount(JOB_PANE_WINDOW) // the file pane remounts at the top — mount only the window
    }
  }

  const clearJobSearch = () => {
    setJobSearch('')
    setJobFileSearch(null)
    setJobViewCount(JOB_PANE_WINDOW)
  }

  // Opening a different file resets the find bar.
  useEffect(() => {
    setJobSearch('')
    setJobFileSearch(null)
    setJobViewCount(JOB_PANE_WINDOW)
  }, [selectedLog])

  // First rendered match index; rows before this exist only as the header note.
  const jobResultOffset = jobFileSearch ? Math.max(0, jobFileSearch.lines.length - jobResultCount) : 0
  const extendJobResults = useCallback(() => {
    if (!jobFileSearch) return
    setJobResultCount(count => Math.min(Math.max(jobFileSearch.lines.length, JOB_PANE_WINDOW), count + JOB_PANE_WINDOW))
  }, [jobFileSearch])

  // Every result row IS a match, so cycling steps row to row (with wraparound).
  const jobMatchClamped = jobFileSearch ? Math.min(jobMatchIdx, Math.max(0, jobFileSearch.lines.length - 1)) : 0
  const cycleJobMatch = (direction: 1 | -1) => {
    if (!jobFileSearch || jobFileSearch.lines.length === 0) return
    const total = jobFileSearch.lines.length
    const next = (jobMatchClamped + direction + total) % total
    setJobMatchIdx(next)
    if (next >= jobResultOffset) {
      jobSearchPaneRef.current?.scrollToItem(jobFileSearch.lines[next])
    } else {
      setJobResultCount(Math.min(total, Math.ceil((total - next) / JOB_PANE_WINDOW) * JOB_PANE_WINDOW))
      pendingMatchScrollRef.current = jobFileSearch.lines[next]
    }
  }

  useEffect(() => {
    if (pendingMatchScrollRef.current == null) return
    jobSearchPaneRef.current?.scrollToItem(pendingMatchScrollRef.current)
    pendingMatchScrollRef.current = null
  })

  // Held by reference so typing in the find box can't re-render the whole-file list.
  const renderJobLine = useCallback((line: string) => <VirtualLogLine line={line} />, [])
  const jobViewLines = useMemo(
    () => (jobLines.length > jobViewCount ? jobLines.slice(0, jobViewCount) : jobLines),
    [jobLines, jobViewCount]
  )
  const extendJobView = useCallback(() => {
    setJobViewCount(count => Math.min(Math.max(jobLines.length, JOB_PANE_WINDOW), count + JOB_PANE_WINDOW))
  }, [jobLines])
  const jobFileViewer = useMemo(() => (
    <LogPane
      key="job-file"
      className="log-hang"
      items={jobViewLines}
      itemKey={(_line, index) => index}
      renderItem={renderJobLine}
      onEndReached={extendJobView}
      footer={jobLines.length > jobViewLines.length ? (
        <div className="logs-history-note">
          — {(jobLines.length - jobViewLines.length).toLocaleString()} more lines — keep scrolling —
        </div>
      ) : null}
    />
  ), [jobLines, jobViewLines, renderJobLine, extendJobView])

  // Clean up live WS on unmount or tab change
  useEffect(() => {
    return () => {
      if (liveWsRef.current) {
        liveWsRef.current.close()
        liveWsRef.current = null
      }
    }
  }, [activeTab])

  const formatFileSize = (bytes: number): string => {
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  }

  const formatDate = (timestamp: number): string => {
    const date = new Date(timestamp * 1000)
    const year = date.getFullYear()
    const month = String(date.getMonth() + 1).padStart(2, '0')
    const day = String(date.getDate()).padStart(2, '0')
    const hours = String(date.getHours()).padStart(2, '0')
    const minutes = String(date.getMinutes()).padStart(2, '0')
    const seconds = String(date.getSeconds()).padStart(2, '0')
    return `${year}-${month}-${day} ${hours}:${minutes}:${seconds}`
  }

  useEffect(() => {
    if (activeTab === 'system') {
      if (autoRefresh) {
        // Use WebSocket streaming when auto-refresh is on
        connectLogWebSocket()
      } else {
        // Use REST API when auto-refresh is off
        disconnectLogWebSocket()
        fetchLogs()
      }
    } else if (activeTab === 'job') {
      disconnectLogWebSocket()
      fetchJobLogs()
    }

    // Cleanup on unmount or tab change
    return () => {
      disconnectLogWebSocket()
    }
  }, [activeTab, autoRefresh])

  // Set mounted flag on mount/unmount
  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
    }
  }, [activeTab, autoRefresh])

  // Handle filter changes without reconnecting WebSocket
  useEffect(() => {
    if (activeTab === 'system' && !autoRefresh) {
      // Only refetch when filter changes and not using WebSocket
      fetchLogs()
    }
    // If using WebSocket, filter is applied client-side in onmessage
  }, [filter])

  const filteredLogs = useMemo(
    () => logs.filter(log => filter === 'all' || log.level === filter),
    [logs, filter]
  )

  // Whole-file results still honor the level filter buttons.
  const fileSearchFiltered = useMemo(
    () => (fileSearch ? fileSearch.entries.filter(log => filter === 'all' || log.level === filter) : null),
    [fileSearch, filter]
  )

  // Every result row IS a match, so cycling steps row to row (with wraparound).
  const fileMatchClamped = fileSearchFiltered ? Math.min(fileMatchIdx, Math.max(0, fileSearchFiltered.length - 1)) : 0
  const cycleFileMatch = (direction: 1 | -1) => {
    if (!fileSearchFiltered || fileSearchFiltered.length === 0) return
    const next = (fileMatchClamped + direction + fileSearchFiltered.length) % fileSearchFiltered.length
    setFileMatchIdx(next)
    searchPaneRef.current?.scrollToItem(fileSearchFiltered[next].id)
  }

  const runFileSearch = async () => {
    const term = searchInput.trim()
    if (term.length < 2 || fileSearchLoading) return
    setFileSearchLoading(true)
    try {
      const result = await searchLogs(term)
      setFileSearch({
        term,
        entries: result.entries.map((e, i) => ({ ...e, id: i })),
        total: result.total,
        truncated: result.truncated,
      })
      setFileMatchIdx(Math.max(0, result.entries.length - 1)) // start at the newest match
    } catch (error) {
      console.error('Error searching log file:', error)
      showToast('Log file search failed', 'error')
    } finally {
      setFileSearchLoading(false)
    }
  }

  const handleSearchChange = (value: string) => {
    setSearchInput(value)
    if (fileSearch) setFileSearch(null) // edited term — results are stale, back to the live view
  }

  const clearSearch = () => {
    setSearchInput('')
    setFileSearch(null)
  }

  return (
    <div className={`page-container logs-page${activeTab === 'system' ? ' logs-page-fill' : ''}`}>
      <div className="page-header logs-header">
        <h1>Logs</h1>
        <p>View system and job logs</p>
        <Tabs
          ariaLabel="Log kinds"
          value={activeTab}
          onChange={setActiveTab}
          items={[
            { key: 'system', label: 'System Logs', icon: <Monitor size={16} className="icon-system" /> },
            { key: 'job', label: 'Job Logs', icon: <Briefcase size={16} className="icon-job" /> },
          ]}
        />
      </div>

      {activeTab === 'system' ? (
        <>
          <div className="logs-search-row">
              <div className="logs-search">
                <div className="logs-search-box">
                  <input
                    type="text"
                    placeholder="Search the log file…"
                    value={searchInput}
                    onChange={(e) => handleSearchChange(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') runFileSearch()
                      if (e.key === 'Escape') clearSearch()
                    }}
                  />
                  {(searchInput.trim() !== '' || fileSearch) && (
                    <button className="btn-icon btn-icon-sm logs-search-clear-inner" onClick={clearSearch} title="Clear search">
                      <X size={14} />
                    </button>
                  )}
                </div>
                <button className="btn-primary btn-log-search" onClick={runFileSearch} disabled={fileSearchLoading || searchInput.trim().length < 2}>
                  <Search size={15} />
                  Search
                </button>
                <span className="logs-search-meta">
                  {fileSearch && fileSearchFiltered && (
                    <span className="logs-match-nav" title={`${fileSearch.total.toLocaleString()} matches in file${fileSearch.truncated ? `, showing last ${fileSearch.entries.length.toLocaleString()}` : ''}`}>
                      <button className="btn-icon btn-icon-sm btn-icon-outlined" onClick={() => cycleFileMatch(-1)} title="Previous (older) match">
                        <ChevronUp size={14} />
                      </button>
                      <button className="btn-icon btn-icon-sm btn-icon-outlined" onClick={() => cycleFileMatch(1)} title="Next (newer) match">
                        <ChevronDown size={14} />
                      </button>
                      <span className="logs-match-counter">
                        {fileSearchFiltered.length === 0 ? '0 / 0' : `${(fileMatchClamped + 1).toLocaleString()} / ${fileSearchFiltered.length.toLocaleString()}`}
                        {` (${fileSearch.total.toLocaleString()})`}
                      </span>
                    </span>
                  )}
                </span>
              </div>
          </div>

          <div className="logs-controls">
            <div className="filter-buttons pf-subtabs">
              <button 
                className={filter === 'all' ? 'active' : ''} 
                onClick={() => setFilter('all')}
              >
                All
              </button>
              <button 
                className={filter === 'INFO' ? 'active' : ''} 
                onClick={() => setFilter('INFO')}
              >
                Info
              </button>
              <button 
                className={filter === 'WARNING' ? 'active' : ''} 
                onClick={() => setFilter('WARNING')}
              >
                Warnings
              </button>
              <button 
                className={filter === 'ERROR' ? 'active' : ''} 
                onClick={() => setFilter('ERROR')}
              >
                Errors
              </button>
              <button 
                className={filter === 'DEBUG' ? 'active' : ''} 
                onClick={() => setFilter('DEBUG')}
              >
                Debug
              </button>
            </div>

            <div className="logs-actions">
              <div className="auto-refresh">
                <label>
                  <input
                    type="checkbox"
                    checked={autoRefresh}
                    onChange={(e) => setAutoRefresh(e.target.checked)}
                  />
                  Auto-refresh
                </label>
              </div>

              <button className="btn-secondary" onClick={fetchLogs}>
                <RefreshCw size={16} />
                Refresh
              </button>

              <button className="btn-danger" onClick={() => setShowConfirm(true)}>
                <Trash2 size={16} />
                Clear Logs
              </button>
            </div>
          </div>

          <ConfirmDialog
            isOpen={showConfirm}
            title="Clear All Logs"
            message="Are you sure you want to clear all logs? This action cannot be undone."
            confirmText="Clear Logs"
            cancelText="Cancel"
            variant="danger"
            onConfirm={handleClearLogs}
            onCancel={() => setShowConfirm(false)}
          />

          <div className="logs-window">
            <div className="logs-container">
              {loading ? (
                <div className="logs-loading">Loading logs...</div>
              ) : fileSearchFiltered ? (
                fileSearchFiltered.length === 0 ? (
                  <div className="no-logs">No matches in the log file</div>
                ) : (
                  <LogPane
                    key="file-search"
                    ref={searchPaneRef}
                    className="logs-list"
                    items={fileSearchFiltered}
                    itemKey={(log) => log.id}
                    renderItem={(log, index) => (
                      <SearchLogRow log={log} term={fileSearch?.term ?? ''} active={index === fileMatchClamped} />
                    )}
                    initialBottom
                  />
                )
              ) : filteredLogs.length === 0 ? (
                <div className="no-logs">No logs found</div>
              ) : filter !== 'all' ? (
                // Level-filtered view: static list on its own keyed instance, no follow.
                <LogPane
                  key="filtered"
                  className="logs-list"
                  items={filteredLogs}
                  itemKey={(log) => log.id}
                  renderItem={(log) => <LogRow log={log} />}
                  initialBottom
                />
              ) : (
                <LogPane
                  key="live"
                  ref={logPaneRef}
                  className="logs-list"
                  items={filteredLogs}
                  itemKey={(log) => log.id}
                  renderItem={(log) => <LogRow log={log} />}
                  follow
                  onPinnedChange={handlePinnedChange}
                  onStartReached={loadOlderHistory}
                  header={<LogsHistoryHeader status={historyStatus} />}
                />
              )}
            </div>

            {!fileSearch && !followLatest && logs.length > 0 && (
              <button className="btn-secondary btn-jump-latest-floating" onClick={jumpToLatest}>
                <ChevronDown size={16} />
                Jump to latest
              </button>
            )}
          </div>
        </>
      ) : (
        <div className="job-logs-content">
          <div className="job-logs-header-controls">
            <button onClick={fetchJobLogs} disabled={jobLogsLoading} className="btn-secondary">
              <RefreshCw size={18} className={jobLogsLoading ? 'spinning' : ''} />
              Refresh
            </button>
          </div>

          <div className="job-logs-layout">
            <div className="log-files-panel">
              <div className="log-section">
                <h2 onClick={() => toggleSection('workflow')}>
                  <span>Workflow</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'workflow' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'workflow' ? stopLiveTail() : startLiveTail('workflow') }}
                      title={liveJobType === 'workflow' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'workflow' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['workflow'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['workflow'] && (
                  <div className="log-section-content">
                    {jobLogs.workflow.length === 0 ? (
                      <p className="no-logs">No workflow logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.workflow.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('workflow', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('workflow', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('sync_one')}>
                  <span>Drive Sync (One Drive)</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'sync_one' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'sync_one' ? stopLiveTail() : startLiveTail('sync_one') }}
                      title={liveJobType === 'sync_one' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'sync_one' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['sync_one'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['sync_one'] && (
                  <div className="log-section-content">
                    {jobLogs.sync_one.length === 0 ? (
                      <p className="no-logs">No sync logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.sync_one.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('sync_one', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('sync_one', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('sync_all')}>
                  <span>Drive Sync (All)</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'sync_all' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'sync_all' ? stopLiveTail() : startLiveTail('sync_all') }}
                      title={liveJobType === 'sync_all' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'sync_all' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['sync_all'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['sync_all'] && (
                  <div className="log-section-content">
                    {jobLogs.sync_all.length === 0 ? (
                      <p className="no-logs">No sync-all logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.sync_all.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('sync_all', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('sync_all', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('asset_renamer')}>
                  <span>Asset Renamer</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'asset_renamer' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'asset_renamer' ? stopLiveTail() : startLiveTail('asset_renamer') }}
                      title={liveJobType === 'asset_renamer' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'asset_renamer' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['asset_renamer'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['asset_renamer'] && (
                  <div className="log-section-content">
                    {jobLogs.asset_renamer.length === 0 ? (
                      <p className="no-logs">No rename logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.asset_renamer.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('asset_renamer', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('asset_renamer', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('border_replacer')}>
                  <span>Border Replacer</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'border_replacer' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'border_replacer' ? stopLiveTail() : startLiveTail('border_replacer') }}
                      title={liveJobType === 'border_replacer' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'border_replacer' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['border_replacer'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['border_replacer'] && (
                  <div className="log-section-content">
                    {jobLogs.border_replacer.length === 0 ? (
                      <p className="no-logs">No border replacer logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.border_replacer.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('border_replacer', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('border_replacer', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('overlays')}>
                  <span>Overlays</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'overlays' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'overlays' ? stopLiveTail() : startLiveTail('overlays') }}
                      title={liveJobType === 'overlays' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'overlays' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['overlays'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['overlays'] && (
                  <div className="log-section-content">
                    {(jobLogs.overlays ?? []).length === 0 ? (
                      <p className="no-logs">No overlays logs yet</p>
                    ) : (
                      <div className="log-list">
                        {(jobLogs.overlays ?? []).map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('overlays', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('overlays', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('tools')}>
                  <span>Tools</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'tools' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'tools' ? stopLiveTail() : startLiveTail('tools') }}
                      title={liveJobType === 'tools' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'tools' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['tools'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['tools'] && (
                  <div className="log-section-content">
                    {(jobLogs.tools ?? []).length === 0 ? (
                      <p className="no-logs">No tools logs yet</p>
                    ) : (
                      <div className="log-list">
                        {(jobLogs.tools ?? []).map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('tools', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('tools', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('unmatched_assets')}>
                  <span>Unmatched Assets</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'unmatched_assets' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'unmatched_assets' ? stopLiveTail() : startLiveTail('unmatched_assets') }}
                      title={liveJobType === 'unmatched_assets' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'unmatched_assets' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['unmatched_assets'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['unmatched_assets'] && (
                  <div className="log-section-content">
                    {jobLogs.unmatched_assets.length === 0 ? (
                      <p className="no-logs">No unmatched assets logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.unmatched_assets.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('unmatched_assets', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('unmatched_assets', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('idarr')}>
                  <span>IDarr</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'idarr' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'idarr' ? stopLiveTail() : startLiveTail('idarr') }}
                      title={liveJobType === 'idarr' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'idarr' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['idarr'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['idarr'] && (
                  <div className="log-section-content">
                    {jobLogs.idarr.length === 0 ? (
                      <p className="no-logs">No IDarr logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.idarr.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('idarr', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('idarr', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('artwork_pull')}>
                  <span>Artwork Pull</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'artwork_pull' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'artwork_pull' ? stopLiveTail() : startLiveTail('artwork_pull') }}
                      title={liveJobType === 'artwork_pull' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'artwork_pull' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['artwork_pull'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['artwork_pull'] && (
                  <div className="log-section-content">
                    {jobLogs.artwork_pull.length === 0 ? (
                      <p className="no-logs">No Artwork Pull logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.artwork_pull.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('artwork_pull', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('artwork_pull', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              <div className="log-section">
                <h2 onClick={() => toggleSection('asset_upload')}>
                  <span>Asset Upload</span>
                  <div className="section-header-actions">
                    <button
                      className={`live-btn ${liveJobType === 'asset_upload' ? 'active' : ''}`}
                      onClick={(e) => { e.stopPropagation(); liveJobType === 'asset_upload' ? stopLiveTail() : startLiveTail('asset_upload') }}
                      title={liveJobType === 'asset_upload' ? 'Stop live view' : 'Live tail log'}
                    >
                      <Radio size={10} />{liveJobType === 'asset_upload' ? 'Stop' : 'Live'}
                    </button>
                    <ChevronDown size={18} className={`collapse-icon ${collapsedSections['asset_upload'] ? 'collapsed' : ''}`} />
                  </div>
                </h2>
                {!collapsedSections['asset_upload'] && (
                  <div className="log-section-content">
                    {jobLogs.asset_upload.length === 0 ? (
                      <p className="no-logs">No asset upload logs yet</p>
                    ) : (
                      <div className="log-list">
                        {jobLogs.asset_upload.map((file) => (
                          <div
                            key={file.name}
                            className={`log-item ${selectedLog?.file.name === file.name ? 'active' : ''}`}
                            onClick={() => viewLog('asset_upload', file)}
                          >
                            <div className="log-item-content">
                              <span className="log-name">{file.job_id != null ? `Job #${file.job_id}` : file.name}</span>
                              {file.started_at && <span className="log-date">{file.started_at}</span>}
                              <span className="log-size">{formatFileSize(file.size)}</span>
                            </div>
                            <button
                              className="btn-icon btn-icon-sm btn-download-mini"
                              onClick={(e) => {
                                e.stopPropagation()
                                handleDownload('asset_upload', file.name)
                              }}
                              title="Download log"
                            >
                              <Download size={12} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>

            <div className="log-viewer-panel">
              {liveJobType ? (
                <>
                  <div className="log-viewer-header">
                    <div className="live-viewer-title">
                      <Radio size={16} className={`live-icon ${liveConnected ? 'live-active' : 'live-inactive'}`} />
                      <h3>{liveJobType.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())} — Live</h3>
                      <span className={`live-status-badge ${liveConnected ? 'connected' : 'disconnected'}`}>
                        {liveConnected ? 'Connected' : 'Disconnected'}
                      </span>
                    </div>
                    <div className="row">
                      {!liveFollowLatest && (
                        <button className="btn-secondary" onClick={jumpLiveToLatest} title="Resume following the latest output">
                          <ChevronDown size={16} /> Jump to latest
                        </button>
                      )}
                      <button className="btn-secondary" onClick={stopLiveTail} title="Close live view">
                        <X size={16} /> Close
                      </button>
                    </div>
                  </div>
                  <div className="log-viewer-content live-viewer-content">
                    <LogPane
                      ref={livePaneRef}
                      className="log-hang"
                      items={liveLines}
                      itemKey={(_line, index) => index}
                      renderItem={(line) => <VirtualLogLine line={line} />}
                      follow
                      onPinnedChange={setLiveFollowLatest}
                    />
                  </div>
                </>
              ) : !selectedLog ? (
                <div className="log-viewer-empty">
                  <FileText size={48} />
                  <p>Select a log file to view its contents</p>
                </div>
              ) : (
                <>
                  <div className="log-viewer-header">
                    <div>
                      <h3>{selectedLog.file.name}</h3>
                      <p className="log-viewer-meta">
                        {formatFileSize(selectedLog.file.size)} • {formatDate(selectedLog.file.modified)}
                      </p>
                    </div>
                    <div className="log-viewer-find">
                      <div className="logs-search-box">
                        <input
                          type="text"
                          placeholder="Search this log file…"
                          value={jobSearch}
                          onChange={(e) => handleJobSearchChange(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') runJobSearch()
                            if (e.key === 'Escape') clearJobSearch()
                          }}
                        />
                        {(jobSearch.trim() !== '' || jobFileSearch) && (
                          <button className="btn-icon btn-icon-sm logs-search-clear-inner" onClick={clearJobSearch} title="Clear search">
                            <X size={12} />
                          </button>
                        )}
                      </div>
                      <button className="btn-primary btn-log-search" onClick={runJobSearch} disabled={jobSearch.trim().length < 2}>
                        <Search size={14} />
                        Search
                      </button>
                      {jobFileSearch && (
                        <span
                          className="logs-match-nav"
                          title={`${jobFileSearch.total.toLocaleString()} matches in file${jobFileSearch.truncated ? `, showing last ${jobFileSearch.lines.length.toLocaleString()}` : ''}`}
                        >
                          <button className="btn-icon btn-icon-sm btn-icon-outlined" onClick={() => cycleJobMatch(-1)} title="Previous (older) match">
                            <ChevronUp size={14} />
                          </button>
                          <button className="btn-icon btn-icon-sm btn-icon-outlined" onClick={() => cycleJobMatch(1)} title="Next (newer) match">
                            <ChevronDown size={14} />
                          </button>
                          <span className="logs-match-counter">
                            {jobFileSearch.lines.length === 0 ? '0 / 0'
                              : `${(jobMatchClamped + 1).toLocaleString()} / ${jobFileSearch.lines.length.toLocaleString()}`}
                          </span>
                        </span>
                      )}
                    </div>
                    <button
                      className="btn-secondary"
                      onClick={() => handleDownload(selectedLog.type, selectedLog.file.name)}
                    >
                      <Download size={18} />
                      Download
                    </button>
                  </div>
                  <div className="log-viewer-content">
                    {loadingContent ? (
                      <div className="log-viewer-loading">
                        <RefreshCw size={24} className="spinning" />
                        <p>Loading log content...</p>
                      </div>
                    ) : !logContent ? (
                      <div className="no-logs">Log file is empty</div>
                    ) : jobFileSearch ? (
                      jobFileSearch.lines.length === 0 ? (
                        <div className="no-logs">No matches in this log file</div>
                      ) : (
                        <LogPane
                          key="job-search"
                          ref={jobSearchPaneRef}
                          className="log-hang"
                          items={jobFileSearch.lines.slice(jobResultOffset)}
                          itemKey={(lineIndex) => lineIndex}
                          renderItem={(lineIndex, index) => (
                            <VirtualLogLine
                              line={jobLines[lineIndex]}
                              term={jobFileSearch.term}
                              active={jobResultOffset + index === jobMatchClamped}
                            />
                          )}
                          onStartReached={extendJobResults}
                          header={jobResultOffset > 0 ? (
                            <div className="logs-history-note">
                              — {jobResultOffset.toLocaleString()} older matches — scroll up to load —
                            </div>
                          ) : null}
                          initialBottom
                        />
                      )
                    ) : (
                      jobFileViewer
                    )}
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export default Logs
