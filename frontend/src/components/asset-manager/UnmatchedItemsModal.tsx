import type { MediaGroup, TitleType } from '../../utils/mediaTypes'
import { useState, useCallback } from 'react'
import { AlertCircle, CheckCircle, Copy, Check, ExternalLink, EyeOff, FileQuestion, Loader2, ListPlus, ListChecks, Search, Star, X } from 'lucide-react'
import { type UnmatchedAttention,
  type UnmatchedStats, type TmdbCandidate, type UnmatchedIgnoreItem, addUnmatchedIgnoreItem, searchUnmatchedTmdb, tmdbCandidateLink, type ListItemInput } from '../../api/client'
import { isTmdbKeyMissingError, tmdbSearchFailure } from '../../api/assetManager'
import { mediaTypeToTmdbFilter } from '../../api/makerTools'
import { tpdbSearchUrl } from '../../utils/searchLinks'
import { useToast } from '../Toast'
import { publishToCommunityLists } from './publishToCommunityLists'
import { useDiscordAuth } from '../../hooks/useDiscordAuth'
import { useCommunityClaimStatus } from '../../hooks/useCommunityClaimStatus'
import CommunityStatusBadge from './CommunityStatusBadge'
import ArrMissingBadge from './ArrMissingBadge'
import CommunityRequestModal from './CommunityRequestModal'
import CreateListModal, { type SelectableListItem } from './CreateListModal'
import MatchReportModal, { type MatchReportItem } from './MatchReportModal'
import PublishStyleToggle from './PublishStyleToggle'
import { usePersistedPosterStyle } from '../community/posterStyles'
import SortControls from './SortControls'
import { type ItemType, sortItems, useSortPrefs } from './itemSort'
import { matchedByIdTooltip } from '../../utils/mediaServer'
import { formatDate } from '../../utils/datetime'
import Modal from '../../components/Modal'
import TmdbSearchFailure from './TmdbSearchFailure'
import { ID_FIELDS } from '../../utils/idProviders'

// How many of a show's missing episodes a row spells out before it counts the rest.
const MISSING_EPISODES_SHOWN = 24

export type UnmatchedModalType = MediaGroup | 'seasons' | 'episodes' | 'all' | null

type TmdbSearchType = TitleType

interface NormalizedItem {
  title: string
  year: number | null
  origIdx: number
  type: ItemType
  seasonCount: number
  missingSeasonsNumbers?: number[]
  // Episode cards: the episodes of the show with no card file ('S01E01').
  missingEpisodes?: string[]
  // Series rows listed for a missing MAIN poster (vs missing seasons).
  missingMain?: boolean
  tmdbType?: TmdbSearchType
  category?: string
  // Authoritative refs carried from Plex/*arr (when available)
  tmdb_id?: number | null
  tvdb_id?: number | null
  imdb_id?: string | null
  poster_url?: string | null
  thumb_url?: string | null
  available?: boolean | null
  source?: string | null
  added?: string | null
  releaseDate?: string | null
  // Set when a placed folder exists but detection can't use it; the folder name needs fixing.
  attention?: UnmatchedAttention | null
}

type UnmatchedItemsModalProps = {
  modalType: UnmatchedModalType
  unmatchedStats: UnmatchedStats | null
  modalDisplayLimit: number
  tmdbApiKeyConfigured: boolean
  onClose: () => void
  // Hide the community publishing surface (per-item Request + Add-to-List / Create-List
  // footer). Community requests/lists are poster-only for now, so artwork hides them.
  hideCommunity?: boolean
  // Asset type being listed ('Posters', 'Logos', ...), used in the modal heading.
  typeNoun?: string
  // Artwork type of this view (null for posters) — scopes the per-item match report.
  artworkType?: 'logo' | 'background' | 'squareart' | null
  // Called after an item is added to the ignore list so the parent can refresh stats.
  onIgnored?: () => void
}

function getTmdbSearchType(modalType: UnmatchedModalType): TmdbSearchType {
  if (modalType === 'movies') return 'movie'
  if (modalType === 'collections') return 'collection'
  return 'show'
}

// TMDB rows link to TMDB; TVDB fallback rows (show not on TMDB) link to TheTVDB.
function getTmdbLink(candidate: TmdbCandidate): string {
  return tmdbCandidateLink(candidate).url
}

