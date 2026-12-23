import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { TMDB_TYPES } from '../utils/mediaTypes'
import { useHiddenPosterStyles } from '../hooks/useHiddenPosterStyles'
import { useNavigate, useLocation } from 'react-router-dom'
import { Bell, BookOpen, Check, CircleHelp, Info, Clapperboard, Clapperboard as MovieIcon, FolderOpen, LayoutGrid, Monitor, Paintbrush, Play, Plus, Save, Search, SlidersHorizontal, Sparkles, Trash2, Tv } from 'lucide-react'
import {
  getApiErrorMessage,
  Drive,
  checkTmdbPosterAvailability,
  posterCheckKey,
  getDrives,
  getMakerMonitorConfig,
  getMakerMonitorLastResult,
  getSettings,
  MakerMonitorConfig,
  MakerMonitorLibraryResult,
  MakerMonitorRunResponse,
  MakerMonitorShowResult,
  MonitorAlertAction,
  PosterAvailability,
  runMakerMonitor,
  saveBulkSettings,
  saveMakerMonitorConfig,
  setMakerMonitorAlert,
  downloadPhotoshopPlugin,
  searchTmdb,
  TmdbSearchFilter,
  TmdbSearchResult,
  type TmdbSearchIds,
} from '../api/client'
import TmdbItemCard, { derivePsdConfig, type PsdConfig } from '../components/maker-tools/TmdbItemCard'
import UnmatchedMakerTab from '../components/maker-tools/UnmatchedMakerTab'
import ArtworkFinderPanel from '../components/maker-tools/ArtworkFinderPanel'
import RemindersTab from '../components/maker-tools/RemindersTab'
import MonitorAlertControls from '../components/maker-tools/MonitorAlertControls'
import { useReminders } from '../contexts/RemindersContext'
import { useToast } from '../components/Toast'
import { useAppEvents } from '../contexts/AppEventsContext'
import './maker-tools/base.css'
import './maker-tools/search.css'
import './maker-tools/gallery.css'
import './maker-tools/psd.css'
import './maker-tools/unmatched.css'
import './maker-tools/artwork.css'
import './maker-tools/reminders.css'
import Toolbar from '../components/Toolbar'
import IdarrScopePicker from '../components/maker-tools/IdarrScopePicker'
import MakerScopeRow from '../components/maker-tools/MakerScopeRow'
import { publishUploadPreferences, readUploadPreferences, type UploadPreferences } from '../components/community/useIdarrQuickAdd'
import Modal from '../components/Modal'
import Tabs from '../components/Tabs'
import { jobIsActive } from '../utils/jobStatuses'

type ResultTab = string
type DiscoveryTab = 'series' | 'movies'
type MainTab = 'monitor' | 'tmdb-search' | 'unmatched' | 'artwork' | 'reminders'
type MonitorFilter = 'all' | 'needed' | 'ready'

const DEFAULT_MONITOR_CONFIG: MakerMonitorConfig = {
  tmdb_api_key: '',
  lookahead_days: 21,
  missing_retention_days: 2,
  drive_ids: [],
  enable_discovery: true,
  discovery_popularity: 1,
  discovery_vote_count: 0,
  discovery_max_results: 25,
  discovery_languages: ['en', 'ko', 'ja', 'zh', 'es'],
}

const cloneMonitorConfig = (value: MakerMonitorConfig): MakerMonitorConfig => ({
  tmdb_api_key: String(value.tmdb_api_key || ''),
  lookahead_days: Number(value.lookahead_days || 21),
  missing_retention_days: Number.isFinite(Number(value.missing_retention_days)) ? Math.max(0, Number(value.missing_retention_days)) : 2,
  drive_ids: Array.isArray(value.drive_ids)
    ? value.drive_ids.map((driveId) => Number(driveId)).filter((driveId) => Number.isFinite(driveId) && driveId > 0)
    : [],
  enable_discovery: Boolean(value.enable_discovery),
  discovery_popularity: Number.isFinite(Number(value.discovery_popularity)) ? Number(value.discovery_popularity) : 1,
  discovery_vote_count: Number.isFinite(Number(value.discovery_vote_count)) ? Number(value.discovery_vote_count) : 0,
  discovery_max_results: Number.isFinite(Number(value.discovery_max_results)) ? Number(value.discovery_max_results) : 25,
  discovery_languages: Array.isArray(value.discovery_languages)
    ? value.discovery_languages.map((item) => String(item).trim().toLowerCase()).filter(Boolean)
    : ['en', 'ko', 'ja', 'zh', 'es'],
})

// Monitor entries carry a TMDB homepage like ".../movie/123" or ".../tv/123";
// pull the id + type so we can render the poster-maker card for them.
function parseTmdbHomepage(homepage: string | undefined): { tmdb_id: number; media_type: 'movie' | 'tv' } | null {
  const m = (homepage || '').match(/themoviedb\.org\/(movie|tv)\/(\d+)/)
  return m ? { media_type: m[1] as 'movie' | 'tv', tmdb_id: Number(m[2]) } : null
}

// Small info button that pops the field's description on demand — keeps the settings modal
// compact. Matches the app's info-button convention (blue lucide Info icon, dark #252525 popup,
// like the drive-id tooltip on GDrives). Dismissed by clicking anywhere — outside or on the popup.
function InfoTip({ children }: { children: ReactNode }) {
  const [pos, setPos] = useState<{ top?: number; bottom?: number; left: number } | null>(null)
  const wrapRef = useRef<HTMLSpanElement>(null)
  const open = pos !== null
  useEffect(() => {
    if (!open) return
    const close = () => setPos(null)
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) close()
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('scroll', close, true)   // the modal body scrolls under a fixed popup
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('scroll', close, true)
    }
  }, [open])
  const toggle = (e: React.MouseEvent) => {
    e.preventDefault(); e.stopPropagation()
    if (open) { setPos(null); return }
    // Fixed positioning so the scrolling modal body can't clip the popup; flip above the icon
    // when there isn't room below.
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect()
    const left = Math.max(8, Math.min(r.left, window.innerWidth - 296))
    if (r.bottom + 190 > window.innerHeight) setPos({ bottom: window.innerHeight - r.top + 4, left })
    else setPos({ top: r.bottom + 4, left })
  }
  return (
    <span className="psd-info-wrap" ref={wrapRef}>
      <button type="button" className="btn-icon btn-icon-sm psd-info-btn" aria-label="More info" onClick={toggle}>
        <Info size={13} />
      </button>
      {open && (
        <span
          className="psd-info-pop"
          style={{ top: pos.top, bottom: pos.bottom, left: pos.left }}
          onClick={(e) => { e.preventDefault(); e.stopPropagation(); setPos(null) }}
        >
          {children}
        </span>
      )}
    </span>
  )
}

