import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import type { TmdbType } from '../../utils/mediaTypes'
import { useHiddenPosterStyles } from '../../hooks/useHiddenPosterStyles'
import { RefreshCw, Globe, Loader2, Check, Info, Trash2, ChevronDown, Send, Upload, CalendarArrowDown, CalendarArrowUp, Undo2 } from 'lucide-react'
import { getCommunityListItems, getCommunityListOwners, submitCommunityRequest, type CommunityListItem, type CommunityListOwner, type SubmitRequestPayload } from '../../api/community'
import { getSettings } from '../../api/client'
import { checkTmdbPosterAvailability, posterCheckKey, type PosterAvailability } from '../../api/makerTools'
import { useDiscordAuth } from '../../hooks/useDiscordAuth'
import { useAppEvents } from '../../contexts/AppEventsContext'
import { useToast } from '../Toast'
import { derivePsdConfig, EMPTY_PSD_CONFIG, type PsdConfig } from '../maker-tools/TmdbItemCard'
import RequestItemCard, { getStyleLabel, type CardMediaType } from './RequestItemCard'
import HideFilterMenu from './HideFilterMenu'
import { anyHideFilter, isHiddenByMeta, isHiddenByStyle, loadHideFilters, needsTmdbMeta, saveHideFilters, tmdbMetaType, NO_HIDE_FILTERS, type HideFilters } from './hideFilters'
import { tmdbMetaKey, useTmdbMetaMap } from '../../hooks/useCardOverview'
import MoveToRequestModal, { type MoveToRequestValues } from './MoveToRequestModal'
import RejectReasonModal from './RejectReasonModal'
import { useIdarrQuickAdd } from './useIdarrQuickAdd'
import { notifyIdarrTargetedRun } from '../../utils/idarrTargetedRun'
import { useCommunityClaimStatus } from '../../hooks/useCommunityClaimStatus'
import Modal from '../../components/Modal'
import Toolbar from '../../components/Toolbar'

type MediaTypeFilter = 'all' | 'movie' | 'show' | 'season' | 'collection'
type SortOrder = 'newest' | 'oldest'
type StatusFilter = 'active' | 'in_progress' | 'fulfilled' | 'rejected' | 'all'

const PAGE_SIZE = 50

// Hide menu (MM2K, anime, non-English). Persisted so it sticks across navigation and
// reloads (mirrors the Requests tab); the key the old No MM2K button used is migrated.
const HIDE_FILTERS_STORAGE_KEY = 'posterflow.communityLists.hideFilters'
const LEGACY_NO_MM2K_STORAGE_KEY = 'posterflow.communityLists.noMm2k'

const MEDIA_TYPE_TABS: { key: MediaTypeFilter; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'movie', label: 'Movies' },
  { key: 'show', label: 'Shows' },
  { key: 'season', label: 'Seasons' },
  { key: 'collection', label: 'Collections' },
]

// Season badge labels for a card: a single season, or a multi-season set encoded
// in notes ("Seasons: 1, 2, 3") gets one badge per season. 0 → "Specials".
function seasonLabels(item: CommunityListItem): string[] {
  const fmt = (s: string | number) => (String(s) === '0' ? 'Specials' : `S${s}`)
  if (item.season_number != null) return [fmt(item.season_number)]
  if (item.media_type === 'season' && item.notes?.startsWith('Seasons: ')) {
    return item.notes.split('\n')[0].slice('Seasons: '.length)
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
      .map(fmt)
  }
  return []
}

// Map a list item onto a full poster-request payload. The item's identity fields
// carry over unchanged; style, notes and ping come from the Move-to-Request modal
// (season encoding "Seasons: 1,2,3" is preserved inside the modal's notes value).
function toRequestPayload(item: CommunityListItem, token: string, values: MoveToRequestValues): SubmitRequestPayload {
  return {
    tmdb_id: item.tmdb_id,
    media_type: item.media_type,
    title: item.title,
    year: item.year,
    season_number: item.season_number,
    poster_path: item.poster_path,
    imdb_id: item.imdb_id,
    tvdb_id: item.tvdb_id,
    notes: values.notes,
    style_tags: values.styleTags.length ? values.styleTags : undefined,
    ping_discord_id: values.pingDiscordId,
    // requested_by is left to the edge function (the connected user's Discord name).
    discord_token: token,
  }
}