// hasSeasons mirrors UnmatchedTab's heading logic — "Main" only distinguishes anything
// when season posters exist, and artwork has no season dimension.
function getModalTitle(modalType: UnmatchedModalType, typeNoun: string, hasSeasons: boolean): string {
  if (modalType === 'movies') return `Movies Missing ${typeNoun}`
  if (modalType === 'shows') return `Series Missing ${hasSeasons ? 'Main ' : ''}${typeNoun}`
  if (modalType === 'seasons') return `Series Missing Season ${typeNoun}`
  if (modalType === 'episodes') return 'Shows Missing Episode Cards'
  if (modalType === 'collections') return `Collections Missing ${typeNoun}`
  if (modalType === 'all') return `All Missing ${typeNoun}`
  return ''
}

// Authoritative refs (IDs + poster + dates) carried from Plex/*arr, normalized to null.
function srcRefs(item: { tmdb_id?: number | null; tvdb_id?: number | null; imdb_id?: string | null; poster_url?: string | null; thumb_url?: string | null; available?: boolean | null; source?: string | null; added?: string | null; release_date?: string | null; attention?: UnmatchedAttention | null }) {
  return {
    attention: item.attention ?? null,
    tmdb_id: item.tmdb_id ?? null,
    tvdb_id: item.tvdb_id ?? null,
    imdb_id: item.imdb_id ?? null,
    poster_url: item.poster_url ?? null,
    thumb_url: item.thumb_url ?? null,
    available: item.available ?? null,
    source: item.source ?? null,
    added: item.added ?? null,
    releaseDate: item.release_date ?? null,
  }
}

function buildAllItems(modalType: UnmatchedModalType, unmatchedStats: UnmatchedStats): NormalizedItem[] {
  if (modalType === 'movies') {
    return (unmatchedStats.unmatched.movies ?? []).map((item, i) => ({
      title: item.title,
      year: item.year ?? null,
      origIdx: i,
      type: 'movie',
      seasonCount: 0,
      ...srcRefs(item),
    }))
  }
  if (modalType === 'shows') {
    return (unmatchedStats.unmatched.shows ?? [])
      .filter((s) => s.missing_main_poster)
      .map((item, i) => ({ title: item.title, year: item.year ?? null, origIdx: i, type: 'show', seasonCount: 0, missingMain: true, ...srcRefs(item) }))
  }
  if (modalType === 'seasons') {
    return (unmatchedStats.unmatched.shows ?? [])
      .filter((s) => s.missing_seasons.length > 0)
      .map((item, i) => ({
        title: item.title,
        year: item.year ?? null,
        origIdx: i,
        type: 'show',
        seasonCount: item.missing_seasons.length,
        missingSeasonsNumbers: item.missing_seasons,
        ...srcRefs(item),
      }))
  }
  if (modalType === 'episodes') {
    return (unmatchedStats.unmatched.shows ?? [])
      .filter((s) => (s.missing_episodes?.length ?? 0) > 0)
      .map((item, i) => ({ title: item.title, year: item.year ?? null, origIdx: i, type: 'show', seasonCount: 0, missingEpisodes: item.missing_episodes, ...srcRefs(item) }))
  }
  if (modalType === 'collections') {
    return (unmatchedStats.unmatched.collections ?? []).map((item, i) => ({
      title: item.title,
      year: item.year ?? null,
      origIdx: i,
      type: 'collection',
      seasonCount: 0,
      ...srcRefs(item),
    }))
  }
  if (modalType === 'all') {
    const result: NormalizedItem[] = []
    ;(unmatchedStats.unmatched.movies ?? []).forEach((item, i) => {
      result.push({ title: item.title, year: item.year ?? null, origIdx: i, type: 'movie', seasonCount: 0, tmdbType: 'movie', category: 'Movie', ...srcRefs(item) })
    })
    ;(unmatchedStats.unmatched.shows ?? [])
      .filter((s) => s.missing_main_poster)
      .forEach((item, i) => {
        result.push({ title: item.title, year: item.year ?? null, origIdx: i, type: 'show', seasonCount: 0, missingMain: true, tmdbType: 'show', category: 'Series', ...srcRefs(item) })
      })
    ;(unmatchedStats.unmatched.shows ?? [])
      .filter((s) => s.missing_seasons.length > 0)
      .forEach((item, i) => {
        result.push({
          title: item.title,
          year: item.year ?? null,
          origIdx: i,
          type: 'show',
          seasonCount: item.missing_seasons.length,
          missingSeasonsNumbers: item.missing_seasons,
          tmdbType: 'show',
          category: 'Season',
          ...srcRefs(item),
        })
      })
    ;(unmatchedStats.unmatched.shows ?? [])
      .filter((s) => (s.missing_episodes?.length ?? 0) > 0)
      .forEach((item, i) => {
        result.push({ title: item.title, year: item.year ?? null, origIdx: i, type: 'show', seasonCount: 0, missingEpisodes: item.missing_episodes, tmdbType: 'show', category: 'Series', ...srcRefs(item) })
      })
    ;(unmatchedStats.unmatched.collections ?? []).forEach((item, i) => {
      result.push({ title: item.title, year: item.year ?? null, origIdx: i, type: 'collection', seasonCount: 0, tmdbType: 'collection', category: 'Collection', ...srcRefs(item) })
    })
    return result
  }
  return []
}