function MakerTools() {
  const hiddenStyles = useHiddenPosterStyles()
  const navigate = useNavigate()
  const location = useLocation()
  const [activeTab, setActiveTab] = useState<MainTab>('tmdb-search')
  const [drives, setDrives] = useState<Drive[]>([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [running, setRunning] = useState(false)
  const [startedJobId, setStartedJobId] = useState<number | null>(null)
  const [config, setConfig] = useState<MakerMonitorConfig>(DEFAULT_MONITOR_CONFIG)
  const [modalConfig, setModalConfig] = useState<MakerMonitorConfig>(DEFAULT_MONITOR_CONFIG)
  const [showConfigModal, setShowConfigModal] = useState(false)
  const [result, setResult] = useState<MakerMonitorRunResponse | null>(null)
  const [resultTab, setResultTab] = useState<ResultTab>('')
  const [discoveryTab, setDiscoveryTab] = useState<DiscoveryTab>('series')
  const [modalDiscoveryLanguagesInput, setModalDiscoveryLanguagesInput] = useState('en, ko, ja, zh, es')
  const [tmdbQuery, setTmdbQuery] = useState('')
  const [monitorFilter, setMonitorFilter] = useState<MonitorFilter>('all')
  const [alertBusyKey, setAlertBusyKey] = useState<string | null>(null)
  const [tmdbFilter, setTmdbFilter] = useState<TmdbSearchFilter>('all')
  const [tmdbSearching, setTmdbSearching] = useState(false)
  const [tmdbResults, setTmdbResults] = useState<TmdbSearchResult[] | null>(null)
  const [tmdbError, setTmdbError] = useState<string | null>(null)
  const [tmdbHelpExpanded, setTmdbHelpExpanded] = useState(false)
  const [posterAvailability, setPosterAvailability] = useState<Record<string, PosterAvailability>>({})
  const [posterAvailabilityChecked, setPosterAvailabilityChecked] = useState(false)
  // PSD export settings (used in config modal and passed to TmdbItemCard).
  // CL2K = the existing keys (default style); MM2K = the *_mm2k counterparts.
  const [psdExportFolder, setPsdExportFolder] = useState('')
  const [psdTemplatePath, setPsdTemplatePath] = useState('')
  const [psdImageExportFolder, setPsdImageExportFolder] = useState('')
  const [logoExportFolder, setLogoExportFolder] = useState('')          // panel Logo button (Photopea/Photoshop)
  const [artworkLogoExportFolder, setArtworkLogoExportFolder] = useState('')   // gallery logo save button
  const [backgroundExportFolder, setBackgroundExportFolder] = useState('')
  const [squareartExportFolder, setSquareartExportFolder] = useState('')
  const [posterExportFolder, setPosterExportFolder] = useState('')       // panel Poster button (selected layer)
  const [requestExportPicker, setRequestExportPicker] = useState(true)   // Requests Upload lists server exports first
  // Requests Upload: the IDarr toggle (shared with the Requests page) + whether it still posts to Discord.
  const [requestUpload, setRequestUpload] = useState<UploadPreferences>({ enabled: false, idarrAction: 'discord_idarr' })
  const [psdDefaultEditor, setPsdDefaultEditor] = useState<'photopea' | 'photoshop'>('photopea')
  const [psdExportFolderMm2k, setPsdExportFolderMm2k] = useState('')
  const [psdTemplatePathMm2k, setPsdTemplatePathMm2k] = useState('')
  const [psdImageExportFolderMm2k, setPsdImageExportFolderMm2k] = useState('')
  const [psdOpenPhotopea, setPsdOpenPhotopea] = useState(false)
  const [psdSameTab, setPsdSameTab] = useState(false)
  const [tvdbEnabled, setTvdbEnabled] = useState(false)   // gallery's TheTVDB source tab
  const [fanartEnabled, setFanartEnabled] = useState(false)   // gallery's fanart.tv source tab
  const [appleEnabled, setAppleEnabled] = useState(false)   // gallery's Apple TV source tab
  const [geminiEnabled, setGeminiEnabled] = useState(false)   // Remove Text button on gallery previews
  const [psdPosterFitBorder, setPsdPosterFitBorder] = useState(false)
  const [showPsdConfigModal, setShowPsdConfigModal] = useState(false)
  const { showToast } = useToast()
  const reminderCount = useReminders()?.reminders.length ?? 0

  const { jobs, unmatchedStats, makerMonitorNeededCount, refreshMakerMonitorNeededCount } = useAppEvents()
  const completionHandledRef = useRef(false)
  const prevIsMonitorJobActiveRef = useRef(false)
  const tmdbCacheRef = useRef<Map<string, TmdbSearchResult[]>>(new Map())

  const isMonitorJobActive = useMemo(() => {
    return jobs.some((job) => {
      if (job.job_type !== 'maker_monitor') {
        return false
      }
      return jobIsActive(job.status)
    })
  }, [jobs])

  const startedMonitorJob = useMemo(() => {
    if (!startedJobId) {
      return null
    }
    return jobs.find((job) => job.id === startedJobId) || null
  }, [jobs, startedJobId])

  const applyMonitorResult = (monitorResult: MakerMonitorRunResponse) => {
    setResult(monitorResult)

    if (monitorResult.libraries.length > 0) {
      const first = monitorResult.libraries[0]
      setResultTab(`lib-${first.library_name}-${first.library_type}`)
    } else if ((monitorResult.discovery?.shows.length || 0) + (monitorResult.discovery?.movies.length || 0) > 0) {
      setResultTab('discovery')
    }
  }

  const refreshMonitorLastResult = async () => {
    const lastResult = await getMakerMonitorLastResult()
    if (lastResult) {
      applyMonitorResult(lastResult)
    }
  }

  useEffect(() => {
    const load = async () => {
      try {
        setLoading(true)
        const [fetched, driveList] = await Promise.all([
          getMakerMonitorConfig(),
          getDrives(),
        ])
        const normalizedConfig = cloneMonitorConfig(fetched)
        setConfig(normalizedConfig)
        setModalConfig(normalizedConfig)
        setModalDiscoveryLanguagesInput(normalizedConfig.discovery_languages.join(', '))
        setDrives(driveList)

        try {
          await refreshMonitorLastResult()
        } catch {
          // Non-blocking: page still works without persisted result
        }
      } catch (error) {
        showToast(getApiErrorMessage(error, 'Failed to load Maker Monitor config'), 'error')
      } finally {
        setLoading(false)
      }
    }
    void load()
  }, [showToast])

  useEffect(() => {
    getSettings().then((settings) => {
      const cfg = derivePsdConfig(settings)
      setPsdExportFolder(cfg.exportFolder)
      setPsdTemplatePath(cfg.templatePath)
      setPsdImageExportFolder(cfg.imageExportFolder)
      setPsdExportFolderMm2k(cfg.exportFolderMm2k)
      setPsdTemplatePathMm2k(cfg.templatePathMm2k)
      setPsdImageExportFolderMm2k(cfg.imageExportFolderMm2k)
      setPsdOpenPhotopea(cfg.openPhotopea)
      setPsdSameTab(cfg.sameTab)
      setTvdbEnabled(cfg.tvdbEnabled)
      setFanartEnabled(cfg.fanartEnabled)
      setAppleEnabled(cfg.appleEnabled)
      setGeminiEnabled(cfg.geminiEnabled)
      setPsdPosterFitBorder((settings.psd_poster_fit_border || '').trim().toLowerCase() === 'true')
      setLogoExportFolder((settings.logo_export_folder || '').trim())
      setArtworkLogoExportFolder((settings.artwork_logo_export_folder || '').trim())
      setBackgroundExportFolder((settings.background_export_folder || '').trim())
      setSquareartExportFolder((settings.squareart_export_folder || '').trim())
      setPosterExportFolder((settings.poster_export_folder || '').trim())
      setRequestExportPicker((settings.request_export_picker || '').trim().toLowerCase() !== 'false')
      setRequestUpload(readUploadPreferences(settings))
      setPsdDefaultEditor(cfg.defaultEditor)
    }).catch(() => {
      // Non-blocking: page still works with empty defaults
    })
  }, [])

  const addDriveSelection = () => {
    setModalConfig((previous) => {
      const next = cloneMonitorConfig(previous)
      next.drive_ids.push(0)
      return next
    })
  }

  const removeDriveSelection = (index: number) => {
    setModalConfig((previous) => {
      const next = cloneMonitorConfig(previous)
      next.drive_ids = next.drive_ids.filter((_, itemIndex) => itemIndex !== index)
      return next
    })
  }

  const updateDriveSelection = (index: number, selectedDriveId: number) => {
    setModalConfig((previous) => {
      const next = cloneMonitorConfig(previous)
      next.drive_ids[index] = selectedDriveId
      return next
    })
  }

  const openConfigModal = () => {
    const normalized = cloneMonitorConfig(config)
    setModalConfig(normalized)
    setModalDiscoveryLanguagesInput(normalized.discovery_languages.join(', '))
    setShowConfigModal(true)
  }

  const closeConfigModal = () => {
    setShowConfigModal(false)
  }

  const openPsdConfigModal = () => setShowPsdConfigModal(true)
  const closePsdConfigModal = () => setShowPsdConfigModal(false)

  const handleSavePsdConfig = async () => {
    try {
      setSaving(true)
      await saveBulkSettings({
        psd_export_folder: psdExportFolder.trim(),
        psd_template_path: psdTemplatePath.trim(),
        psd_image_export_folder: psdImageExportFolder.trim(),
        psd_export_folder_mm2k: psdExportFolderMm2k.trim(),
        psd_template_path_mm2k: psdTemplatePathMm2k.trim(),
        psd_image_export_folder_mm2k: psdImageExportFolderMm2k.trim(),
        psd_open_photopea: String(psdOpenPhotopea),
        psd_photopea_same_tab: String(psdSameTab),
        psd_poster_fit_border: String(psdPosterFitBorder),
        logo_export_folder: logoExportFolder.trim(),
        artwork_logo_export_folder: artworkLogoExportFolder.trim(),
        background_export_folder: backgroundExportFolder.trim(),
        squareart_export_folder: squareartExportFolder.trim(),
        poster_export_folder: posterExportFolder.trim(),
        request_export_picker: String(requestExportPicker),
        idarr_quick_add_community: String(requestUpload.enabled),
        community_upload_action: requestUpload.idarrAction,
        psd_default_editor: psdDefaultEditor,
      })
      publishUploadPreferences(requestUpload)
      showToast('PSD settings saved', 'success')
      setShowPsdConfigModal(false)
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to save PSD settings'), 'error')
    } finally {
      setSaving(false)
    }
  }

  const handleSaveConfig = async () => {
    try {
      setSaving(true)
      const normalizedPayload = cloneMonitorConfig(modalConfig)
      const saved = await saveMakerMonitorConfig(normalizedPayload)
      const normalized = cloneMonitorConfig(saved)
      setConfig(normalized)
      setModalConfig(normalized)
      setModalDiscoveryLanguagesInput(normalized.discovery_languages.join(', '))
      setShowConfigModal(false)
      showToast('Monitor configuration saved', 'success')
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to save monitor configuration'), 'error')
    } finally {
      setSaving(false)
    }
  }

  const handleRunMonitor = async () => {
    if (isMonitorJobActive) {
      showToast('Monitor is already running', 'error')
      return
    }

    try {
      setRunning(true)
      completionHandledRef.current = false
      const response = await runMakerMonitor({ config, save_config: true })
      setStartedJobId(response.job_id)
      showToast(response.message || 'Monitor scan queued in background', 'success')
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to run monitor scan'), 'error')
    } finally {
      setRunning(false)
    }
  }

  useEffect(() => {
    if (!startedMonitorJob || completionHandledRef.current) {
      return
    }

    if (startedMonitorJob.status === 'completed') {
      completionHandledRef.current = true
      void (async () => {
        try {
          await refreshMonitorLastResult()
        } catch {
          // non-blocking; preserve current UI result if fetch fails
        } finally {
          showToast('Monitor scan completed', 'success')
          setStartedJobId(null)
        }
      })()
      return
    }

    if (startedMonitorJob.status === 'failed') {
      completionHandledRef.current = true
      showToast(startedMonitorJob.error || 'Monitor scan failed', 'error')
      setStartedJobId(null)
    }
  }, [showToast, startedMonitorJob])

  useEffect(() => {
    const wasActive = prevIsMonitorJobActiveRef.current
    prevIsMonitorJobActiveRef.current = isMonitorJobActive

    if (wasActive && !isMonitorJobActive) {
      void refreshMonitorLastResult().catch(() => {})
    }
  }, [isMonitorJobActive])

  const changeMonitorAlert = async (library: MakerMonitorLibraryResult, show: MakerMonitorShowResult, action: MonitorAlertAction, remindDays?: number) => {
    setAlertBusyKey(`${library.library_name}-${show.tmdb_id}-${show.season_number}`)
    try {
      const alert = await setMakerMonitorAlert({
        library_name: library.library_name,
        library_type: library.library_type,
        tmdb_id: show.tmdb_id,
        season_number: show.season_number,
        action,
        remind_days: remindDays,
      })
      setResult((previous) => previous && {
        ...previous,
        libraries: previous.libraries.map((lib) => (lib.library_name !== library.library_name || lib.library_type !== library.library_type ? lib : {
          ...lib,
          shows: lib.shows.map((item) => (item.tmdb_id === show.tmdb_id && item.season_number === show.season_number ? { ...item, alert } : item)),
        })),
      })
      void refreshMakerMonitorNeededCount()
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to change the alert'), 'error')
    } finally {
      setAlertBusyKey(null)
    }
  }

  const sortedLibraryResults = useMemo(() => {
    if (!result) {
      return []
    }
    return [...result.libraries].sort((left, right) => left.library_name.localeCompare(right.library_name))
  }, [result])

  const availableDrives = useMemo(() => {
    return drives
      .filter((drive) => !drive.is_deprecated)
      .sort((left, right) => left.name.localeCompare(right.name))
  }, [drives])

  // Shared config passed to every maker card on this page (search / monitor / unmatched).
  // These cards carry no style tag, so exports default to CL2K.
  const psdConfig = useMemo<PsdConfig>(() => ({
    exportFolder: psdExportFolder,
    templatePath: psdTemplatePath,
    imageExportFolder: psdImageExportFolder,
    exportFolderMm2k: psdExportFolderMm2k,
    templatePathMm2k: psdTemplatePathMm2k,
    imageExportFolderMm2k: psdImageExportFolderMm2k,
    openPhotopea: psdOpenPhotopea,
    sameTab: psdSameTab,
    defaultEditor: psdDefaultEditor,
    logoFolderSet: !!artworkLogoExportFolder.trim(),
    backgroundFolderSet: !!backgroundExportFolder.trim(),
    squareartFolderSet: !!squareartExportFolder.trim(),
    tvdbEnabled,
    fanartEnabled,
    appleEnabled,
    geminiEnabled,
  }), [psdExportFolder, psdTemplatePath, psdImageExportFolder, psdExportFolderMm2k, psdTemplatePathMm2k, psdImageExportFolderMm2k, psdOpenPhotopea, psdSameTab, psdDefaultEditor, artworkLogoExportFolder, backgroundExportFolder, squareartExportFolder, tvdbEnabled, fanartEnabled, appleEnabled, geminiEnabled])

  const selectedDriveIdSet = useMemo(() => {
    return new Set(modalConfig.drive_ids.filter((driveId) => driveId > 0))
  }, [modalConfig.drive_ids])

  const discoveryTotals = useMemo(() => {
    const shows = result?.discovery?.shows || []
    const movies = result?.discovery?.movies || []
    return {
      shows,
      movies,
      total: shows.length + movies.length,
    }
  }, [result])

  const activeResultTab = useMemo(() => {
    if (!result) {
      return ''
    }

    if (resultTab) {
      return resultTab
    }

    if (sortedLibraryResults.length > 0) {
      return `lib-${sortedLibraryResults[0].library_name}`
    }

    if (discoveryTotals.total > 0) {
      return 'discovery'
    }

    return ''
  }, [discoveryTotals.total, result, resultTab, sortedLibraryResults])

  const updateDiscoveryLanguages = (rawValue: string) => {
    setModalDiscoveryLanguagesInput(rawValue)
    const languages = rawValue
      .split(',')
      .map((item) => item.trim().toLowerCase())
      .filter(Boolean)

    setModalConfig((previous) => ({
      ...previous,
      discovery_languages: Array.from(new Set(languages)),
    }))
  }

  const handleTmdbSearch = async (queryOverride?: string, filterOverride?: TmdbSearchFilter, ids?: TmdbSearchIds) => {
    const query = (queryOverride ?? tmdbQuery).trim()
    if (!query) return
    const filter = filterOverride ?? tmdbFilter
    const idKey = ids ? `${ids.tmdb_id ?? ''}/${ids.tvdb_id ?? ''}/${ids.imdb_id ?? ''}` : ''
    const cacheKey = `${filter}::${query.toLowerCase()}::${idKey}`
    const cached = tmdbCacheRef.current.get(cacheKey)
    if (cached) {
      setTmdbResults(cached)
      setTmdbError(null)
      setPosterAvailabilityChecked(false)
      void fetchPosterAvailability(cached)
      return
    }
    setTmdbSearching(true)
    setTmdbError(null)
    setTmdbResults(null)
    setPosterAvailability({})
    setPosterAvailabilityChecked(false)
    try {
      const results = await searchTmdb(query, filter, ids)
      tmdbCacheRef.current.set(cacheKey, results)
      setTmdbResults(results)
      void fetchPosterAvailability(results)
    } catch (error) {
      setTmdbError(getApiErrorMessage(error, 'Search failed'))
    } finally {
      setTmdbSearching(false)
    }
  }

  const fetchPosterAvailability = async (results: TmdbSearchResult[]) => {
    if (results.length === 0) return
    try {
      const items = results.map((r) => ({ tmdb_id: r.tmdb_id, tvdb_id: r.tvdb_id, title: r.title, year: r.year, media_type: r.media_type }))
      const availability = await checkTmdbPosterAvailability(items)
      setPosterAvailability(availability)
      setPosterAvailabilityChecked(true)
    } catch {
      // Non-critical — silently ignore errors
    }
  }

  // Handle incoming search from other pages — via navigation state (same tab) or a
  // ?tmdbSearch= query param (when opened in a new tab, where router state is unavailable).
  useEffect(() => {
    const params = new URLSearchParams(location.search)
    const state = location.state as { tmdbSearch?: string; tmdbType?: string } | null
    const query = state?.tmdbSearch ?? params.get('tmdbSearch')
    if (query) {
      // Optional pre-filter to the item's known media type so the search lands on
      // movie/tv/collection instead of "all".
      const rawType = state?.tmdbType ?? params.get('type')
      const valid: TmdbSearchFilter[] = [...TMDB_TYPES]
      const filter = valid.includes(rawType as TmdbSearchFilter) ? (rawType as TmdbSearchFilter) : null
      // Carried *arr ids (new-tab URL params) → resolve the exact match by id and pin it.
      const tmdbId = Number(params.get('tmdbId')) || undefined
      const tvdbId = Number(params.get('tvdbId')) || undefined
      const imdbId = params.get('imdbId') || undefined
      const ids: TmdbSearchIds | undefined = (tmdbId || tvdbId || imdbId)
        ? { tmdb_id: tmdbId, tvdb_id: tvdbId, imdb_id: imdbId }
        : undefined
      setTmdbQuery(query)
      setActiveTab('tmdb-search')
      if (filter) setTmdbFilter(filter)
      void handleTmdbSearch(query, filter ?? undefined, ids)
      navigate(location.pathname, { replace: true, state: null })
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const handleSearchOnTmdbTab = (name: string, date?: string) => {
    const year = date?.slice(0, 4) ?? ''
    const query = `${name} ${year}`.trim()
    setTmdbQuery(query)
    setActiveTab('tmdb-search')
    void handleTmdbSearch(query)
  }

  const handleTmdbFilterChange = (filter: TmdbSearchFilter) => {
    setTmdbFilter(filter)
    if (tmdbQuery.trim()) {
      void handleTmdbSearch(undefined, filter)
    }
  }

  const openSchedulingSettings = () => {
    localStorage.setItem('posterflow.settings.activeTab', 'scheduling')
    navigate('/settings')
  }

  const openNotificationSettings = () => {
    localStorage.setItem('posterflow.settings.activeTab', 'notifications')
    navigate('/settings')
  }

  const groupedDiscoveryItems = useMemo(() => {
    const source = discoveryTab === 'series' ? discoveryTotals.shows : discoveryTotals.movies
    const grouped = new Map<string, typeof source>()

    source
      .slice()
      .sort((left, right) => String(left.date || '').localeCompare(String(right.date || '')))
      .forEach((item) => {
        const language = String(item.language || 'EN').toUpperCase()
        const existing = grouped.get(language) || []
        existing.push(item)
        grouped.set(language, existing)
      })

    return grouped
  }, [discoveryTab, discoveryTotals.movies, discoveryTotals.shows])

  return (
    <div className="page-container maker-tools-page">
      <div className="page-header maker-header">
        <h1>Maker Tools</h1>
        <p>Independent maker workflow tools and utilities.</p>
      </div>

      <Tabs
        ariaLabel="Maker tools tabs"
        value={activeTab}
        onChange={setActiveTab}
        items={[
          { key: 'tmdb-search', label: 'TMDB Search', icon: <Search size={16} /> },
          { key: 'unmatched', label: 'Unmatched', icon: <LayoutGrid size={16} /> },
          { key: 'artwork', label: 'Artwork', icon: <Paintbrush size={16} /> },
          {
            key: 'reminders',
            label: 'Reminders',
            icon: (
              <span className="maker-tab-icon">
                <Bell size={16} />
                {reminderCount > 0 && <span className="maker-tab-count">{reminderCount}</span>}
              </span>
            ),
          },
          {
            key: 'monitor',
            label: 'Monitor',
            icon: <Monitor size={16} />,
            badge: makerMonitorNeededCount > 0 ? <span className="tab-badge" title="Monitored items needing posters">{makerMonitorNeededCount}</span> : undefined,
          },
        ]}
      />

      {activeTab === 'monitor' && (
      <div className="maker-tools-panel">
        <Toolbar
          title="Season Premieres Monitor"
          description="Tracks upcoming season premieres and highlights missing posters. Results appear below and persist after refresh."
        >
            <div className="btn-pair">
              <button className="btn-toolbar btn-toolbar-link" type="button" onClick={openSchedulingSettings} disabled={saving || loading || running || isMonitorJobActive}>
                Scheduling
              </button>
              <button className="btn-toolbar btn-toolbar-link" type="button" onClick={openNotificationSettings} disabled={saving || loading || running || isMonitorJobActive}>
                Discord
              </button>
            </div>
            <button className="btn-toolbar" type="button" onClick={openConfigModal} disabled={saving || loading || running || isMonitorJobActive}>
              <SlidersHorizontal size={16} /> Configure
            </button>
            <button className="btn-toolbar btn-primary" type="button" onClick={handleRunMonitor} disabled={saving || loading || running || isMonitorJobActive}>
              <Play size={16} /> {(running || isMonitorJobActive) ? 'Running...' : 'Run Monitor'}
            </button>
        </Toolbar>

        {result && (
          <div className="maker-results">
            <MakerScopeRow control={<IdarrScopePicker />}>
            <div className="pf-subtabs" role="tablist" aria-label="Monitor result tabs">
              {sortedLibraryResults.map((libraryResult) => {
                const tabKey = `lib-${libraryResult.library_name}-${libraryResult.library_type}`
                return (
                  <button
                    key={tabKey}
                    type="button"
                    className={activeResultTab === tabKey ? 'active' : ''}
                    onClick={() => setResultTab(tabKey)}
                  >
                    {libraryResult.library_name} ({libraryResult.library_type})
                  </button>
                )
              })}

              {discoveryTotals.total > 0 && (
                <button
                  type="button"
                  className={activeResultTab === 'discovery' ? 'active' : ''}
                  onClick={() => setResultTab('discovery')}
                >
                  <Sparkles size={13} /> New Releases
                </button>
              )}
            </div>
            </MakerScopeRow>

            {sortedLibraryResults.map((libraryResult) => {
              const tabKey = `lib-${libraryResult.library_name}-${libraryResult.library_type}`
              if (activeResultTab !== tabKey) {
                return null
              }

              const postersReady = Math.max(0, libraryResult.premieres_found - libraryResult.posters_needed)
              const visibleShows = libraryResult.shows
                .filter((show) => monitorFilter === 'all' || (monitorFilter === 'needed' ? !show.poster_exists : show.poster_exists))
                .sort((left, right) => String(left.date || '').localeCompare(String(right.date || '')))
              const emptyMessage = libraryResult.shows.length === 0
                ? 'No upcoming premieres found in this drive.'
                : monitorFilter === 'needed' ? 'Every upcoming premiere here already has a poster.' : 'No upcoming premieres here have a poster yet.'

              return (
                <div className="maker-result-panel" key={tabKey}>
                  <div className="maker-library-stats">
                    <div className="stat-card"><span>{libraryResult.total_scanned}</span><small>Unique Shows</small></div>
                    <div className="stat-card"><span>{libraryResult.premieres_found}</span><small>Premieres Found</small></div>
                    <div className="stat-card"><span>{libraryResult.posters_needed}</span><small>Posters Needed</small></div>
                    <div className="stat-card"><span>{postersReady}</span><small>Ready to Go</small></div>
                  </div>

                  <div className="tmdb-filter-bar pf-subtabs" role="group" aria-label="Filter premieres by poster status">
                    {(['all', 'needed', 'ready'] as MonitorFilter[]).map((f) => (
                      <button
                        key={f}
                        type="button"
                        className={monitorFilter === f ? 'active' : ''}
                        onClick={() => setMonitorFilter(f)}
                      >
                        {f === 'all' && <>All ({libraryResult.shows.length})</>}
                        {f === 'needed' && <><Paintbrush size={13} /> Needs Poster ({libraryResult.posters_needed})</>}
                        {f === 'ready' && <><Check size={13} /> Poster Ready ({postersReady})</>}
                      </button>
                    ))}
                  </div>

                  <div className="maker-show-list full-width">
                    {visibleShows.length === 0 && <p className="text-dim">{emptyMessage}</p>}

                    {visibleShows
                      .map((show) => {
                        const key = `${libraryResult.library_name}-${show.tmdb_id}-${show.season_number}`
                        const tmdbId = Number(show.tmdb_id)
                        const hasTmdb = Number.isFinite(tmdbId) && tmdbId > 0
                        const quiet = !!show.alert && show.alert.state !== 'on'
                        return (
                        <div className={`maker-show-entry ${show.poster_exists ? 'ready' : quiet ? 'quiet' : 'todo'}`} key={key}>
                        <div className="maker-show-item">
                          <div className="maker-show-main">
                            <a href={show.homepage} target="_blank" rel="noreferrer">{show.name}{show.first_air_year ? <> <span className="tmdb-result-year">{show.first_air_year}</span></> : ''}</a>
                            <span title={show.date_source === 'tvdb' ? 'Premiere date from TheTVDB — the same source Sonarr uses' : show.date_source === 'tmdb' ? 'Premiere date from TMDB' : undefined}>{show.season_number === 0 ? 'Specials' : `Season ${show.season_number}`} starts: {show.date}</span>
                          </div>
                          <div className="maker-badges wrap">
                            <span className="badge badge-grey">Season Premiere</span>
                            <span className={`badge ${show.poster_exists ? 'badge-green' : 'badge-orange'}`}>
                              {show.poster_exists ? <Check size={13} /> : <Paintbrush size={13} />}
                              {show.poster_exists ? 'Poster Ready' : 'Needs Poster'}
                            </span>
                            {show.alert && (
                              <MonitorAlertControls
                                alert={show.alert}
                                busy={alertBusyKey === key}
                                onChange={(action, remindDays) => void changeMonitorAlert(libraryResult, show, action, remindDays)}
                              />
                            )}
                            <button
                              type="button"
                              className="maker-tmdb-search-btn"
                              title="Search TMDB tab"
                              onClick={() => handleSearchOnTmdbTab(show.name, show.first_air_year || undefined)}
                            >
                              <Search size={12} /> Maker
                            </button>
                          </div>
                        </div>
                        <div className="maker-card-panel">
                          <TmdbItemCard
                            item={{ tmdb_id: hasTmdb ? tmdbId : 0, media_type: 'tv', title: show.name, year: show.first_air_year, overview: show.overview || '', poster_url: show.poster_url || '', homepage: hasTmdb ? show.homepage : '', imdb_id: show.imdb_id || null, tvdb_id: show.tvdb_id ?? null }}
                            psdConfig={psdConfig}
                            posterAvailability={posterAvailability[posterCheckKey({ tmdb_id: hasTmdb ? tmdbId : 0, tvdb_id: show.tvdb_id }) ?? '']}
                            posterAvailabilityChecked={posterAvailabilityChecked}
                            hideTitle
                          />
                        </div>
                        </div>
                        )
                      })}
                  </div>
                </div>
              )
            })}

            {activeResultTab === 'discovery' && discoveryTotals.total > 0 && (
              <div className="maker-result-panel">
                <div className="maker-library-stats">
                  <div className="stat-card"><span>{discoveryTotals.shows.length}</span><small>New Series</small></div>
                  <div className="stat-card"><span>{discoveryTotals.movies.length}</span><small>New Movies</small></div>
                  <div className="stat-card"><span>{discoveryTotals.total}</span><small>Total Found</small></div>
                </div>

                <div className="maker-subtabs pf-subtabs">
                  <button type="button" className={discoveryTab === 'series' ? 'active' : ''} onClick={() => setDiscoveryTab('series')}>
                    <Tv size={13} /> Series
                  </button>
                  <button type="button" className={discoveryTab === 'movies' ? 'active' : ''} onClick={() => setDiscoveryTab('movies')}>
                    <Clapperboard size={13} /> Movies
                  </button>
                </div>

                {Array.from(groupedDiscoveryItems.entries()).map(([language, items]) => (
                  <div className="maker-language-group" key={`${discoveryTab}-${language}`}>
                    <h4>{language}</h4>
                    <div className="maker-show-list full-width">
                      {items.map((item) => {
                        const key = `${discoveryTab}-${item.type}-${item.homepage}`
                        const parsed = parseTmdbHomepage(item.homepage)
                        return (
                        <div className={`maker-show-entry ${item.statuses.some((status) => status.have || status.synced) ? 'ready' : 'todo'}`} key={key}>
                        <div className="maker-show-item">
                          <div className="maker-show-main">
                            <div className="maker-show-title-row">
                              <a href={item.homepage} target="_blank" rel="noreferrer">{item.name}{item.date?.slice(0, 4) ? <> <span className="tmdb-result-year">{item.date.slice(0, 4)}</span></> : ''}</a>
                            </div>
                            <span>Release: {item.date || 'Unknown'} • Pop: {Math.round(Number(item.popularity || 0))}</span>
                          </div>

                          <div className="maker-badges wrap">
                            {(() => {
                              const hasAnyFound = item.statuses.some((status) => status.have || status.synced)

                              return item.statuses.map((status) => {
                                if (status.have) {
                                  const sourceLabel = status.have_sources.length > 0 ? ` (${status.have_sources.join(', ')})` : ''
                                  return <span className="badge badge-green" key={`${item.homepage}-${status.type}`}><Check size={13} /> {status.type}{sourceLabel}</span>
                                }
                                if (status.synced) {
                                  const sourceLabel = status.synced_sources.length > 0 ? ` (${status.synced_sources.join(', ')})` : ''
                                  return <span className="badge badge-blue" key={`${item.homepage}-${status.type}`}><Sparkles size={13} /> {status.type}{sourceLabel}</span>
                                }

                                if (hasAnyFound) {
                                  return <span className="badge badge-grey" key={`${item.homepage}-${status.type}`}>{status.type}</span>
                                }

                                return <span className="badge badge-orange" key={`${item.homepage}-${status.type}`}><Paintbrush size={13} /> {status.type}</span>
                              })
                            })()}
                            <button
                              type="button"
                              className="maker-tmdb-search-btn"
                              title="Search TMDB tab"
                              onClick={() => handleSearchOnTmdbTab(item.name, item.date)}
                            >
                              <Search size={12} /> Maker
                            </button>
                          </div>
                        </div>
                        <div className="maker-card-panel">
                          <TmdbItemCard
                            item={{ tmdb_id: parsed ? parsed.tmdb_id : 0, media_type: parsed ? parsed.media_type : (discoveryTab === 'movies' ? 'movie' : 'tv'), title: item.name, year: item.date?.slice(0, 4) ?? '', overview: item.overview || '', poster_url: item.poster_url || '', homepage: parsed ? item.homepage : '', imdb_id: item.imdb_id || null, tvdb_id: item.tvdb_id ?? null }}
                            psdConfig={psdConfig}
                            posterAvailability={posterAvailability[posterCheckKey({ tmdb_id: parsed ? parsed.tmdb_id : 0, tvdb_id: item.tvdb_id }) ?? '']}
                            posterAvailabilityChecked={posterAvailabilityChecked}
                            hideTitle
                          />
                        </div>
                        </div>
                        )
                      })}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
      )}

      {activeTab === 'tmdb-search' && (
        <div className="maker-tools-panel">
          <Toolbar
            title="TMDB Search/PSD Export"
            description="Search TMDB for movies, TV shows, and collections. Browse posters, logos, and backdrops, then export directly to PSD."
            titleControl={
              <button
                type="button"
                className={`btn-toolbar ${tmdbHelpExpanded ? 'btn-primary' : ''}`}
                onClick={() => setTmdbHelpExpanded((v) => !v)}
                aria-expanded={tmdbHelpExpanded}
              >
                <BookOpen size={14} />
                How to Export PSDs
              </button>
            }
          >
            <button className="btn-toolbar" type="button" onClick={openPsdConfigModal}>
              <SlidersHorizontal size={16} /> Configure
            </button>
          </Toolbar>

          {/* Pops open under the toolbar; the toggle sits by the toolbar title (like Asset Upload). */}
          {tmdbHelpExpanded && (
            <div className="tmdb-search-help-body">
                  <p>Search TMDB for movies, TV shows, and collections to look up IDs and metadata.</p>
                  <ul>
                    <li><strong>By title</strong> — <code>The Office</code></li>
                    <li><strong>With year</strong> — <code>The Office (2005)</code> or <code>The Office 2005</code> (narrows results to that release year)</li>
                    <li><strong>Filter by type</strong> — use the All / Movies / TV Shows / Collections buttons below</li>
                    <li><strong>ID chips</strong> — click any TMDB / IMDB / TVDB chip to copy just the ID number</li>
                    <li><strong>Poster</strong> — click the poster thumbnail to enlarge it</li>
                  </ul>
                  <p>To build a PSD file from the search results:</p>
                  <ul>
                    <li><strong>Select images</strong> — click <strong>M</strong> on a movie poster or <strong>C</strong> on a collection poster to add it to your export with that tag. A show poster has <strong>S</strong> (show), <strong>CLS</strong> (complete limited series), <strong>0</strong> (Specials) and season numbers <strong>1</strong> to <strong>10</strong>. Logos use <strong>L</strong>. The tag button holds the other tags (later seasons, season years)</li>
                    <li><strong>Backdrops</strong> — switch to the Backdrops tab and click <strong>B</strong> to add a backdrop as a background layer (fit to height, no crop)</li>
                    <li><strong>Logo</strong> — switch to the Logos tab and click <strong>L</strong> to add a logo; it will be placed at the bottom, converted to white, and sized automatically based on its shape and density:
                      <ul>
                        <li><strong>Short/wide logos</strong> — logos with a low projected height are given a wider target width so they don't appear too small</li>
                        <li><strong>Sparse logos</strong> — logos with thin strokes or lots of transparent space are sized up slightly so delicate details remain visible</li>
                        <li><strong>Dense logos</strong> — logos with heavily filled or solid artwork are sized down, with wider logos shrinking more than narrower ones, to avoid an overpowering block of white</li>
                        <li><strong>Hard limits</strong> — no logo will exceed 800px wide; tall logos are also capped in height to stay within the lower third of the canvas</li>
                      </ul>
                    </li>
                    <li><strong>Logo as is</strong> — click <strong>O</strong> instead of <strong>L</strong> to keep the logo's own colors. It is sized and placed the same way</li>
                    <li><strong>Export PSD</strong> — two export buttons are always available in the gallery toolbar. Selecting images is optional — you can export a blank PSD or open an existing one without selecting anything:
                      <ul>
                        <li><strong>New Export</strong> — always creates a fresh PSD using your configured template (or the built-in default). With no images selected this gives you a blank template to start from. Any file in the export folder with the same name is overwritten from scratch.</li>
                        <li><strong>Use Existing PSD</strong> — opens an already-saved PSD from your export folder and injects any selected poster/logo/backdrop layers into it, preserving all your existing work (borders, text, effects). With no images selected it simply opens the existing file. It must be named <code>{'{'}title{'}'} ({'{'}year{'}'}).psd</code> and placed in the configured export folder. If no matching file is found, a prompt will guide you to either place the file there manually or upload it directly from your computer.</li>
                      </ul>
                    </li>
                    <li><strong>Open After Export</strong> — if the "Open After Export" toggle is enabled in Configure, the exported PSD opens in the selected editor: Photopea in a new tab, or queued for the Photoshop panel. By default each Photopea export opens its own tab; enable "Reuse one Photopea tab" to add exports as separate documents in a single tab (each still saves back to its own PSD)</li>
                    <li><strong>Multiple posters</strong> — you can add more than one poster; each becomes its own layer in the PSD</li>
                  </ul>
                </div>
              )}

          <div className="tmdb-search-panel">
            <div className="tmdb-search-bar">
              <Search size={18} className="tmdb-search-icon" />
              <input
                type="text"
                className="tmdb-search-input"
                placeholder="Search movies, TV shows, collections... add (year) to narrow results"
                value={tmdbQuery}
                onChange={(e) => setTmdbQuery(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') void handleTmdbSearch() }}
                autoFocus
              />
              <button
                className="btn-toolbar btn-primary"
                type="button"
                onClick={() => void handleTmdbSearch()}
                disabled={tmdbSearching || !tmdbQuery.trim()}
              >
                {tmdbSearching ? 'Searching...' : 'Search'}
              </button>
            </div>

            <MakerScopeRow control={<IdarrScopePicker />}>
            <div className="tmdb-filter-bar pf-subtabs">
              {(['all', ...TMDB_TYPES] as TmdbSearchFilter[]).map((f) => (
                <button
                  key={f}
                  type="button"
                  className={tmdbFilter === f ? 'active' : ''}
                  onClick={() => handleTmdbFilterChange(f)}
                >
                  {f === 'all' && 'All'}
                  {f === 'movie' && <><MovieIcon size={13} /> Movies</>}
                  {f === 'tv' && <><Tv size={13} /> TV Shows</>}
                  {f === 'collection' && <><FolderOpen size={13} /> Collections</>}
                </button>
              ))}
            </div>
            </MakerScopeRow>

            {tmdbError && <p className="tmdb-error">{tmdbError}</p>}

            {tmdbResults !== null && (
              tmdbResults.length === 0
                ? <p className="tmdb-empty">No results found.</p>
                : (
                  <div className="tmdb-results-grid">
                    {tmdbResults.map((item) => (
                      <TmdbItemCard
                        key={`${item.media_type}-${item.tmdb_id}`}
                        item={item}
                        posterAvailability={posterAvailability[posterCheckKey(item) ?? '']}
                        posterAvailabilityChecked={posterAvailabilityChecked}
                        psdConfig={psdConfig}
                      />
                    ))}
                  </div>
                )
            )}
          </div>
        </div>
      )}

      {activeTab === 'unmatched' && (
        <UnmatchedMakerTab
          unmatchedStats={unmatchedStats}
          psdConfig={psdConfig}
        />
      )}

      {activeTab === 'artwork' && <ArtworkFinderPanel />}

      {activeTab === 'reminders' && <RemindersTab psdConfig={psdConfig} />}

      {showPsdConfigModal && (
        <Modal onClose={closePsdConfigModal} size="xl" closeOnOverlay={false}>
          <Modal.Header title="TMDB Search/PSD Export Settings" />
          <Modal.Body>
            <div className="maker-card">
              {/* Top half: toggle settings on the left, artwork export folders on the right. */}
              <div className="psd-style-cols">
                <div>
                  <div className="maker-setting-row">
                    <div>
                      <span className="fw-medium">Fit Poster Inside Border</span>
                      <InfoTip>
                        Default export fills the full canvas, top-aligned and never cropped (tall or wide
                        art overhangs the canvas). Enable this to cover-fit posters into the
                        bordered area (25px side borders, top-aligned) down to the template&apos;s bottom
                        guide — the line where the bottom fade begins — scaling up so the art always
                        reaches it (non-2:3 posters may overhang the side borders slightly, centered).
                      </InfoTip>
                    </div>
                    <label className="toggle-switch">
                      <input
                        type="checkbox"
                        checked={psdPosterFitBorder}
                        onChange={(e) => setPsdPosterFitBorder(e.target.checked)}
                      />
                      <span className="toggle-slider" />
                    </label>
                  </div>
                  <div className="maker-setting-row">
                    <div>
                      <span className="fw-medium">Open After Export</span>
                      <InfoTip>
                        When enabled, exported PSD files automatically open in the selected Default Editor —
                        Photopea in a new tab (requires PosterFlow to be accessible over HTTPS), or queued for
                        the Photoshop panel. When disabled, exports just save to the export folder and the
                        Pea/PS toggle is hidden on the maker cards. If no export folder is configured, files
                        are saved temporarily to <code>/config/psd_cache</code>.
                      </InfoTip>
                    </div>
                    <label className="toggle-switch">
                      <input
                        type="checkbox"
                        checked={psdOpenPhotopea}
                        onChange={(e) => setPsdOpenPhotopea(e.target.checked)}
                      />
                      <span className="toggle-slider" />
                    </label>
                  </div>
                  {psdOpenPhotopea && (
          <>
                      <div className="maker-setting-row">
                        <div>
                          <span className="fw-medium">Default Editor</span>
                          <InfoTip>
                            Where the export buttons send a saved PSD by default — the per-export Pea/PS toggle
                            next to the export buttons starts on this choice. Photoshop mode queues the export for
                            the Posterflow panel running inside Photoshop (it polls this server and opens the PSD
                            itself); the panel needs its server connection configured.
                          </InfoTip>
                        </div>
                        <div className="editor-choice">
                          {([['photopea', 'Photopea'], ['photoshop', 'Photoshop']] as const).map(([val, label]) => (
                            <label key={val}>
                              <input
                                type="radio"
                                name="psd-default-editor"
                                checked={psdDefaultEditor === val}
                                onChange={() => setPsdDefaultEditor(val)}
                              />
                              {label}
                            </label>
                          ))}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-link psd-ccx-link--row"
                        title="Download the Posterflow panel for Photoshop — double-click the file to install it via Creative Cloud"
                        onClick={() => { void downloadPhotoshopPlugin().catch((err) => showToast(getApiErrorMessage(err, 'Failed to download the plugin'), 'error')) }}
                      >
                        Download the Photoshop panel (.ccx)
                      </button>
                    </>
                  )}
                  {psdOpenPhotopea && (
                    <div className="maker-setting-row">
                      <div>
                        <span className="fw-medium">Reuse one Photopea tab</span>
                        <InfoTip>
                          When enabled, exports open as <strong>separate documents in a single Photopea tab</strong>
                          {' '}instead of a new tab each time — handy for making one title in two styles side by side.
                          The first export opens the tab; later exports are added to it (each still saves back to its
                          own PSD). If you close that tab, the next export opens a fresh one.
                        </InfoTip>
                      </div>
                      <label className="toggle-switch">
                        <input
                          type="checkbox"
                          checked={psdSameTab}
                          onChange={(e) => setPsdSameTab(e.target.checked)}
                        />
                        <span className="toggle-slider" />
                      </label>
                    </div>
                  )}
                  <div className="maker-setting-row">
                    <div>
                      <span className="fw-medium">Requests Upload Picks From Exports</span>
                      <InfoTip>
                        When on, the <strong>Upload</strong> button on a request card first lists posters
                        already saved to the Poster Pull Folder and the Style Folders&apos; Image Export
                        Folders, with the newest match for the request pre-selected. Turn off to open your
                        browser&apos;s file dialog right away. Needs at least one of those folders set.
                      </InfoTip>
                    </div>
                    <label className="toggle-switch">
                      <input
                        type="checkbox"
                        checked={requestExportPicker}
                        onChange={(e) => setRequestExportPicker(e.target.checked)}
                      />
                      <span className="toggle-slider" />
                    </label>
                  </div>
                  <div className="maker-setting-row">
                    <div>
                      <span className="fw-medium">Requests Upload Adds to IDarr</span>
                      <InfoTip>
                        The same switch as <strong>Image Drop also adds to IDarr</strong> on the Requests page.
                        When on, posters uploaded or dropped on a request card also go to your IDarr quick
                        add folder and IDarr runs, like dropping files on the IDarr sidebar icon. The Upload
                        button and upload step in the Photoshop and Photopea panels follow this switch too.
                      </InfoTip>
                    </div>
                    <label className="toggle-switch">
                      <input
                        type="checkbox"
                        checked={requestUpload.enabled}
                        onChange={(e) => setRequestUpload((r) => ({ ...r, enabled: e.target.checked }))}
                      />
                      <span className="toggle-slider" />
                    </label>
                  </div>
                  <div className="maker-setting-row">
                    <div>
                      <span className="fw-medium">Requests Upload Posts to Discord</span>
                      <InfoTip>
                        When on, uploads go to the request&apos;s Discord thread. Turn it off to add posters to
                        IDarr only. It can only be off while <strong>Adds to IDarr</strong> is on, so an upload
                        always does something; the choice is remembered while IDarr is off. The panels&apos;
                        Upload follows this switch too.
                      </InfoTip>
                    </div>
                    <label className="toggle-switch" title={requestUpload.enabled ? undefined : 'Turn on Adds to IDarr to post to IDarr only'}>
                      <input
                        type="checkbox"
                        checked={!requestUpload.enabled || requestUpload.idarrAction === 'discord_idarr'}
                        disabled={!requestUpload.enabled}
                        onChange={(e) => setRequestUpload((r) => ({ ...r, idarrAction: e.target.checked ? 'discord_idarr' : 'idarr' }))}
                      />
                      <span className="toggle-slider" />
                    </label>
                  </div>
                </div>
                <div>
                  <div className="maker-subhead">
                    Artwork Export Folders
                    <InfoTip>
                      Power the maker cards&apos; green gallery buttons — logo/backdrop saves and the
                      poster crop-into-square-art tool — which write files named for artwork drives
                      (<code>Title (Year) {'{ids}'} - logo.png</code> / <code>- background.jpg</code> /{' '}
                      <code>- squareart.jpg</code>). Leave a folder blank to hide its button.
                    </InfoTip>
                  </div>
                  <label className="field-label">
                    Logo Export Folder
                    <InfoTip>
                      Optional. Where the gallery&apos;s logo save button writes
                      <code> - logo.png</code> files. Set an absolute container-side path
                      (e.g. <code>/config/artwork/logos</code>). Separate from the CL2K panel logo
                      folder below, which the Photopea/Photoshop <strong>Logo</strong> button uses.
                    </InfoTip>
                    <input
                      type="text"
                      value={artworkLogoExportFolder}
                      onChange={(e) => setArtworkLogoExportFolder(e.target.value)}
                      placeholder="(blank = no save button)"
                    />
                  </label>
                  <label className="field-label">
                    Background Export Folder
                    <InfoTip>
                      Optional. Where the gallery&apos;s backdrop save button writes
                      <code> - background.jpg</code> files. Set an absolute container-side path
                      (e.g. <code>/config/artwork/backgrounds</code>).
                    </InfoTip>
                    <input
                      type="text"
                      value={backgroundExportFolder}
                      onChange={(e) => setBackgroundExportFolder(e.target.value)}
                      placeholder="(blank = no save button)"
                    />
                  </label>
                  <label className="field-label">
                    Square Art Export Folder
                    <InfoTip>
                      Optional. Where the gallery&apos;s poster crop tool writes
                      <code> - squareart.jpg</code> files. Set an absolute container-side path
                      (e.g. <code>/config/artwork/squareart</code>).
                    </InfoTip>
                    <input
                      type="text"
                      value={squareartExportFolder}
                      onChange={(e) => setSquareartExportFolder(e.target.value)}
                      placeholder="(blank = no crop button)"
                    />
                  </label>
                  <div className="maker-subhead maker-subhead--spaced">
                    PSD Poster Pulls
                    <InfoTip>
                      For pulling the raw poster art layer <strong>out of</strong> an open PSD via the
                      panels&apos; <strong>Poster</strong> button. This is NOT where finished posters
                      land — the JPG button and batch exports use the Style Folders&apos; image export
                      folders below.
                    </InfoTip>
                  </div>
                  <label className="field-label">
                    Poster Pull Folder
                    <InfoTip>
                      Optional. Where the panels&apos; <strong>Poster</strong> button saves the SELECTED
                      poster layer(s) as JPGs, named by tag —
                      <code> Title (Year) {'{ids}'}.jpg</code>, or <code>- Season N</code> /{' '}
                      <code>- Specials</code> for s1/s2/s0 layers. When blank, the panels fall back
                      to a browser download.
                    </InfoTip>
                    <input
                      type="text"
                      value={posterExportFolder}
                      onChange={(e) => setPosterExportFolder(e.target.value)}
                      placeholder="(blank = download)"
                    />
                  </label>
                </div>
              </div>

              <div className="maker-subhead maker-subhead--spaced">
                Style Folders
                <InfoTip>
                  Exports are routed by the request's poster style — a <strong>CL2K</strong> request uses
                  the CL2K settings, an <strong>MM2K</strong> request uses the MM2K settings. Plain TMDB
                  searches (no style tag) default to <strong>CL2K</strong>. Any folder left blank falls
                  back to a browser download for that style.
                </InfoTip>
              </div>
              <div className="psd-style-cols">
                {!hiddenStyles.has('CL2K') && (
                <div>
                  <div className="maker-subhead text-accent">CL2K</div>
                  <label className="field-label">
                    PSD Export Folder
                    <InfoTip>
                      Optional. When set, exported CL2K PSD files are saved to this folder instead of
                      downloading to your browser. Must be an absolute container-side path
                      (e.g. <code>/config/psd_exports</code>). Leave blank for download-only — except with
                      Open After Export enabled, where a blank path saves to <code>/config/psd_cache</code>
                      instead (Photopea and the Photoshop panel both load from and save back to that folder).
                    </InfoTip>
                    <input
                      type="text"
                      value={psdExportFolder}
                      onChange={(e) => setPsdExportFolder(e.target.value)}
                      placeholder="/config/psd_exports"
                    />
                  </label>
                  <label className="field-label">
                    Image Export Folder
                    <InfoTip>
                      Optional. Where CL2K images exported with the panel's in-box <strong>JPG</strong> button
                      land. Set an absolute container-side path (e.g. <code>/config/poster_jpgs</code>).
                      When blank, Photopea falls back to downloading images in your browser, and the
                      Photoshop panel falls back to its own local save folder (it asks once and remembers).
                      PSDs opened locally in Photoshop always use the panel's folder and ignore this
                      setting. Photopea's own
                      Export As (<code>Ctrl+Shift+Alt+S</code>) uses its native download popup, not this folder.
                    </InfoTip>
                    <input
                      type="text"
                      value={psdImageExportFolder}
                      onChange={(e) => setPsdImageExportFolder(e.target.value)}
                      placeholder="(blank = download)"
                    />
                  </label>
                  <label className="field-label">
                    PSD Template File
                    <InfoTip>
                      Override the bundled CL2K default PSD template with your own. Provide an absolute
                      container-side path to a <code>.psd</code> file (e.g. <code>/config/cl2k_template.psd</code>).
                      The poster image is injected into the <strong>POSTER</strong> group and the logo into
                      the <strong>LOGO</strong> group. Leave blank to use the built-in default template.
                    </InfoTip>
                    <input
                      type="text"
                      value={psdTemplatePath}
                      onChange={(e) => setPsdTemplatePath(e.target.value)}
                      placeholder="/config/cl2k_template.psd"
                    />
                  </label>
                  <label className="field-label">
                    Logo Export Folder
                    <InfoTip>
                      Optional. Where the panel's in-box <strong>Logo</strong> button saves the PSD's
                      <strong> LOGO</strong> group as a trimmed transparent PNG (named like the poster). Set an
                      absolute container-side path (e.g. <code>/config/logos</code>). When blank, Photopea
                      falls back to a browser download, and the Photoshop panel falls back to its own local
                      logo folder (it asks once and remembers). CL2K only — MM2K templates have no LOGO
                      group.
                    </InfoTip>
                    <input
                      type="text"
                      value={logoExportFolder}
                      onChange={(e) => setLogoExportFolder(e.target.value)}
                      placeholder="(blank = download)"
                    />
                  </label>
                </div>
                )}
                {!hiddenStyles.has('MM2K') && (
                <div>
                  <div className="maker-subhead text-success">MM2K</div>
                  <label className="field-label">
                    PSD Export Folder
                    <InfoTip>
                      Optional. When set, exported MM2K PSD files are saved to this folder instead of
                      downloading to your browser. Must be an absolute container-side path
                      (e.g. <code>/config/psd_exports_mm2k</code>). Leave blank for download-only — except with
                      Open After Export enabled, where a blank path saves to <code>/config/psd_cache</code>
                      instead (Photopea and the Photoshop panel both load from and save back to that folder).
                    </InfoTip>
                    <input
                      type="text"
                      value={psdExportFolderMm2k}
                      onChange={(e) => setPsdExportFolderMm2k(e.target.value)}
                      placeholder="/config/psd_exports_mm2k"
                    />
                  </label>
                  <label className="field-label">
                    Image Export Folder
                    <InfoTip>
                      Optional. Where MM2K images exported with the panel's in-box <strong>JPG</strong> button
                      land. Set an absolute container-side path (e.g. <code>/config/poster_jpgs_mm2k</code>).
                      When blank, Photopea falls back to downloading images in your browser, and the
                      Photoshop panel falls back to its own local save folder (it asks once and remembers).
                      PSDs opened locally in Photoshop always use the panel's folder and ignore this
                      setting. Photopea's own
                      Export As (<code>Ctrl+Shift+Alt+S</code>) uses its native download popup, not this folder.
                    </InfoTip>
                    <input
                      type="text"
                      value={psdImageExportFolderMm2k}
                      onChange={(e) => setPsdImageExportFolderMm2k(e.target.value)}
                      placeholder="(blank = download)"
                    />
                  </label>
                  <label className="field-label">
                    PSD Template File
                    <InfoTip>
                      Override the bundled MM2K default PSD template with your own. Provide an absolute
                      container-side path to a <code>.psd</code> file (e.g. <code>/config/mm2k_template.psd</code>).
                      The poster image is injected into the <strong>POSTER</strong> group (MM2K templates use
                      text titles, not a <strong>LOGO</strong> group). Leave blank to use the built-in MM2K
                      default template.
                    </InfoTip>
                    <input
                      type="text"
                      value={psdTemplatePathMm2k}
                      onChange={(e) => setPsdTemplatePathMm2k(e.target.value)}
                      placeholder="/config/mm2k_template.psd"
                    />
                  </label>
                </div>
                )}
              </div>


            </div>
          </Modal.Body>
          <Modal.Footer>
            <button className="btn-secondary" onClick={closePsdConfigModal} disabled={saving}>
              Cancel
            </button>
            <button className="btn-primary" onClick={handleSavePsdConfig} disabled={saving}>
              <Save size={16} /> {saving ? 'Saving...' : 'Save'}
            </button>
          </Modal.Footer>
        </Modal>
      )}

      {showConfigModal && (
        <Modal onClose={closeConfigModal} size="xl" closeOnOverlay={false}>
          <Modal.Header title="Monitor Configuration" />
          <Modal.Body>
            <div className="maker-grid">
              <div className="maker-card">
                <h3>General</h3>
                <p className="field-hint mb-md">
                  TMDB and TheTVDB API keys are managed in{' '}
                  <a
                    href="/settings"
                    onClick={(e) => { e.preventDefault(); localStorage.setItem('posterflow.settings.activeTab', 'basic'); navigate('/settings') }}
                  >
                    Settings → General → API Keys
                  </a>
                  . With a TheTVDB key, season numbers and premiere dates come from TheTVDB — the same source Sonarr uses — and
                  TMDB fills in show details or steps in when TheTVDB can't answer. Shows marked ended are skipped and re-checked
                  every 30 days, and a re-check looks back over the days it skipped.
                </p>
                <label className="field-label">
                  Lookahead Days
                  <input
                    type="number"
                    min={1}
                    value={Number.isFinite(modalConfig.lookahead_days) ? modalConfig.lookahead_days : ''}
                    onChange={(event) => {
                      const rawValue = event.target.value
                      if (rawValue.trim() === '') {
                        setModalConfig((previous) => ({
                          ...previous,
                          lookahead_days: Number.NaN,
                        }))
                        return
                      }

                      const nextValue = Number(rawValue)
                      setModalConfig((previous) => ({
                        ...previous,
                        lookahead_days: Number.isFinite(nextValue) && nextValue > 0 ? nextValue : previous.lookahead_days,
                      }))
                    }}
                  />
                </label>
                <label className="field-label">
                  Missing Retention Days
                  <input
                    type="number"
                    min={0}
                    value={Number.isFinite(modalConfig.missing_retention_days) ? modalConfig.missing_retention_days : ''}
                    onChange={(event) => {
                      const rawValue = event.target.value
                      if (rawValue.trim() === '') {
                        setModalConfig((previous) => ({
                          ...previous,
                          missing_retention_days: Number.NaN,
                        }))
                        return
                      }

                      const nextValue = Number(rawValue)
                      setModalConfig((previous) => ({
                        ...previous,
                        missing_retention_days: Number.isFinite(nextValue) && nextValue >= 0 ? nextValue : previous.missing_retention_days,
                      }))
                    }}
                  />
                  <small className="text-dim">Keeps missing season premieres visible from previous runs for this many days. 0 = disable carryover.</small>
                </label>
                <label className="maker-checkbox-row">
                  <input
                    type="checkbox"
                    checked={Boolean(modalConfig.enable_discovery)}
                    onChange={(event) => setModalConfig((previous) => ({ ...previous, enable_discovery: event.target.checked }))}
                  />
                  <span>
                    Enable New Releases discovery
                    <small className="text-dim block">Monitor upcoming movie and TV show releases. Adds a tab alongside monitored drives for browsing new and upcoming TMDB titles.</small>
                  </span>
                </label>
              </div>

              <div className="maker-card">
                <div className="maker-card-header-row">
                  <h3>Monitor Drives</h3>
                  <button className="btn-toolbar" type="button" onClick={addDriveSelection}>
                    <Plus size={16} /> Add Drive
                  </button>
                </div>
                <div className="maker-list">
                  {modalConfig.drive_ids.length === 0 && <p className="text-dim">No monitor drives selected.</p>}
                  {modalConfig.drive_ids.map((driveId, index) => {
                    const disabledIds = new Set(selectedDriveIdSet)
                    if (driveId > 0) {
                      disabledIds.delete(driveId)
                    }

                    return (
                      <div className="maker-list-item maker-drive-item" key={`drive-${index}`}>
                        <select
                          value={driveId > 0 ? String(driveId) : ''}
                          onChange={(event) => updateDriveSelection(index, Number(event.target.value))}
                        >
                          <option value="">Select a synced drive...</option>
                          {availableDrives.map((drive) => (
                            <option key={drive.id} value={drive.id} disabled={disabledIds.has(drive.id)}>
                              {drive.display_name || drive.name} ({drive.style_type})
                            </option>
                          ))}
                        </select>
                        <button className="btn-icon btn-icon-filled btn-icon-danger" type="button" onClick={() => removeDriveSelection(index)} title="Remove this drive">
                          <Trash2 size={16} />
                        </button>
                      </div>
                    )
                  })}
                  {availableDrives.length === 0 && (
                    <p className="text-dim">No drives available.</p>
                  )}
                </div>
              </div>

              <div className="maker-card">
                <h3>Discovery</h3>
                <label className="field-label">
                  Minimum Popularity
                  <input
                    type="number"
                    min={0}
                    step="0.1"
                    value={Number.isFinite(modalConfig.discovery_popularity) ? modalConfig.discovery_popularity : ''}
                    onChange={(event) => {
                      const rawValue = event.target.value
                      if (rawValue.trim() === '') {
                        setModalConfig((previous) => ({
                          ...previous,
                          discovery_popularity: Number.NaN,
                        }))
                        return
                      }

                      const nextValue = Number(rawValue)
                      setModalConfig((previous) => ({
                        ...previous,
                        discovery_popularity: Number.isFinite(nextValue) && nextValue >= 0 ? nextValue : previous.discovery_popularity,
                      }))
                    }}
                  />
                </label>
                <label className="field-label">
                  Minimum Vote Count
                  <input
                    type="number"
                    min={0}
                    value={Number.isFinite(modalConfig.discovery_vote_count) ? modalConfig.discovery_vote_count : ''}
                    onChange={(event) => {
                      const rawValue = event.target.value
                      if (rawValue.trim() === '') {
                        setModalConfig((previous) => ({
                          ...previous,
                          discovery_vote_count: Number.NaN,
                        }))
                        return
                      }

                      const nextValue = Number(rawValue)
                      setModalConfig((previous) => ({
                        ...previous,
                        discovery_vote_count: Number.isFinite(nextValue) && nextValue >= 0 ? nextValue : previous.discovery_vote_count,
                      }))
                    }}
                  />
                </label>
                <label className="field-label">
                  Max Results Per Language
                  <input
                    type="number"
                    min={1}
                    value={Number.isFinite(modalConfig.discovery_max_results) ? modalConfig.discovery_max_results : ''}
                    onChange={(event) => {
                      const rawValue = event.target.value
                      if (rawValue.trim() === '') {
                        setModalConfig((previous) => ({
                          ...previous,
                          discovery_max_results: Number.NaN,
                        }))
                        return
                      }

                      const nextValue = Number(rawValue)
                      setModalConfig((previous) => ({
                        ...previous,
                        discovery_max_results: Number.isFinite(nextValue) && nextValue > 0 ? nextValue : previous.discovery_max_results,
                      }))
                    }}
                  />
                </label>
                <label className="field-label">
                  <span className="maker-label-row">
                    Languages (comma-separated)
                    <button
                      type="button"
                      className="maker-help-button"
                      aria-label="Available language codes: en (English), ko (Korean), ja (Japanese), zh (Chinese), es (Spanish), fr (French), de (German), it (Italian), ru (Russian), hi (Hindi), th (Thai)"
                      title="Available: en (English), ko (Korean), ja (Japanese), zh (Chinese), es (Spanish), fr (French), de (German), it (Italian), ru (Russian), hi (Hindi), th (Thai)"
                    >
                      <CircleHelp size={14} />
                    </button>
                  </span>
                  <input
                    type="text"
                    value={modalDiscoveryLanguagesInput}
                    onChange={(event) => updateDiscoveryLanguages(event.target.value)}
                    placeholder="en, ko, ja, zh, es"
                  />
                </label>
              </div>
            </div>
          </Modal.Body>
          <Modal.Footer>
            <button className="btn-secondary" onClick={closeConfigModal} disabled={saving}>
              Cancel
            </button>
            <button className="btn-primary" onClick={handleSaveConfig} disabled={saving || loading}>
              <Save size={16} /> {saving ? 'Saving...' : 'Save Configuration'}
            </button>
          </Modal.Footer>
        </Modal>
      )}
    </div>
  )
}

export default MakerTools