export default function ListsView() {
  const hiddenStyles = useHiddenPosterStyles()
  const { showToast } = useToast()
  const { isConnected, isMaker, isOwner, discordUserId, token, login, updateListItem, uploadForClaim } = useDiscordAuth()
  const { getOverlap, refresh: refreshClaimStatus } = useCommunityClaimStatus()
  const { refreshCommunityRequestCount } = useAppEvents()
  const { action: uploadAction, enabled: idarrEnabled, setEnabled: setIdarrEnabled, targetOptions: idarrTargets, selectedTargetValue: idarrTarget, setSelectedTarget: setIdarrTarget } = useIdarrQuickAdd()

  const [items, setItems] = useState<CommunityListItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)        // first page (filters changed)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [mediaType, setMediaType] = useState<MediaTypeFilter>('all')
  const [ownerFilter, setOwnerFilter] = useState<string>('all')   // 'all' | a wanter's discord_id
  const [ownerLabel, setOwnerLabel] = useState('')                // remembered name of the selected wanter
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('active')
  const [claimedByMe, setClaimedByMe] = useState(false)  // maker-only: my claims + open items
  const [hideFilters, setHideFilters] = useState<HideFilters>(() => loadHideFilters(HIDE_FILTERS_STORAGE_KEY, LEGACY_NO_MM2K_STORAGE_KEY))  // hide menu; sticks across navigation
  const [sortOrder, setSortOrder] = useState<SortOrder>('newest')
  const [searchInput, setSearchInput] = useState('')   // raw input box value
  const [search, setSearch] = useState('')             // debounced value sent to the API
  const [owners, setOwners] = useState<CommunityListOwner[]>([])

  // Per-card action state: itemId → 'loading' | error string
  const [actionStates, setActionStates] = useState<Map<string, 'loading' | string>>(new Map())
  const [dragOverId, setDragOverId] = useState<string | null>(null)
  const [psdConfig, setPsdConfig] = useState<PsdConfig>(EMPTY_PSD_CONFIG)
  const [posterAvailability, setPosterAvailability] = useState<Record<string, PosterAvailability>>({})
  const [posterAvailabilityChecked, setPosterAvailabilityChecked] = useState(false)
  const [claimConflict, setClaimConflict] = useState<string | null>(null)
  const [confirmClearMine, setConfirmClearMine] = useState(false)
  const [clearingMine, setClearingMine] = useState(false)
  // Item pending "Move to Request" confirmation, and the in-flight flag.
  const [moveTarget, setMoveTarget] = useState<CommunityListItem | null>(null)
  const [moving, setMoving] = useState(false)
  // Item whose reject reason is being asked for.
  const [rejectTarget, setRejectTarget] = useState<CommunityListItem | null>(null)
  // Per-card IDarr upload-button state: itemId → 'uploading' | 'done'.
  const [uploadStates, setUploadStates] = useState<Map<string, 'uploading' | 'done'>>(new Map())
  const fileInputRef = useRef<HTMLInputElement>(null)
  const uploadTargetRef = useRef<string | null>(null)
  const fetchRef = useRef<(() => void) | null>(null)
  const checkedTmdbRef = useRef<Set<string>>(new Set())   // posterCheckKey values already looked up
  const requestSeqRef = useRef(0)

  useEffect(() => {
    getSettings().then((s) => setPsdConfig(derivePsdConfig(s))).catch(() => {})
  }, [])

  // Persist the hide menu; the old No MM2K key is cleared once migrated.
  useEffect(() => {
    saveHideFilters(HIDE_FILTERS_STORAGE_KEY, hideFilters, LEGACY_NO_MM2K_STORAGE_KEY)
  }, [hideFilters])
  // TMDB language/anime per listed title, fetched only while an anime or language filter is on.
  const metaItems = useMemo(() => items.map((i) => ({ tmdb_id: i.tmdb_id, media_type: tmdbMetaType(i.media_type) })), [items])
  const tmdbMeta = useTmdbMetaMap(metaItems, isMaker && needsTmdbMeta(hideFilters))

  // Build the query for one page at `offset` from the current filters.
  const buildParams = useCallback((offset: number): Record<string, string> => {
    const params: Record<string, string> = {
      // "Claimed" overrides the status dropdown — my in-progress claims plus
      // every open item still up for grabs (the backend drops other makers'
      // claims and pins mine on top). Same view as the Requests tab.
      status: claimedByMe ? 'active' : statusFilter,
      sort: sortOrder,
      limit: String(PAGE_SIZE),
      offset: String(offset),
    }
    if (mediaType !== 'all') params.media_type = mediaType
    // Wanter filter → items the selected person wants (backend resolves
    // added_by_discord_id via the wanters table).
    if (ownerFilter !== 'all') params.added_by_discord_id = ownerFilter
    if (claimedByMe && discordUserId) params.claimed_by_discord_id = discordUserId
    if (search) params.search = search
    return params
  }, [statusFilter, claimedByMe, discordUserId, sortOrder, mediaType, ownerFilter, search])

  // Fetch a page. offset 0 (append=false) replaces the list (filters changed);
  // offset = items.length (append=true) appends the next batch ("Load more").
  // All filtering/sorting is server-side so each batch is a correct slice.
  const fetchPage = useCallback(async (offset: number, append: boolean) => {
    // Sequence every fetch. Filter/sort/search changes (and the owner-reset
    // cascade) fire overlapping requests whose responses can resolve out of
    // order; "Load more" runs concurrently with all of them. Only the latest
    // request is allowed to touch state, so a stale response can't blank the
    // view or append items from a since-changed filter.
    const seq = ++requestSeqRef.current
    if (append) {
      setLoadingMore(true)
    } else {
      setLoading(true)
      setLoadingMore(false)  // a fresh fetch supersedes any in-flight "Load more"
    }
    setError(null)
    try {
      const data = await getCommunityListItems(buildParams(offset))
      if (seq !== requestSeqRef.current) return  // superseded — drop this response
      setTotal(data.total)
      setItems((prev) => {
        if (!append) return data.items
        const seen = new Set(prev.map((i) => i.id))
        return [...prev, ...data.items.filter((i) => !seen.has(i.id))]
      })
    } catch {
      if (seq !== requestSeqRef.current) return
      setError('Failed to load community lists. Check your network connection.')
    } finally {
      // Only the latest request owns the spinners — a superseded one must not
      // clear a flag the current request set.
      if (seq === requestSeqRef.current) {
        if (append) setLoadingMore(false)
        else setLoading(false)
      }
    }
  }, [buildParams])

  // Debounce the search box so we fetch on a pause, not every keystroke.
  useEffect(() => {
    const t = setTimeout(() => setSearch(searchInput.trim()), 300)
    return () => clearTimeout(t)
  }, [searchInput])

  // (Re)load the first page whenever a filter, sort, or search changes.
  useEffect(() => {
    fetchRef.current = () => fetchPage(0, false)
    fetchPage(0, false)
  }, [fetchPage])

  const loadMore = useCallback(() => {
    fetchPage(items.length, true)
  }, [fetchPage, items.length])

  // People who want items in the current view — populates the wanter filter.
  const fetchOwners = useCallback(async () => {
    try {
      const params: { status: string; media_type?: string } = { status: statusFilter }
      if (mediaType !== 'all') params.media_type = mediaType
      const data = await getCommunityListOwners(params)
      setOwners(data.owners)
    } catch { /* non-critical: leave the dropdown as-is */ }
  }, [statusFilter, mediaType])

  useEffect(() => { fetchOwners() }, [fetchOwners])

  // Silently re-pull the pages already loaded and swap them in atomically, so a
  // background refresh reflects others' claims/completions/adds without losing
  // scroll depth or flashing a spinner. Stable id-ordered pagination keeps the
  // pages disjoint; dedupe guards the boundaries anyway.
  const reloadInPlace = useCallback(async () => {
    const depth = Math.max(PAGE_SIZE, items.length)
    const seq = ++requestSeqRef.current
    try {
      const fresh: CommunityListItem[] = []
      let freshTotal = 0
      for (let offset = 0; offset < depth; offset += PAGE_SIZE) {
        const data = await getCommunityListItems(buildParams(offset))
        if (seq !== requestSeqRef.current) return  // superseded by a newer fetch
        freshTotal = data.total
        fresh.push(...data.items)
        if (data.items.length < PAGE_SIZE) break  // reached the end
      }
      const seen = new Set<string>()
      const merged: CommunityListItem[] = []
      for (const it of fresh) if (!seen.has(it.id)) { seen.add(it.id); merged.push(it) }
      setItems(merged)
      setTotal(freshTotal)
      setError(null)
    } catch { /* keep the current view; the manual Refresh button remains */ }
    finally {
      // If this reload superseded an in-flight page fetch, clear the spinner it set.
      if (seq === requestSeqRef.current) {
        setLoading(false)
        setLoadingMore(false)
      }
    }
  }, [items.length, buildParams])

  // Re-sync when the user returns to the tab/window. focus and visibilitychange
  // both fire on a tab return, so throttle to collapse the double-fire.
  const lastFocusSyncRef = useRef(0)
  useEffect(() => {
    const onReturn = () => {
      if (document.hidden) return
      const now = Date.now()
      if (now - lastFocusSyncRef.current < 3000) return
      lastFocusSyncRef.current = now
      void reloadInPlace()
      void fetchOwners()
      refreshClaimStatus()  // throttled internally (heavy community-wide scan)
    }
    window.addEventListener('focus', onReturn)
    document.addEventListener('visibilitychange', onReturn)
    return () => {
      window.removeEventListener('focus', onReturn)
      document.removeEventListener('visibilitychange', onReturn)
    }
  }, [reloadInPlace, fetchOwners, refreshClaimStatus])

  // Poster availability for the loaded items. Check only ids we haven't
  // checked yet and merge the result — a "Load more" appends items, so re-checking
  // the whole (growing) set each time made every Load more slower than the last and
  // could stall the backend (one scan per item). In-place card updates
  // (claim/release/upload) add no new ids, so they never trigger a re-check or
  // flash the ✓/✗ indicators.
  useEffect(() => {
    const lookups: { key: string; tmdb_id: number | null; tvdb_id: number | null; title: string; year: string; media_type: TmdbType }[] = []
    const batch = new Set<string>()
    for (const i of items) {
      const key = posterCheckKey(i)
      if (key == null || checkedTmdbRef.current.has(key) || batch.has(key)) continue
      batch.add(key)
      lookups.push({
        key,
        tmdb_id: i.tmdb_id,
        tvdb_id: i.tvdb_id,
        title: i.title,
        year: i.year ? String(i.year) : '',
        media_type: i.media_type === 'movie' ? 'movie' : i.media_type === 'collection' ? 'collection' : 'tv',
      })
    }
    if (lookups.length === 0) return
    lookups.forEach((l) => checkedTmdbRef.current.add(l.key))
    checkTmdbPosterAvailability(lookups)
      .then((availability) => {
        setPosterAvailability((prev) => ({ ...prev, ...availability }))
        setPosterAvailabilityChecked(true)
      })
      .catch(() => {
        // let these ids be retried on a later change
        lookups.forEach((l) => checkedTmdbRef.current.delete(l.key))
      })
  }, [items])

  const handleAction = useCallback(async (item: CommunityListItem, action: 'claim' | 'complete' | 'release' | 'reject' | 'unreject' | 'remove', message?: string) => {
    setActionStates((prev) => new Map(prev).set(item.id, 'loading'))
    try {
      const result = message ? await updateListItem(item.id, action, message) : await updateListItem(item.id, action)
      setActionStates((prev) => { const next = new Map(prev); next.delete(item.id); return next })
      if (action === 'claim' || action === 'release' || action === 'unreject') {
        // Keep the card, update its claim state in place. An unrejected item also loses its "Rejected by" and reason.
        setItems((prev) => prev.map((i) => i.id === item.id
          ? {
              ...i,
              status: (result.status as CommunityListItem['status']) ?? i.status,
              claimed_by: result.claimed_by ?? null,
              claimed_by_discord_id: result.claimed_by_discord_id ?? null,
              ...(action === 'unreject' ? { fulfilled_by: null, fulfilled_at: null, reject_reason: null } : {}),
            }
          : i))
      } else if (action === 'remove') {
        // Detach this user — the poster stays if others still want it, so re-read.
        fetchRef.current?.()
      } else {
        // complete / reject — terminal; drop the card.
        setItems((prev) => prev.filter((i) => i.id !== item.id))
        setTotal((t) => Math.max(0, t - 1))
      }
      void refreshCommunityRequestCount()
    } catch (err) {
      const msg = err instanceof Error ? err.message : `${action} failed`
      if (action === 'claim') {
        setActionStates((prev) => { const next = new Map(prev); next.delete(item.id); return next })
        showToast(msg, 'error')
        setClaimConflict(msg)
        fetchRef.current?.()
      } else {
        setActionStates((prev) => new Map(prev).set(item.id, msg))
      }
    }
  }, [updateListItem, showToast, refreshCommunityRequestCount])

  // Move a list item to a full community request: post it via the real request
  // route, then remove it from the list. The cross-sync (direction A) may have
  // already removed the publisher's copy server-side, so tolerate "already gone".
  const handleMoveToRequest = useCallback(async (values: MoveToRequestValues) => {
    if (!moveTarget) return
    if (!token) { login(); return }
    const item = moveTarget
    setMoving(true)
    const drop = () => {
      setItems((prev) => prev.filter((i) => i.id !== item.id))
      setTotal((t) => Math.max(0, t - 1))
      setMoveTarget(null)
      void refreshCommunityRequestCount()
    }
    try {
      const result = await submitCommunityRequest(toRequestPayload(item, token, values))
      try { await updateListItem(item.id, 'remove') } catch { /* may already be removed by cross-sync */ }
      drop()
      showToast(
        result.status === 'already_requested'
          ? 'Already requested — removed from your list'
          : 'Moved to Community Requests',
        result.status === 'already_requested' ? 'info' : 'success',
      )
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      // A 409 means a request for this item already exists — the goal is already
      // met, so still drop the now-redundant list item to complete the move.
      if (status === 409) {
        try { await updateListItem(item.id, 'remove') } catch { /* */ }
        drop()
        showToast(detail ?? 'Already requested — removed from your list', 'info')
      } else {
        showToast(detail ?? 'Failed to move to a request', 'error')
      }
    } finally {
      setMoving(false)
    }
  }, [moveTarget, token, login, updateListItem, showToast, refreshCommunityRequestCount])

  // Upload posters for a list item through Posterflow's server: the same action as a request's
  // Upload and the editor panels' Upload. A list item has no Discord thread, so it goes to IDarr.
  // False means nothing reached IDarr (no poster drive configured, or the add failed).
  const addToIdarr = useCallback(async (itemId: string, files: File[]): Promise<boolean> => {
    try {
      const result = await uploadForClaim('list-items', itemId, files, { action: uploadAction, drive: idarrTarget || null })
      if (result.idarr_job) void notifyIdarrTargetedRun(result.idarr_job.id, result.idarr_job.sync_after, result.idarr_job.index)
      if (result.warnings.length) showToast(result.warnings.join('. '), 'error')
      return result.idarr > 0
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'IDarr add failed. Check the IDarr drive.', 'error')
      return false
    }
  }, [uploadForClaim, uploadAction, idarrTarget, showToast])

  const handleDrop = useCallback((e: React.DragEvent, itemId: string) => {
    e.preventDefault()
    setDragOverId(null)
    const files = Array.from(e.dataTransfer.files)
    if (!files.length) return
    if (idarrEnabled) void addToIdarr(itemId, files)
  }, [idarrEnabled, addToIdarr])

  // Click-to-upload equivalent of the IDarr drop: open a file picker and push the
  // chosen poster(s) to the maker's IDarr pipeline (same path as a drag-drop).
  const doIdarrUploadForItem = useCallback(async (itemId: string, files: File[]) => {
    setUploadStates((prev) => new Map(prev).set(itemId, 'uploading'))
    const added = await addToIdarr(itemId, files)
    setUploadStates((prev) => {
      const next = new Map(prev)
      if (added) next.set(itemId, 'done')
      else next.delete(itemId)
      return next
    })
    if (!added) return
    setTimeout(() => setUploadStates((prev) => {
      const next = new Map(prev)
      next.delete(itemId)
      return next
    }), 3000)
  }, [addToIdarr])

  const handleUploadClick = useCallback((itemId: string) => {
    uploadTargetRef.current = itemId
    fileInputRef.current?.click()
  }, [])

  const handleFileChange = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? [])
    const itemId = uploadTargetRef.current
    e.target.value = ''
    if (files.length && itemId) void doIdarrUploadForItem(itemId, files)
  }, [doIdarrUploadForItem])

  // Bulk: remove every item the connected user published.
  const handleClearMine = useCallback(async () => {
    setClearingMine(true)
    try {
      const result = await updateListItem(null, 'remove_mine')
      const n = typeof result.removed === 'number' ? result.removed : 0
      setConfirmClearMine(false)
      showToast(`Removed ${n} item${n !== 1 ? 's' : ''} from your list`, 'success')
      // Reload from the first page (the user's items may have spanned pages).
      void fetchPage(0, false)
      void fetchOwners()
      void refreshCommunityRequestCount()
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Failed to clear your items', 'error')
    } finally {
      setClearingMine(false)
    }
  }, [updateListItem, showToast, fetchPage, fetchOwners, refreshCommunityRequestCount])

  // Clear the search box and reset every filter to its default, so a user can
  // recover from a zero-result view without leaving and re-entering the page.
  const resetFilters = useCallback(() => {
    setSearchInput('')
    setSearch('')
    setMediaType('all')
    setOwnerFilter('all')
    setOwnerLabel('')
    setStatusFilter('active')
    setClaimedByMe(false)
    setHideFilters(NO_HIDE_FILTERS)
  }, [])

  // A search or any non-default filter "narrows" the view. While narrowed we keep
  // the search/header mounted even at zero results, so the search box can't vanish
  // mid-search and the input keeps focus (no flashing on result changes).
  const isFiltered = search !== '' || mediaType !== 'all' || ownerFilter !== 'all' || statusFilter !== 'active' || claimedByMe || anyHideFilter(hideFilters)

  // Hide menu (MM2K, anime, non-English) plus the app-wide hidden styles, on the loaded page.
  const hide = isMaker ? hideFilters : NO_HIDE_FILTERS
  const visibleItems = (anyHideFilter(hide) || hiddenStyles.size > 0)
    ? items.filter((i) => {
        if (isHiddenByStyle(getStyleLabel(i.style_tag ? [i.style_tag] : null), hide, hiddenStyles)) return false
        const metaType = tmdbMetaType(i.media_type)
        const meta = metaType && i.tmdb_id ? tmdbMeta.get(tmdbMetaKey(i.tmdb_id, metaType)) : undefined
        return !isHiddenByMeta(hide, meta)
      })
    : items

  return (
  <>
      <Toolbar title="Lists" description="Items community members want posters for, newest first. Filter by type, status and who wants them. Makers can keep their claims on top and hide styles they do not make.">
        <button className="btn-toolbar" onClick={() => { void fetchPage(0, false); void fetchOwners() }} disabled={loading}>
          <RefreshCw size={14} className={loading ? 'spinning' : ''} />
          Refresh
        </button>
        {isConnected && discordUserId && (
          <button
            className="btn-toolbar btn-danger"
            onClick={() => setConfirmClearMine(true)}
            disabled={clearingMine}
            title="Stop wanting every item you've added"
          >
            {clearingMine ? <Loader2 size={14} className="spinning" /> : <Trash2 size={14} />}
            Remove My Items
          </button>
        )}
      
      </Toolbar>
      <div className="community-filter-row">
      <div className="community-type-tabs pf-subtabs">
        {MEDIA_TYPE_TABS.map((tab) => (
          <button
            key={tab.key}
            className={mediaType === tab.key ? 'active' : ''}
            onClick={() => setMediaType(tab.key)}
          >
            {tab.label}
          </button>
        ))}
      </div>
      <div className="community-filters">
        <div className="community-filter-group">
          <label>Status</label>
          <select className="community-status-select" value={statusFilter} disabled={claimedByMe} onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}>
            <option value="active">Active</option>
            <option value="in_progress">In Progress</option>
            <option value="fulfilled">Fulfilled</option>
            {isMaker && <option value="rejected">Rejected</option>}
            <option value="all">All</option>
          </select>
        </div>
        <div className="community-filter-group">
          <label>Wanted by</label>
          <select
            value={ownerFilter}
            onChange={(e) => {
              const id = e.target.value
              setOwnerFilter(id)
              setOwnerLabel(id === 'all' ? '' : (owners.find((o) => o.id === id)?.name ?? ownerLabel))
            }}
          >
            <option value="all">Everyone</option>
            {/* Keep the selected wanter listed even when the current media-type/
                status view has none of their items, so switching tabs never
                silently drops the filter back to Everyone. */}
            {ownerFilter !== 'all' && !owners.some((o) => o.id === ownerFilter) && (
              <option value={ownerFilter}>{ownerLabel || ownerFilter}</option>
            )}
            {owners.map((o) => (
              <option key={o.id} value={o.id}>{o.name} ({o.count})</option>
            ))}
          </select>
        </div>
        <button
          className="pf-subtab community-sort-btn"
          onClick={() => setSortOrder((o) => (o === 'newest' ? 'oldest' : 'newest'))}
          title={sortOrder === 'newest' ? 'Newest first — click to show oldest first' : 'Oldest first — click to show newest first'}
          aria-label={sortOrder === 'newest' ? 'Sorted newest first' : 'Sorted oldest first'}
        >
          {sortOrder === 'newest' ? <CalendarArrowDown size={16} /> : <CalendarArrowUp size={16} />}
        </button>
        {isMaker && (
          <button
            className={`pf-subtab community-claimed-btn${claimedByMe ? ' active' : ''}`}
            onClick={() => setClaimedByMe((v) => !v)}
            title="Show your claims first, then the open items still up for grabs (hides other makers' claims)"
          >
            Claimed
          </button>
        )}
        {isMaker && (
          <HideFilterMenu
            value={hideFilters}
            onChange={setHideFilters}
            omit={hiddenStyles.has('MM2K') ? ['mm2k'] : []}
          />
        )}
      </div>
    
      </div>

      {error && <div className="community-error">{error}</div>}

      {loading && items.length === 0 && !isFiltered ? (
        <div className="community-loading">
          <RefreshCw size={20} className="spinning" />
          <span>Loading lists…</span>
        </div>
      ) : items.length === 0 && !isFiltered ? (
        <div className="community-empty">
          <Globe size={48} />
          <p>No list items found</p>
          <p className="community-empty-sub">
            Publish items from the <strong>Unmatched Assets</strong> tab or the <strong>Drive Priority</strong> style list in Asset Manager.
          </p>
        </div>
      ) : (
        <div className="community-list">
          <div className="community-list-header">
            <div className="community-list-search">
              <input
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Search title or user…"
                aria-label="Search community list by item title or user"
              />
              {searchInput && (
                <button type="button" className="community-list-search-clear" onClick={() => setSearchInput('')} aria-label="Clear search">×</button>
              )}
            </div>
            <p className="community-count">
              {items.length < total
                ? `Showing ${items.length} of ${total} items`
                : `${total} item${total !== 1 ? 's' : ''}`}
            </p>
            <div className="community-list-header-controls">
            {isMaker && isConnected && (
              <label className="maker-idarr-toggle-label">
                <span>Image Drop also adds to IDarr</span>
                <span className="maker-idarr-toggle-info-wrap">
                  <span className="maker-idarr-info-icon"><Info size={12} /></span>
                  <span className="maker-idarr-tooltip">
                    When enabled, any image you drop on a list card is sent to your IDarr quick add folder and processed — identical to dragging files onto the IDarr sidebar icon.
                  </span>
                </span>
                <span className="toggle-switch">
                  <input type="checkbox" checked={idarrEnabled} onChange={(e) => setIdarrEnabled(e.target.checked)} />
                  <span className="toggle-slider" />
                </span>
              </label>
            )}
            {isMaker && isConnected && idarrEnabled && idarrTargets.length > 1 && (
              <label className="maker-idarr-target-picker">
                <span>IDarr drive</span>
                <select value={idarrTarget} onChange={(e) => setIdarrTarget(e.target.value)}>
                  {idarrTargets.map((t) => (
                    <option key={t.index} value={t.value}>{t.label}</option>
                  ))}
                </select>
              </label>
            )}
            </div>
          </div>

          <input
            ref={fileInputRef}
            type="file"
            accept="image/*"
            multiple
            hidden
            onChange={handleFileChange}
          />

          {loading && items.length === 0 && (
            <div className="community-loading">
              <RefreshCw size={20} className="spinning" />
              <span>Loading lists…</span>
            </div>
          )}
          {!loading && visibleItems.length === 0 && (
            <div className="community-empty">
              <Globe size={48} />
              <p>No items match your search or filters</p>
              <button type="button" className="btn-toolbar btn-toolbar-link" onClick={resetFilters}>
                <RefreshCw size={14} />
                Reset filters
              </button>
            </div>
          )}

          {visibleItems.map((item) => {
            // No tmdb_id is fine — the card still offers a blank/existing PSD export.
            const showMakerTools = isMaker && isConnected
            const as_ = actionStates.get(item.id)
            const actionLoading = as_ === 'loading'
            const uploadState = uploadStates.get(item.id)
            const actionError = typeof as_ === 'string' && as_ !== 'loading' ? as_ : null
            const canComplete = item.claimed_by_discord_id === discordUserId || isOwner
            const wanters = item.poster_list_wanters ?? []
            const iWant = isConnected && discordUserId != null && wanters.some((w) => w.discord_id === discordUserId)
            // I can drop my own want; the server (guild) owner can force-remove the poster.
            const canRemove = iWant || (isConnected && isOwner)
            // Passive overlap: this item also has an open formal request. Reminds
            // makers that completing it won't auto-close the request (they should).
            const alsoRequested = getOverlap(item).requested
            // A wanter (or owner) can escalate an unclaimed poster to a formal request.
            const canMove = canRemove && item.status === 'open'

            const infoLines = (
       <>
                {wanters.length > 0 && (
                  <div className="request-maker-info request-maker-requested">
                    📋 Wanted by <strong>{wanters.map((w) => w.name || w.discord_id).join(', ')}</strong>
                  </div>
                )}
                {item.available_in_drive && (
                  <div className="request-maker-info list-available-info">
                    ✅ A copy is in a drive — run your workflow to pull it
                  </div>
                )}
                {item.status === 'in_progress' && item.claimed_by && (
                  <div className="request-maker-info request-maker-claimed">
                    🎨 Claimed by <strong>{item.claimed_by}</strong>
                  </div>
                )}
                {item.status === 'fulfilled' && item.fulfilled_by && (
                  <div className="request-maker-info request-maker-fulfilled">
                    ✅ Completed by <strong>{item.fulfilled_by}</strong>
                  </div>
                )}
                {item.status === 'rejected' && (item.fulfilled_by || item.reject_reason) && (
                  <div className="request-maker-info">
                    ❌ Rejected{item.fulfilled_by ? <> by <strong>{item.fulfilled_by}</strong></> : null}{item.reject_reason ? `: ${item.reject_reason}` : ''}
                  </div>
                )}
                {item.status === 'rejected' && wanters.length === 0 && (
                  <div className="request-maker-info request-maker-requested">
                    No one wants this item any more, so it cannot be unrejected.
                  </div>
                )}
              </>
            )

            const actions = (
       <>
                {isMaker && idarrEnabled && (
                  <button
                    type="button"
                    className={`request-upload-btn${uploadState === 'done' ? ' upload-done' : ''}`}
                    data-tooltip="Upload poster(s) to IDarr"
                    disabled={uploadState === 'uploading'}
                    onClick={() => handleUploadClick(item.id)}
                  >
                    {uploadState === 'uploading' ? <Loader2 size={11} className="spinning" /> :
                     uploadState === 'done' ? <Check size={11} /> :
                     <Upload size={11} />}
                    <span>{uploadState === 'uploading' ? 'Uploading…' : uploadState === 'done' ? 'Added!' : 'Upload'}</span>
                  </button>
                )}
                {canMove && (
                  <button
                    type="button"
                    className="request-action-btn action-request"
                    data-tooltip="Move this item to a Community Request (removes it from the list)"
                    onClick={() => setMoveTarget(item)}
                  >
                    <Send size={11} />
                    <span>Request</span>
                  </button>
                )}
                {isMaker && (item.status === 'open' || item.status === 'in_progress') && (
                  <div className="request-status-actions">
                    {item.status === 'open' && (
                      <button
                        type="button"
                        className="request-action-btn action-claim"
                        disabled={actionLoading}
                        data-tooltip="Claim this item"
                        onClick={() => handleAction(item, 'claim')}
                      >
                        {actionLoading ? <Loader2 size={11} className="spinning" /> : null}
                        <span>Claim</span>
                      </button>
                    )}
                    {item.status === 'in_progress' && canComplete && (
           <>
                        <button
                          type="button"
                          className="request-action-btn action-complete"
                          disabled={actionLoading}
                          data-tooltip="Mark as complete (removes it from the list)"
                          onClick={() => handleAction(item, 'complete')}
                        >
                          {actionLoading ? <Loader2 size={11} className="spinning" /> : <Check size={11} />}
                          <span>Complete</span>
                        </button>
                        <button
                          type="button"
                          className="request-action-btn"
                          disabled={actionLoading}
                          data-tooltip="Release this item back to the list"
                          onClick={() => handleAction(item, 'release')}
                        >
                          <span>Release</span>
                        </button>
                      </>
                    )}
                    <button
                      type="button"
                      className="request-action-btn action-reject"
                      disabled={actionLoading}
                      data-tooltip="Reject this item"
                      onClick={() => setRejectTarget(item)}
                    >
                      <span>Reject</span>
                    </button>
                  </div>
                )}
                {/* An item nobody wants any more cannot go back on the list. */}
                {isMaker && item.status === 'rejected' && wanters.length > 0 && (
                  <div className="request-status-actions">
                    <button
                      type="button"
                      className="request-action-btn"
                      disabled={actionLoading}
                      data-tooltip="Undo the rejection. The item goes back on the list."
                      onClick={() => handleAction(item, 'unreject')}
                    >
                      {actionLoading ? <Loader2 size={11} className="spinning" /> : <Undo2 size={11} />}
                      <span>Unreject</span>
                    </button>
                  </div>
                )}
                {canRemove && (
                  <div className="request-status-actions">
                    <button
                      type="button"
                      className="request-action-btn action-reject"
                      disabled={actionLoading}
                      data-tooltip={iWant ? 'Stop wanting this (removes it for you)' : 'Remove this poster (server owner)'}
                      onClick={() => handleAction(item, 'remove')}
                    >
                      <span>Remove</span>
                    </button>
                  </div>
                )}
                {actionError && (
                  <span className="request-action-error" data-tooltip={actionError}>{actionError}</span>
                )}
              </>
            )

            return (
              <RequestItemCard
                key={item.id}
                id={item.id}
                posterPath={item.poster_path}
                title={item.title}
                year={item.year}
                seasonLabels={seasonLabels(item)}
                mediaType={item.media_type as CardMediaType}
                styleLabel={getStyleLabel(item.style_tag ? [item.style_tag] : null)}
                status={item.status}
                accent={item.available_in_drive ? 'available' : null}
                titleExtras={<>
                  {item.available_in_drive && <span className="list-available-badge" title="A copy is already in a drive — run your workflow to pull it">✓ In drives</span>}
                  {alsoRequested && <span className="request-overlap-chip" title="This item also has an open poster request">📨 also requested</span>}
                </>}
                notes={item.notes}
                createdAt={item.created_at}
                imdbId={item.imdb_id}
                tvdbId={item.tvdb_id}
                tmdbId={item.tmdb_id}
                infoLines={infoLines}
                actions={actions}
                isMaker={isMaker}
                showMakerTools={showMakerTools}
                psdConfig={psdConfig}
                posterAvailability={posterAvailability[posterCheckKey(item) ?? '']}
                posterAvailabilityChecked={posterAvailabilityChecked}
                dragOver={dragOverId === item.id}
                onDragEnter={() => setDragOverId(item.id)}
                onDragLeave={() => setDragOverId(null)}
                onDrop={(e) => handleDrop(e, item.id)}
              />
            )
          })}

          {items.length < total && (
            <div className="community-load-more">
              <button className="btn-toolbar" onClick={loadMore} disabled={loadingMore}>
                {loadingMore ? <Loader2 size={14} className="spinning" /> : <ChevronDown size={14} />}
                Load more ({items.length} of {total})
              </button>
            </div>
          )}
        </div>
      )}

      {claimConflict && (
        <Modal onClose={() => setClaimConflict(null)} size="sm">
          <Modal.Header title="Already claimed" />
          <Modal.Body>
            <p className="m-0">{claimConflict}</p>
            <p className="text-dim mt-md">The list has been refreshed to show its current status.</p>
          </Modal.Body>
          <Modal.Footer>
            <button className="btn-primary" onClick={() => setClaimConflict(null)}>Got it</button>
          </Modal.Footer>
        </Modal>
      )}

      {confirmClearMine && (
        <Modal onClose={() => setConfirmClearMine(false)} size="sm" busy={clearingMine}>
          <Modal.Header title="Remove all your items?" />
          <Modal.Body>
            <p className="m-0">
              This permanently removes every item you published to the community list. Claimed items are removed too. This can't be undone.
            </p>
          </Modal.Body>
          <Modal.Footer>
            <button className="btn-secondary" onClick={() => setConfirmClearMine(false)} disabled={clearingMine}>Cancel</button>
            <button className="btn-danger" onClick={handleClearMine} disabled={clearingMine}>
              {clearingMine ? <Loader2 size={13} className="spinning" /> : <Trash2 size={13} />}
              {' '}Remove My Items
            </button>
          </Modal.Footer>
        </Modal>
      )}

      {rejectTarget && (
        <RejectReasonModal
          title={rejectTarget.year ? `${rejectTarget.title} (${rejectTarget.year})` : rejectTarget.title}
          what="item"
          onCancel={() => setRejectTarget(null)}
          onConfirm={(reason) => { setRejectTarget(null); void handleAction(rejectTarget, 'reject', reason) }}
        />
      )}

      {moveTarget && (
        <MoveToRequestModal
          item={moveTarget}
          submitting={moving}
          onCancel={() => setMoveTarget(null)}
          onConfirm={handleMoveToRequest}
        />
      )}
    </>
  )
}