// Map an unmatched row to a community list item, carrying the authoritative
// Plex/*arr refs (IDs + poster) when present so the card matches exactly.
// Season rows use the same encoding as the Poster Style modal — media_type
// 'season' + raw "Seasons: 1, 2, 3" notes — so ListsView renders per-season
// badges identically regardless of where the item was published.
function toListInput(item: NormalizedItem): ListItemInput {
  const cleanTitle = item.year ? item.title.replace(/\s*\(\d{4}\)\s*$/, '').trim() : item.title
  const seasons = [...(item.missingSeasonsNumbers ?? [])].sort((a, b) => a - b)
  const isSeasonItem = seasons.length > 0
  return {
    media_type: isSeasonItem ? 'season' : item.type,
    title: cleanTitle,
    year: item.year,
    season_number: null,
    tmdb_id: item.tmdb_id ?? null,
    tvdb_id: item.tvdb_id ?? null,
    imdb_id: item.imdb_id ?? null,
    poster_path: item.poster_url ?? null,
    notes: isSeasonItem ? `Seasons: ${seasons.join(', ')}` : null,
    source: 'unmatched',
  }
}

// Map an unmatched row to the match-report request (backend media_type buckets).
function toReportItem(item: NormalizedItem, artworkType: 'logo' | 'background' | 'squareart' | null): MatchReportItem {
  return {
    media_type: item.type === 'show' ? 'shows' : item.type === 'collection' ? 'collections' : 'movies',
    title: item.year ? item.title.replace(/\s*\(\d{4}\)\s*$/, '').trim() : item.title,
    year: item.year,
    tmdb_id: item.tmdb_id ?? null,
    tvdb_id: item.tvdb_id ?? null,
    imdb_id: item.imdb_id ?? null,
    missing_seasons: item.missingSeasonsNumbers ?? [],
    missing_main: item.missingMain ?? false,
    artwork_type: artworkType,
  }
}

// Map an unmatched row to an ignore-list entry (ids preferred, title+year fallback).
function toIgnoreInput(item: NormalizedItem): UnmatchedIgnoreItem {
  return {
    media_type: item.type,
    title: item.year ? item.title.replace(/\s*\(\d{4}\)\s*$/, '').trim() : item.title,
    year: item.year,
    tmdb_id: item.tmdb_id ?? null,
    tvdb_id: item.tvdb_id ?? null,
    imdb_id: item.imdb_id ?? null,
  }
}

// Mirrors the backend matcher: any external id shared by both sides decides;
// title+year only when no id is comparable.
function ignoreMatches(entry: UnmatchedIgnoreItem, item: NormalizedItem): boolean {
  if (entry.media_type !== item.type) return false
  let idsCompared = false
  for (const key of ID_FIELDS) {
    const entryId = entry[key]
    const itemId = item[key]
    if (entryId && itemId) {
      idsCompared = true
      if (String(entryId) === String(itemId)) return true
    }
  }
  if (idsCompared) return false
  const norm = (t: string) => t.replace(/\s*\(\d{4}\)\s*$/, '').trim().toLowerCase()
  if (norm(entry.title) !== norm(item.title)) return false
  return !entry.year || !item.year || entry.year === item.year
}

function UnmatchedItemsModal({
  modalType,
  unmatchedStats,
  modalDisplayLimit,
  tmdbApiKeyConfigured,
  onClose,
  hideCommunity = false,
  typeNoun = 'Posters',
  artworkType = null,
  onIgnored,
}: UnmatchedItemsModalProps) {
  const statsHaveSeasons = Boolean(unmatchedStats?.summary?.seasons && unmatchedStats.summary.seasons.total > 0)
  const modalTitle = getModalTitle(modalType, typeNoun, statsHaveSeasons)
  const { showToast } = useToast()
  const { isConnected, token, login } = useDiscordAuth()
  const { getStatus: getClaimStatus } = useCommunityClaimStatus()
  const [publishing, setPublishing] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [prefs, setPrefs] = useSortPrefs('unmatchedSort')
  const [candidatesMap, setCandidatesMap] = useState<Record<string, TmdbCandidate[]>>({})
  const [loadingKeys, setLoadingKeys] = useState<Set<string>>(new Set())
  const [expandedKey, setExpandedKey] = useState<string | null>(null)
  const [copiedLink, setCopiedLink] = useState<string | null>(null)
  const [copiedTitle, setCopiedTitle] = useState<string | null>(null)
  const [noKeyItems, setNoKeyItems] = useState<Set<string>>(new Set())
  // Why each row's last search failed, by row
  const [failedItems, setFailedItems] = useState<Record<string, string>>({})
  const [previewUrl, setPreviewUrl] = useState<string | null>(null)
  const [requestItem, setRequestItem] = useState<NormalizedItem | null>(null)
  const [reportItem, setReportItem] = useState<NormalizedItem | null>(null)
  const [createListOpen, setCreateListOpen] = useState(false)
  // Items ignored during this modal session — hidden immediately; the parent's
  // stats refresh (onIgnored) removes them from the source data for good.
  const [locallyIgnored, setLocallyIgnored] = useState<UnmatchedIgnoreItem[]>([])
  const [ignoringKeys, setIgnoringKeys] = useState<Set<string>>(new Set())
  // Required CL2K/MM2K style stamped on published items; shared by both publish
  // paths (the footer's "Add All" and the Create List picker) and remembered in
  // localStorage so the choice sticks across modal opens and reloads.
  const [publishStyle, setPublishStyle] = usePersistedPosterStyle()

  const itemKey = useCallback((item: NormalizedItem) => `${item.category ?? ''}::${item.origIdx}::${item.title}`, [])

  const handleIgnore = useCallback(async (item: NormalizedItem) => {
    const key = itemKey(item)
    if (ignoringKeys.has(key)) return
    setIgnoringKeys((prev) => new Set(prev).add(key))
    const entry = toIgnoreInput(item)
    try {
      await addUnmatchedIgnoreItem(entry)
      setLocallyIgnored((prev) => [...prev, entry])
      showToast(`"${entry.title}" added to the ignore list`)
      onIgnored?.()
    } catch {
      showToast('Failed to add item to ignore list', 'error')
    } finally {
      setIgnoringKeys((prev) => { const next = new Set(prev); next.delete(key); return next })
    }
  }, [ignoringKeys, itemKey, onIgnored, showToast])

  const handleTmdbSearch = useCallback(
    async (item: NormalizedItem, again = false) => {
      const key = itemKey(item)
      if (loadingKeys.has(key)) return

      // Toggle off if already expanded with results
      if (expandedKey === key && !again) {
        setExpandedKey(null)
        return
      }

      setExpandedKey(key)

      // Warn if no API key configured
      if (!tmdbApiKeyConfigured) {
        setNoKeyItems((prev) => new Set(prev).add(key))
        return
      }

      // Clear any prior no-key warning or failure for this item
      setNoKeyItems((prev) => { const next = new Set(prev); next.delete(key); return next })
      setFailedItems((prev) => { const next = { ...prev }; delete next[key]; return next })

      // Use cache if available
      if (candidatesMap[key] !== undefined) return

      setLoadingKeys((prev) => new Set(prev).add(key))
      try {
        const result = await searchUnmatchedTmdb({
          title: item.year
            ? item.title.replace(/\s*\(\d{4}\)\s*$/, '').trim()
            : item.title,
          year: item.year,
          type: item.tmdbType ?? getTmdbSearchType(modalType),
          tmdb_id: item.tmdb_id,
          tvdb_id: item.tvdb_id,
          imdb_id: item.imdb_id,
          tvdb_fallback: true,
        })
        setCandidatesMap((prev) => ({ ...prev, [key]: result.candidates }))
      } catch (err) {
        if (isTmdbKeyMissingError(err)) setNoKeyItems((prev) => new Set(prev).add(key))
        else setFailedItems((prev) => ({ ...prev, [key]: tmdbSearchFailure(err) }))
      } finally {
        setLoadingKeys((prev) => {
          const next = new Set(prev)
          next.delete(key)
          return next
        })
      }
    },
    [modalType, candidatesMap, expandedKey, loadingKeys, itemKey, tmdbApiKeyConfigured],
  )

  const handleCopyLink = useCallback(async (link: string) => {
    try {
      await navigator.clipboard.writeText(link)
      setCopiedLink(link)
      setTimeout(() => setCopiedLink(null), 2000)
      showToast('Link copied')
    } catch {
      try {
        const el = document.createElement('textarea')
        el.value = link
        el.style.position = 'fixed'
        el.style.left = '-9999px'
        el.style.top = '-9999px'
        document.body.appendChild(el)
        el.focus()
        el.select()
        ;(document as unknown as { execCommand(cmd: string): boolean }).execCommand('copy')
        document.body.removeChild(el)
        setCopiedLink(link)
        setTimeout(() => setCopiedLink(null), 2000)
        showToast('Link copied')
      } catch (fallbackError) {
        console.error('Failed to copy link:', fallbackError)
        showToast('Failed to copy link', 'error')
      }
    }
  }, [showToast])

  const handleCopyTitle = useCallback(async (candidate: TmdbCandidate, key: string) => {
    const text = candidate.year ? `${candidate.title} (${candidate.year})` : candidate.title
    try {
      await navigator.clipboard.writeText(text)
      setCopiedTitle(key)
      setTimeout(() => setCopiedTitle(null), 2000)
      showToast('Title copied')
    } catch {
      try {
        const el = document.createElement('textarea')
        el.value = text
        el.style.position = 'fixed'
        el.style.left = '-9999px'
        el.style.top = '-9999px'
        document.body.appendChild(el)
        el.focus()
        el.select()
        ;(document as unknown as { execCommand(cmd: string): boolean }).execCommand('copy')
        document.body.removeChild(el)
        setCopiedTitle(key)
        setTimeout(() => setCopiedTitle(null), 2000)
        showToast('Title copied')
      } catch (fallbackError) {
        console.error('Failed to copy title:', fallbackError)
        showToast('Failed to copy title', 'error')
      }
    }
  }, [showToast])

  if (!modalType || !unmatchedStats?.unmatched) return null

  const allItems = buildAllItems(modalType, unmatchedStats)
    .filter((item) => !locallyIgnored.some((entry) => ignoreMatches(entry, item)))

  if (allItems.length === 0) {
    return (
      <Modal onClose={onClose}>
        <Modal.Header title={modalTitle} />
        <Modal.Body>
          <div className="success-modal-body">
            <CheckCircle className="success-icon" size={64} />
            <p className="success-message">All assets matched!</p>
          </div>
        </Modal.Body>
        <Modal.Footer>
          <button className="btn-secondary" onClick={onClose}>Close</button>
        </Modal.Footer>
      </Modal>
    )
  }

  // The All view mixes types, so it gets the group pills; single-type views just sort.
  const showGroup = modalType === 'all'
  const hasSeasons = allItems.some((item) => item.seasonCount > 0)

  const lowerQuery = searchQuery.trim().toLowerCase()
  const searchedItems = lowerQuery
    ? allItems.filter((item) => item.title.toLowerCase().includes(lowerQuery))
    : allItems
  const groupFilteredItems = showGroup && prefs.group !== 'all'
    ? searchedItems.filter((item) => item.type === prefs.group)
    : searchedItems
  const sortedItems = sortItems(groupFilteredItems, prefs)

  // Stamp the required style on the items and publish them to the community Lists tab.
  const publishWithStyle = async (inputs: ListItemInput[], onDone?: () => void) => {
    if (!isConnected || !token) { login(); return }
    if (!publishStyle || !inputs.length) return
    const styled = inputs.map((i) => ({ ...i, style_tag: publishStyle }))
    setPublishing(true)
    try {
      await publishToCommunityLists(styled, token, showToast)
      onDone?.()
    } finally {
      setPublishing(false)
    }
  }

  // Publish the current (filtered) list to the community Lists tab for makers to work from.
  const handleAddToLists = () => publishWithStyle(sortedItems.map(toListInput))

  // Create List: rows for the picker (all items of this view), and a publish
  // handler that turns the chosen keys back into list inputs.
  const selectableItems: SelectableListItem[] = allItems.map((item) => ({
    key: itemKey(item),
    title: item.year ? item.title.replace(/\s*\(\d{4}\)\s*$/, '').trim() : item.title,
    year: item.year,
    badgeType: item.category
      ? (item.category.toLowerCase() as TitleType | 'season')
      : item.seasonCount > 0 ? 'season'
      : item.type === 'show' ? 'show'
      : item.type === 'collection' ? 'collection'
      : 'movie',
    // Display-only fallback: media-server thumb proxy when no TMDB poster (arr-less)
    posterUrl: item.poster_url ?? item.thumb_url,
    claimStatus: getClaimStatus({ tmdb_id: item.tmdb_id, tvdb_id: item.tvdb_id, media_type: item.type, title: item.title, year: item.year }),
    available: item.available,
    source: item.source,
  }))

  const handleCreateListAdd = (keys: string[]) => {
    const set = new Set(keys)
    const inputs = allItems.filter((i) => set.has(itemKey(i))).map(toListInput)
    // The picker's Add button is gated on the required style; publish and close on success.
    void publishWithStyle(inputs, () => setCreateListOpen(false))
  }

  // Only cap the rendered count when not searching (search results show in full).
  const displayItems = lowerQuery ? sortedItems : sortedItems.slice(0, modalDisplayLimit)
  const hasMore = !lowerQuery && sortedItems.length > modalDisplayLimit

  const renderRow = (item: NormalizedItem) => {
    const key = itemKey(item)
    const isExpanded = expandedKey === key
    const isLoading = loadingKeys.has(key)
    const candidates = candidatesMap[key]
    const isNoKey = noKeyItems.has(key)
    const failure = failedItems[key]
    const cleanedTitle = item.year
      ? item.title.replace(/\s*\(\d{4}\)\s*$/, '').trim()
      : item.title
    // Surface the active sort's date so a date-sorted list is readable at a glance.
    const sortDate = prefs.field === 'added' ? item.added : prefs.field === 'released' ? item.releaseDate : null

    return (
      <div key={key} className={`unmatched-item-with-tmdb${isExpanded ? ' expanded' : ''}`}>
        <div className="unmatched-item">
          <div className="unmatched-item-top">
          <div className="unmatched-item-meta">
            <span className="item-title">{cleanedTitle}</span>
            {item.year && <span className="item-year">({item.year})</span>}
            {sortDate && (
              <span className="item-year item-sort-date" title={prefs.field === 'added' ? 'Date added' : 'Release date'}>
                · {formatDate(sortDate)}
              </span>
            )}
            {item.category && (
              <span className={`unmatched-cat-badge unmatched-cat-badge--${item.category.toLowerCase()}`}>
                {item.category}
              </span>
            )}
            <CommunityStatusBadge status={getClaimStatus({ tmdb_id: item.tmdb_id, tvdb_id: item.tvdb_id, media_type: item.type, title: item.title, year: item.year })} />
            <ArrMissingBadge available={item.available} source={item.source} />
            {item.attention && (
              <span className="unmatched-cat-badge unmatched-cat-badge--attention" title={item.attention.message}>
                Needs attention
              </span>
            )}
          </div>
          <div className="unmatched-item-actions">
          <button
            className={`btn-secondary btn-sm tmdb-search-btn${isExpanded ? ' active' : ''}`}
            onClick={() => handleTmdbSearch(item)}
            title="Search TMDB for this item"
          >
            {isLoading ? <Loader2 size={13} className="spinning" /> : <Search size={13} />}
            <span>TMDB</span>
          </button>
          <button
            type="button"
            className="btn-secondary btn-sm maker-nav-btn"
            title="Search in Maker Tools (opens in a new tab)"
            onClick={() => {
              const query = item.year ? `${cleanedTitle} ${item.year}` : cleanedTitle
              const filter = mediaTypeToTmdbFilter(item.type)
              const params = new URLSearchParams({ tmdbSearch: query })
              if (filter) params.set('type', filter)
              if (item.tmdb_id) params.set('tmdbId', String(item.tmdb_id))
              if (item.tvdb_id) params.set('tvdbId', String(item.tvdb_id))
              if (item.imdb_id) params.set('imdbId', item.imdb_id)
              window.open(`/maker-tools?${params.toString()}`, '_blank', 'noopener,noreferrer')
            }}
          >
            <Search size={13} />
            <span>Maker</span>
          </button>
          <a
            href={tpdbSearchUrl(cleanedTitle, item.type)}
            target="_blank"
            rel="noopener noreferrer"
            className="btn-secondary btn-sm maker-nav-btn"
            title="Search ThePosterDB (opens in a new tab)"
          >
            <ExternalLink size={13} />
            <span>TPDB</span>
          </a>
          {!hideCommunity && (
            <button
              type="button"
              className="community-request-btn"
              title="Request this poster from the community"
              onClick={() => setRequestItem(item)}
            >
              <Star size={13} />
              <span>Request</span>
            </button>
          )}
          <button
            type="button"
            className="match-report-btn"
            title={'Why isn\'t this matching?\nGathers info from your library, drives, and TMDB/TVDB into a shareable report.'}
            onClick={() => setReportItem(item)}
          >
            <FileQuestion size={13} />
          </button>
          <button
            type="button"
            className="ignore-item-btn"
            title={'Ignore this item — it won\'t show as unmatched again.\nManage the ignore list in Detection Settings.'}
            onClick={() => handleIgnore(item)}
            disabled={ignoringKeys.has(key)}
          >
            {ignoringKeys.has(key) ? <Loader2 size={13} className="spinning" /> : <EyeOff size={13} />}
          </button>
          </div>
          </div>
          {item.missingSeasonsNumbers && item.missingSeasonsNumbers.length > 0 && (
            <div className="unmatched-seasons-row">
              {item.missingSeasonsNumbers.map((s) => (
                <span key={s} className="unmatched-cat-badge unmatched-cat-badge--season">
                  {s === 0 ? 'Specials' : `S${s}`}
                </span>
              ))}
            </div>
          )}
          {item.missingEpisodes && item.missingEpisodes.length > 0 && (
            <div className="unmatched-seasons-row">
              {item.missingEpisodes.slice(0, MISSING_EPISODES_SHOWN).map((episode) => (
                <span key={episode} className="unmatched-cat-badge unmatched-cat-badge--season">{episode}</span>
              ))}
              {item.missingEpisodes.length > MISSING_EPISODES_SHOWN && (
                <span className="unmatched-cat-badge unmatched-cat-badge--season">+{item.missingEpisodes.length - MISSING_EPISODES_SHOWN} more</span>
              )}
            </div>
          )}
        </div>

        {isExpanded && (
          <div className="tmdb-candidates-panel">
            {isNoKey ? (
              <div className="tmdb-candidates-warning">
                <AlertCircle size={14} />
                <span>No TMDB API key configured. Add it in <strong>Settings → General → API Keys</strong>.</span>
              </div>
            ) : isLoading ? (
              <div className="tmdb-candidates-loading">
                <Loader2 size={16} className="spinning" />
                <span>Searching TMDB…</span>
              </div>
            ) : failure ? (
              <TmdbSearchFailure reason={failure} onRetry={() => handleTmdbSearch(item, true)} />
            ) : !candidates || candidates.length === 0 ? (
              <div className="tmdb-candidates-empty">No TMDB results found</div>

            ) : (
              candidates.map((candidate, cidx) => {
                const link = getTmdbLink(candidate)
                const isCopied = copiedLink === link
                const isTitleCopied = copiedTitle === link
                const previewSrc = candidate.poster_url
                  ? candidate.poster_url.replace('/w185/', '/w342/')
                  : null
                return (
                  <div key={cidx} className={`tmdb-candidate-item${candidate.auto_matched ? ' tmdb-candidate-item--matched' : ''}`}>
                    {previewSrc ? (
                      <button
                        className="tmdb-candidate-poster-btn"
                        onClick={() => setPreviewUrl(previewSrc)}
                        title="Click to preview poster"
                      >
                        <img
                          src={candidate.poster_url!}
                          alt=""
                          className="tmdb-candidate-poster"
                          loading="lazy"
                        />
                      </button>
                    ) : (
                      <div className="tmdb-candidate-poster tmdb-candidate-poster--empty" />
                    )}
                    <div className="tmdb-candidate-info">
                      <div className="tmdb-candidate-title-row">
                        <span className="candidate-title">{candidate.title}</span>
                        {candidate.year && <span className="candidate-year">({candidate.year})</span>}
                        <span className={`tmdb-type-badge tmdb-type-badge--${candidate.media_type}`}>
                          {candidate.media_type}
                        </span>
                        {candidate.auto_matched && (
                          <span className="tmdb-matched-badge" title={matchedByIdTooltip(item.source)}>
                            <Check size={11} /> Matched
                          </span>
                        )}
                      </div>
                      <div className="tmdb-candidate-link-row">
                        <span className="tmdb-link-text">{link}</span>
                        <a
                          href={link}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="tmdb-icon-btn"
                          title={`Open in ${tmdbCandidateLink(candidate).label}`}
                        >
                          <ExternalLink size={13} />
                          <span>Open</span>
                        </a>
                        <button
                          type="button"
                          className={`tmdb-copy-btn${isCopied ? ' copied' : ''}`}
                          onClick={() => handleCopyLink(link)}
                          title={isCopied ? 'Copied!' : 'Copy link'}
                        >
                          {isCopied ? <Check size={13} /> : <Copy size={13} />}
                          <span>{isCopied ? 'Copied' : 'Copy'}</span>
                        </button>
                        <button
                          type="button"
                          className={`tmdb-copy-btn${isTitleCopied ? ' copied' : ''}`}
                          onClick={() => handleCopyTitle(candidate, link)}
                          title={isTitleCopied ? 'Copied!' : 'Copy title & year'}
                        >
                          {isTitleCopied ? <Check size={13} /> : <Copy size={13} />}
                          <span>{isTitleCopied ? 'Copied' : 'Title'}</span>
                        </button>

                      </div>
                    </div>
                  </div>
                )
              })
            )}
          </div>
        )}
      </div>
    )
  }

  return (
  <>
    <Modal onClose={onClose} size="lg" className="list-items-modal">
      <Modal.Header title={modalTitle} />
      <Modal.Body>
        {/* Search bar */}
        <div className="unmatched-search-bar">
          <Search size={15} className="search-bar-icon" />
          <input
            type="text"
            className="unmatched-search-input"
            placeholder={`Search ${allItems.length} items…`}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          {searchQuery && (
            <button className="btn-icon btn-icon-sm search-clear-btn" onClick={() => setSearchQuery('')} title="Clear search">
              <X size={14} />
            </button>
          )}
        </div>

        <SortControls prefs={prefs} onChange={setPrefs} showGroup={showGroup} showSeasons={hasSeasons} showDates />

        <div className="unmatched-list">
          <p className="list-count">
            {sortedItems.length !== allItems.length
              ? `${sortedItems.length} of ${allItems.length} items`
              : `${allItems.length} items`}
          </p>

          {hasMore && (
            <p className="performance-warning">
              ⚠️ Showing first {modalDisplayLimit} of {sortedItems.length} items. Use search to find specific items.
            </p>
          )}

          {displayItems.map(renderRow)}
        </div>
      </Modal.Body>
      <Modal.Footer>
        {isConnected && !hideCommunity && (
          <PublishStyleToggle value={publishStyle} onChange={setPublishStyle} disabled={publishing} />
        )}
        <div className="modal-footer-actions">
          <button className="btn-secondary" onClick={onClose}>Close</button>
          {!hideCommunity && (
      <>
              <button
                className="btn-secondary"
                onClick={handleAddToLists}
                disabled={publishing || sortedItems.length === 0 || (isConnected && !publishStyle)}
                title={
                  !isConnected ? 'Connect Discord to publish to Community Lists'
                  : !publishStyle ? 'Pick a poster style (CL2K or MM2K) first'
                  : 'Publish these items to the Community Lists tab for makers'
                }
              >
                {publishing ? <Loader2 size={16} className="spinning" /> : <ListPlus size={16} />}
                Add All to List
              </button>
              <button
                className="btn-secondary"
                onClick={() => { if (!isConnected || !token) { login(); return } setCreateListOpen(true) }}
                disabled={publishing || allItems.length === 0}
                title={isConnected ? 'Choose specific items to publish to Community Lists' : 'Connect Discord to publish to Community Lists'}
              >
                <ListChecks size={16} />
                Create List
              </button>
            </>
          )}
        </div>
      </Modal.Footer>
    </Modal>

    {previewUrl && (
      <div className="modal-overlay tmdb-poster-preview-overlay" onClick={() => setPreviewUrl(null)}>
        <div className="tmdb-poster-preview-modal">
          <img
            src={previewUrl ?? undefined}
            alt="Poster preview"
            className="tmdb-poster-preview-image"
          />
        </div>
      </div>
    )}

    {reportItem && (
      <MatchReportModal item={toReportItem(reportItem, artworkType)} onClose={() => setReportItem(null)} />
    )}

    {requestItem && (
      <CommunityRequestModal
        title={requestItem.title}
        year={requestItem.year}
        tmdbType={requestItem.tmdbType ?? getTmdbSearchType(modalType)}
        seasonNumbers={requestItem.missingSeasonsNumbers}
        tmdbApiKeyConfigured={tmdbApiKeyConfigured}
        onClose={() => setRequestItem(null)}
        tmdbId={requestItem.tmdb_id}
        tvdbId={requestItem.tvdb_id}
        imdbId={requestItem.imdb_id}
      />
    )}

    {createListOpen && (
      <CreateListModal
        items={selectableItems}
        submitting={publishing}
        onAdd={handleCreateListAdd}
        onClose={() => setCreateListOpen(false)}
        styleControl={<PublishStyleToggle value={publishStyle} onChange={setPublishStyle} disabled={publishing} />}
        canAdd={!!publishStyle}
      />
    )}
    </>
  )
}

export default UnmatchedItemsModal
