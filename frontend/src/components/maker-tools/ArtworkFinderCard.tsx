import { useCallback, useState, type ReactNode } from 'react'
import { Check, ChevronDown, ChevronUp, Clapperboard as MovieIcon, Copy, Crop as CropIcon, Download, FolderOpen, Globe, Image as ImageIcon, Plus, Sparkles, Tv, Type as TypeIcon, Wand2 } from 'lucide-react'
import {
  addArtwork,
  cropArtworkSquare,
  getApiErrorMessage,
  getArtworkCandidates,
  getGracenoteImageProxyUrl,
  getTmdbImageProxyUrl,
  getTvdbImageProxyUrl,
  getFanartImageProxyUrl,
  fanartPreviewUrl,
  getAppleImageProxyUrl,
  applePreviewUrl,
  type ArtworkCandidate,
  type ArtworkCandidatesResponse,
  type ArtworkListType,
  type ArtworkSubtype,
  type ImageSource,
  type TmdbSearchResult,
} from '../../api/client'
import { downloadFile } from '../../api/http'
import { useToast } from '../Toast'
import SquareCropModal from './SquareCropModal'
import LocalArtworkPickerModal from './LocalArtworkPickerModal'
import TextLogoModal from './TextLogoModal'
import EpisodeCardsSection from './EpisodeCardsSection'
import { TMDB_IMAGE_LANGUAGES } from './TmdbItemCard'
import { useEnabledImageSources } from '../../hooks/useImageSources'
import ServiceLinks from './ServiceLinks'
import ReminderToggle from './ReminderToggle'
import IdarrDropZone from './IdarrDropZone'
import { useIdarrDrop } from '../../hooks/useIdarrDrop'
import { useCardOverview } from '../../hooks/useCardOverview'
import { useAppleTvStorefront } from '../../hooks/useAppleTvStorefront'
import tmdbIcon from '../../assets/service-icons/tmdb.png'
import tvdbIcon from '../../assets/service-icons/tvdb.png'
import fanartIcon from '../../assets/service-icons/fanart.png'
import appleTvIcon from '../../assets/service-icons/appletv.png'
import Modal from '../../components/Modal'

type Props = {
  item: TmdbSearchResult
  /** Index into the full IDarr sync_targets list of the chosen artwork scope, or null if none. */
  syncTargetIndex: number | null
  scopeLabel: string | null
  /** Artwork types this item is missing (unmatched view) — shown as badges in the card header. */
  missing?: ArtworkSubtype[]
  /** Extra content for the card's info column (under the overview) — the unmatched view slots
   *  its resolve-on-TMDB flow here for id-less collections. */
  infoExtra?: ReactNode
}

const MISSING_LABEL: Record<ArtworkSubtype, string> = {
  logo: 'Logo',
  background: 'Backdrop',
  squareart: 'Square Art',
}

const SOURCE_LABEL: Record<ImageSource, string> = { tmdb: 'TMDB', tvdb: 'TheTVDB', fanart: 'fanart.tv', apple: 'Apple TV' }

const SECTIONS: { key: ArtworkListType; label: string }[] = [
  { key: 'logo', label: 'Logos' },
  { key: 'poster', label: 'Posters' },
  { key: 'background', label: 'Backgrounds' },
  { key: 'squareart', label: 'Square Art' },
]

function candidateKey(key: ArtworkListType, c: ArtworkCandidate): string {
  return `${key}:${c.source}:${c.ref}`
}

function candidatesForKey(data: ArtworkCandidatesResponse, key: ArtworkListType): ArtworkCandidate[] {
  return key === 'logo' ? data.logos
    : key === 'poster' ? data.posters
      : key === 'background' ? data.backgrounds
        : data.squareart
}

function previewUrl(key: ArtworkListType, c: ArtworkCandidate): string {
  if (c.source === 'gracenote') return getGracenoteImageProxyUrl(c.ref)
  if (c.source === 'tvdb') return c.ref   // already an absolute artwork URL
  if (c.source === 'fanart') return fanartPreviewUrl(c.ref)
  if (c.source === 'apple') return applePreviewUrl(c.ref)
  const size = key === 'background' ? 'w780' : 'w300'
  return `https://image.tmdb.org/t/p/${size}${c.ref}`
}


// Full-resolution URL for the lightbox preview.
function fullUrl(c: ArtworkCandidate): string {
  if (c.source === 'gracenote') return getGracenoteImageProxyUrl(c.ref)
  if (c.source === 'tvdb' || c.source === 'fanart' || c.source === 'apple') return c.ref
  return `https://image.tmdb.org/t/p/original${c.ref}`
}

// Same-origin URL for downloading (a proper filename / no CORS), matching the TMDB search page.
function downloadUrl(c: ArtworkCandidate): string {
  if (c.source === 'gracenote') return getGracenoteImageProxyUrl(c.ref)
  if (c.source === 'tvdb') return getTvdbImageProxyUrl(c.ref)
  if (c.source === 'fanart') return getFanartImageProxyUrl(c.ref)
  if (c.source === 'apple') return getAppleImageProxyUrl(c.ref)
  return getTmdbImageProxyUrl(c.ref)
}

const TILE_BOX: Partial<Record<ArtworkListType, number>> = { poster: 2 / 3, background: 16 / 9 }
function offBox(key: ArtworkListType, c: ArtworkCandidate): boolean {
  const box = TILE_BOX[key]
  return !!box && !!c.width && !!c.height && Math.abs(c.width / c.height - box) / box > 0.15
}

// Apple TV art keeps Apple's own shapes; only the ones a drive role expects may be added (backgrounds
// 16:9, square art square). Crop → Square is always fine since the result is square.
function shapeFitsRole(key: ArtworkListType, c: ArtworkCandidate): boolean {
  if (c.source !== 'apple' || !c.width || !c.height) return true
  if (key === 'background') return Math.abs(c.width / c.height - 16 / 9) < 0.01
  if (key === 'squareart') return c.width === c.height
  return true
}

type ArtworkPreview = { src: string; download: string; filename: string; isLogo: boolean; white: boolean; dims: string }

export default function ArtworkFinderCard({ item, syncTargetIndex, scopeLabel, missing, infoExtra }: Props) {
  const dropTarget = useIdarrDrop({ syncTargetIndex })
  const { showToast } = useToast()
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [pendingSource, setPendingSource] = useState<ImageSource | null>(null)   // the tab being fetched
  const [error, setError] = useState<string | null>(null)
  // Candidates are cached per source: TMDB (+ Plex square art) loads with the card, TheTVDB and
  // fanart.tv only once their tab is clicked.
  const sources = useEnabledImageSources()
  const { overview } = useCardOverview(item)
  const appleTv = useAppleTvStorefront(item)
  // TVDB-only items (no TMDB id) open straight on the TVDB tab — TMDB has nothing for them.
  const [source, setSource] = useState<ImageSource>((item.tmdb_id ?? 0) > 0 ? 'tmdb' : (item.tvdb_id ?? 0) > 0 ? 'tvdb' : 'apple')
  const [language, setLanguage] = useState('en+textless')   // TMDB image language preference
  const [dataBySource, setDataBySource] = useState<Partial<Record<ImageSource, ArtworkCandidatesResponse>>>({})
  const data = dataBySource[source] ?? null
  const [makeWhite, setMakeWhite] = useState<Record<string, boolean>>({})   // logo ref -> recolor on save
  const [adding, setAdding] = useState<Record<string, boolean>>({})
  const [added, setAdded] = useState<Record<string, string>>({})            // candidate key -> written filename
  const [preview, setPreview] = useState<ArtworkPreview | null>(null)       // click-to-enlarge lightbox
  const [overwriteConfirm, setOverwriteConfirm] = useState<{ subtype: ArtworkSubtype; candidate: ArtworkCandidate; filename: string } | null>(null)
  const [cropTarget, setCropTarget] = useState<ArtworkCandidate | null>(null)   // image open in the crop modal
  const [cropping, setCropping] = useState(false)
  const [cropOverwrite, setCropOverwrite] = useState<{ candidate: ArtworkCandidate; crop: { x: number; y: number; size: number } } | null>(null)
  const [showLocalPicker, setShowLocalPicker] = useState(false)   // pick artwork from a server folder
  const [showTextLogo, setShowTextLogo] = useState(false)         // render a styled text logo

  // Mirrors the maker card: a chip per source whether or not the item carries that id.
  const idChips = [
    { label: 'TMDB', display: item.tmdb_id ? `#${item.tmdb_id}` : null, copy: String(item.tmdb_id ?? '') },
    { label: 'IMDB', display: item.imdb_id || null, copy: item.imdb_id ?? '' },
    { label: 'TVDB', display: item.tvdb_id ? `#${item.tvdb_id}` : null, copy: String(item.tvdb_id ?? '') },
  ]

  const downloadImage = useCallback(async (url: string, filename: string) => {
    try {
      await downloadFile(url, { name: filename })
    } catch {
      showToast('Failed to download image', 'error')
    }
  }, [showToast])

  const openPreview = useCallback((key: ArtworkListType, c: ArtworkCandidate, white: boolean) => {
    setPreview({
      src: fullUrl(c),
      download: downloadUrl(c),
      filename: c.ref.split('/').filter(Boolean).pop() || `${key}.${key === 'logo' ? 'png' : 'jpg'}`,
      isLogo: key === 'logo',
      white,
      dims: c.width && c.height ? `${c.width}×${c.height}` : '',
    })
  }, [])

  const load = useCallback(async (which: ImageSource, lang = language): Promise<boolean> => {
    setLoading(true)
    setPendingSource(which)
    setError(null)
    try {
      const result = await getArtworkCandidates(item, undefined, undefined, which, lang)
      setDataBySource((prev) => ({ ...prev, [which]: result }))
      return true
    } catch (e) {
      setError(getApiErrorMessage(e, 'Failed to load artwork'))
      return false
    } finally {
      setLoading(false)
      setPendingSource(null)
    }
  }, [item, language])

  const toggle = useCallback(async () => {
    if (open) {
      setOpen(false)
      return
    }
    if (loading) return
    // Load before opening, so the panel appears with its listing in one go instead of as an
    // empty shell that pushes the cards below down and then grows.
    if (!data && !(await load(source))) return
    setOpen(true)
  }, [open, data, loading, load, source])

  // The listing in view stays put until the new source has loaded, then swaps in — no collapse to
  // a loading line and back, so the cards below don't jump.
  const handleSourceChange = useCallback(async (next: ImageSource) => {
    if (next === source) return
    if (!dataBySource[next] && !(await load(next))) return
    setSource(next)
    setError(null)
  }, [source, dataBySource, load])

  const handleLanguageChange = useCallback(async (next: string) => {
    if (next === language) return
    setLanguage(next)
    setError(null)
    // Every cached listing is language-scoped. With the panel open, the listing in view stays
    // put until its refetch lands; the other sources reload the next time their tab is clicked.
    if (!open) {
      setDataBySource({})
      return
    }
    if (!(await load(source, next))) return
    setDataBySource((prev) => ({ [source]: prev[source] }))
  }, [language, open, source, load])

  const noScope = syncTargetIndex == null
  // Online browsing needs a TMDB id, a TVDB id with TheTVDB or fanart.tv configured, or Apple TV
  // switched on (it searches by title). Custom collections have no Apple TV entity — their card
  // offers only the local-folder picker.
  const canBrowse = (item.tmdb_id ?? 0) > 0 || ((item.tvdb_id ?? 0) > 0 && (sources.tvdb || sources.fanart))
    || (sources.apple && item.media_type !== 'collection')

  const handleAdd = useCallback(async (subtype: ArtworkSubtype, c: ArtworkCandidate, confirmOverwrite = false) => {
    if (noScope) {
      showToast('Pick an artwork scope first', 'error')
      return
    }
    const key = candidateKey(subtype, c)
    setAdding((a) => ({ ...a, [key]: true }))
    try {
      const res = await addArtwork({
        sync_target_index: syncTargetIndex,
        tmdb_id: item.tmdb_id,
        media_type: item.media_type,
        title: item.title,
        year: item.year || undefined,   // '' would fail the API's int parse
        tvdb_id: item.tvdb_id,
        imdb_id: item.imdb_id,
        subtype,
        source: c.source,
        ref: c.ref,
        make_white: subtype === 'logo' ? !!makeWhite[c.ref] : false,
        confirm_overwrite: confirmOverwrite,
      })
      if (res.status === 'exists') {
        // A file with this name already exists — ask before overwriting.
        setOverwriteConfirm({ subtype, candidate: c, filename: res.written })
        return
      }
      setAdded((a) => ({ ...a, [key]: res.written }))
      showToast(`Added ${res.written}`, 'success')
    } catch (e) {
      showToast(getApiErrorMessage(e, 'Add failed'), 'error')
    } finally {
      setAdding((a) => ({ ...a, [key]: false }))
    }
  }, [noScope, syncTargetIndex, item, makeWhite, showToast])

  const autoPickWhite = useCallback(() => {
    const logos = data?.logos ?? []
    const white = logos.find((c) => c.is_white) ?? [...logos].sort(
      (a, b) => (a.off_white_pct ?? 999) - (b.off_white_pct ?? 999),
    )[0]
    if (!white) {
      showToast('No white logo found', 'error')
      return
    }
    void handleAdd('logo', white)
  }, [data, handleAdd, showToast])

  const doCrop = useCallback(async (c: ArtworkCandidate, crop: { x: number; y: number; size: number }, confirmOverwrite = false) => {
    if (noScope) {
      showToast('Pick an artwork scope first', 'error')
      return
    }
    setCropping(true)
    try {
      const res = await cropArtworkSquare({
        sync_target_index: syncTargetIndex,
        tmdb_id: item.tmdb_id,
        media_type: item.media_type,
        title: item.title,
        year: item.year || undefined,   // '' would fail the API's int parse
        tvdb_id: item.tvdb_id,
        imdb_id: item.imdb_id,
        source: c.source,
        ref: c.ref,
        x: crop.x,
        y: crop.y,
        size: crop.size,
        confirm_overwrite: confirmOverwrite,
      })
      if (res.status === 'exists') {
        setCropOverwrite({ candidate: c, crop })
        return
      }
      showToast(`Saved square art: ${res.written}`, 'success')
      setCropTarget(null)
      setCropOverwrite(null)
    } catch (e) {
      showToast(getApiErrorMessage(e, 'Crop failed'), 'error')
    } finally {
      setCropping(false)
    }
  }, [noScope, syncTargetIndex, item, showToast])

  // Same copy behaviour as the TMDB search card, incl. the execCommand fallback for http LAN
  // instances where navigator.clipboard is unavailable.
  const copyToClipboard = useCallback((text: string) => {
    const doFallback = () => {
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
        showToast('Copied to clipboard', 'success')
      } catch {
        showToast('Failed to copy', 'error')
      }
    }
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(text).then(() => showToast('Copied to clipboard', 'success')).catch(doFallback)
    } else {
      doFallback()
    }
  }, [showToast])

  const typeIcon = item.media_type === 'movie' ? <MovieIcon size={12} />
    : item.media_type === 'tv' ? <Tv size={12} /> : <FolderOpen size={12} />

  return (
    <div className="tmdb-result-wrapper artwork-finder-card">
      <div className={`tmdb-result-card${dropTarget.dragOver ? ' drag-over' : ''}`} {...dropTarget.dropProps}>
        <div className="tmdb-poster">
          {item.poster_url
            ? <img src={item.poster_url} alt={item.title} loading="lazy" />
            : <div className="tmdb-poster-placeholder">{item.media_type === 'movie' ? <MovieIcon size={28} /> : item.media_type === 'tv' ? <Tv size={28} /> : <FolderOpen size={28} />}</div>}
        </div>
        <div className="tmdb-result-info">
          <div className="tmdb-result-title-row">
            <span className="tmdb-result-title">{item.title}</span>
            {item.year && <span className="tmdb-result-year">{item.year}</span>}
          </div>

          {overview && <p className="tmdb-result-overview">{overview}</p>}
          {infoExtra}
        </div>

        {/* Same box as the maker card: everything actionable inside, poster + title outside. */}
        <div className="tmdb-result-box">
          <div className="tmdb-result-meta">
            <span className={`badge ${item.media_type === 'movie' ? 'badge-blue' : item.media_type === 'tv' ? 'badge-green' : 'badge-orange'}`}>{typeIcon} {item.media_type === 'movie' ? 'Movie' : item.media_type === 'tv' ? 'Series' : 'Collection'}</span>
            {missing && missing.length > 0 && (
       <>
                <span className="artwork-missing-label">Missing:</span>
                {missing.map((t) => (
                  <span key={t} className="badge artwork-missing-badge">{MISSING_LABEL[t]}</span>
                ))}
              </>
            )}
            <ReminderToggle kind="artwork" item={item} />
          </div>

          <ServiceLinks item={item} appleTv={appleTv} />

          {/* All three chips always render, matching the maker card. */}
          <div className="tmdb-result-ids tmdb-result-ids--compact">
            {idChips.map(({ label, display, copy }) => (
              display
                ? (
                  <button
                    key={label}
                    type="button"
                    className="tmdb-id-chip"
                    onClick={() => copyToClipboard(copy)}
                    title={`Copy ${label} ID`}
                  >
                    <Copy size={10} />{label}&nbsp;{display}
                  </button>
                )
                : (
                  <span key={label} className="tmdb-id-chip tmdb-id-chip--empty" title={`No ${label} ID`}>
                    No {label} ID
                  </span>
                )
            ))}
          </div>

          <div className="tmdb-result-copyrow">
            <button type="button" className="tmdb-copy-btn" onClick={() => copyToClipboard(item.year ? `${item.title} (${item.year})` : item.title)} title="Copy title with year">
              <Copy size={12} /> Title
            </button>
            {item.homepage && (
              <button type="button" className="tmdb-copy-btn" onClick={() => copyToClipboard(item.homepage)} title="Copy TMDB link">
                <Copy size={12} /> Link
              </button>
            )}
          </div>

          <div className="tmdb-gallery-toggle-row">
            {canBrowse && (
              <button type="button" className="tmdb-gallery-toggle" onClick={() => void toggle()} disabled={loading}>
                <ImageIcon size={13} />
                {loading ? 'Loading…' : open ? <><ChevronUp size={13} /> Hide</> : <><ChevronDown size={13} /> Find artwork</>}
              </button>
            )}
            <button
              type="button"
              className="tmdb-gallery-toggle"
              title="Pick a background / square art from a folder on the server"
              onClick={() => noScope ? showToast('Pick an artwork scope first', 'error') : setShowLocalPicker(true)}
            >
              <FolderOpen size={13} /> From folder
            </button>
            <button
              type="button"
              className="tmdb-gallery-toggle"
              title="Render a styled text logo for this title and add it to the scope"
              onClick={() => noScope ? showToast('Pick an artwork scope first', 'error') : setShowTextLogo(true)}
            >
              <TypeIcon size={13} /> Text logo
            </button>
          </div>
        </div>
        {dropTarget.enabled && (
          <IdarrDropZone
            active={dropTarget.dragOver}
            state={dropTarget.state}
            targetLabel={dropTarget.targetLabel}
            what="artwork"
            hint="Files are sorted by name: logo, background or squareart."
          />
        )}
      </div>

      {open && (
        <div className="tmdb-gallery-panel">
          <div className="tmdb-gallery-tabs mb-sm">
            {(sources.tvdb || sources.fanart || sources.apple) && (
              <div className="tmdb-gallery-sources" role="group" aria-label="Artwork source">
                {([['tmdb', tmdbIcon], ['tvdb', tvdbIcon], ['fanart', fanartIcon], ['apple', appleTvIcon]] as const)
                  .filter(([id]) => id === 'tmdb' || sources[id])
                  .map(([id, icon]) => (
                  <button
                    key={id}
                    type="button"
                    className={`tmdb-gallery-source tmdb-gallery-source--${id}${source === id ? ' active' : ''}${pendingSource === id ? ' tmdb-gallery-source--pending' : ''}`}
                    onClick={() => void handleSourceChange(id)}
                    disabled={loading}
                    title={`Browse ${SOURCE_LABEL[id]} artwork`}
                    aria-label={`Browse ${SOURCE_LABEL[id]} artwork`}
                  >
                    <img className="tmdb-gallery-source-icon" src={icon} alt="" />
                  </button>
                ))}
              </div>
            )}
            {/* Same language preference as the maker card's gallery; applies to the TMDB and fanart.tv listings. */}
            <div className="tmdb-gallery-lang-wrapper">
              <Globe size={13} className="tmdb-gallery-lang-icon" />
              <select
                className="tmdb-gallery-lang-select"
                value={language}
                onChange={(e) => void handleLanguageChange(e.target.value)}
                disabled={loading}
                title="Image language preference"
              >
                {TMDB_IMAGE_LANGUAGES.map((lang) => (
                  <option key={lang.value} value={lang.value}>{lang.label}</option>
                ))}
              </select>
            </div>
          </div>
          {error && <p className="tmdb-error">{error}</p>}
          {loading && !data && <p className="art-gallery-note art-gallery-note--spaced">Loading {SOURCE_LABEL[source]} artwork…</p>}
          {data && source === 'tmdb' && !data.plex_available && (
            <p className="art-gallery-note art-gallery-note--spaced text-warning">
              No Plex token configured — square art (Plex-only; TMDB has none) is unavailable. Add a Plex instance in Settings to enable it.
            </p>
          )}
          {data && SECTIONS.map(({ key, label }) => {
            const cands = candidatesForKey(data, key)
            const gridClass = key === 'logo' ? 'tmdb-gallery-grid--logos'
              : key === 'poster' ? 'tmdb-gallery-grid--posters' : 'tmdb-gallery-grid--backdrops'
            const canAdd = key !== 'poster'          // posters aren't a scope subtype
            const canCrop = key === 'poster' || key === 'background'  // good square-crop sources
            return (
              <div key={key} className="art-gallery-section">
                <div className="art-gallery-head">
                  <strong>{label}</strong>
                  <span className="art-gallery-count">{cands.length}</span>
                  {key === 'logo' && cands.length > 0 && (
                    <button type="button" className="btn-toolbar gallery-btn" onClick={autoPickWhite} title="Add the first white logo">
                      <Sparkles size={12} /> Auto-pick white
                    </button>
                  )}
                  {key === 'poster' && cands.length > 0 && (
                    <span className="art-gallery-count">— crop one into square art</span>
                  )}
                </div>
                {cands.length === 0
                  ? <p className="art-gallery-note">
                      {key === 'squareart' && source === 'fanart'
                        ? "fanart.tv has no textless square art for this title — switch to the TMDB tab for Plex's square art."
                        : key === 'squareart' && source === 'tvdb'
                          ? "TheTVDB has no square art — switch to the TMDB tab for Plex's square art."
                          : 'None found.'}
                    </p>
                  : (
                    <div className={`tmdb-gallery-grid ${gridClass}`}>
                      {cands.map((c) => {
                        const ckey = candidateKey(key, c)
                        const isAdded = !!added[ckey]
                        const isAdding = !!adding[ckey]
                        const white = key === 'logo' ? !!makeWhite[c.ref] : false
                        return (
                          <div key={ckey} className="tmdb-gallery-item">
                            <div className="tmdb-gallery-thumb-wrapper">
                              <button type="button" className={key === 'logo' ? 'tmdb-gallery-thumb-btn checkerboard' : 'tmdb-gallery-thumb-btn'} onClick={() => openPreview(key, c, white)} title="Click to preview full size">
                                <img
                                  className={['tmdb-gallery-thumb', key === 'squareart' && 'tmdb-gallery-thumb--square', offBox(key, c) && 'tmdb-gallery-thumb--contain', key === 'logo' && 'tmdb-gallery-thumb--logo', key === 'logo' && white && 'tmdb-gallery-thumb--white'].filter(Boolean).join(' ')}
                                  src={previewUrl(key, c)}
                                  alt=""
                                  loading="lazy"
                                />
                              </button>
                              {/* Collection logos are borrowed from member movies — overlay which one. */}
                              {c.origin && (
                                <span className="tmdb-gallery-origin-badge" title={`From ${c.origin}`}>{c.origin}</span>
                              )}
                            </div>
                            <div className="tmdb-gallery-item-meta">
                              <div className="tmdb-gallery-meta-row tmdb-gallery-meta-row--tight">
                                {/* Under the TMDB tab only square art comes from Plex, so its badge is
                                    the one worth showing; the TVDB and fanart.tv tabs label their own. */}
                                {c.source === 'gracenote' && <span className="badge badge-grey">Plex</span>}
                                {c.source === 'tvdb' && <span className="badge badge-grey">TVDB</span>}
                                {c.source === 'fanart' && <span className="badge badge-grey">fanart.tv</span>}
                                {c.source === 'apple' && <span className="badge badge-grey">Apple TV</span>}
                                {/* TL / language code, same badge the TMDB search gallery uses. Square art is a
                                    single Plex image with no language, so it gets none. */}
                                {key !== 'squareart' && (c.language === null
                                  ? <span className="tmdb-gallery-lang" title="Textless">TL</span>
                                  : c.language
                                    ? <span className="tmdb-gallery-lang" title={`Tagged ${c.language.toUpperCase()} — likely has text`}>{c.language.toUpperCase()}</span>
                                    : null)}
                                {c.width && c.height ? <span className="tmdb-gallery-dims">{c.width}×{c.height}</span> : null}
                                {key === 'logo' && typeof c.off_white_pct === 'number' && (
                                  <span className={`badge ${c.is_white ? 'badge-green' : 'badge-orange'}`} title={c.is_white ? 'Passes the white filter' : 'Off-white %'}>
                                    {c.is_white ? <Check size={10} /> : null} {c.off_white_pct.toFixed(1)}%
                                  </span>
                                )}
                              </div>
                              <div className="art-gallery-actions">
                                {canAdd && (shapeFitsRole(key, c)
                                  ? (
                                    <button type="button" className={`btn-toolbar gallery-btn flex-1 ${isAdded ? '' : 'btn-primary'}`} onClick={() => handleAdd(key as ArtworkSubtype, c)} disabled={isAdding || isAdded}>
                                      {isAdded ? <><Check size={12} /> Added</> : isAdding ? 'Adding…' : <><Plus size={12} /> Add</>}
                                    </button>
                                  ) : (
                                    <span className="art-gallery-action-wrap" title={`Apple TV art must be ${key === 'background' ? '16:9' : 'square'} to add as ${key === 'squareart' ? 'square art' : key}`}>
                                      <button type="button" className="btn-toolbar gallery-btn" disabled>
                                        <Plus size={12} /> Add
                                      </button>
                                    </span>
                                  ))}
                                {key === 'logo' && (
                                  <button type="button" className={`btn-toolbar gallery-btn ${white ? 'btn-primary' : ''}`} title="Recolor to solid white on save" onClick={() => setMakeWhite((m) => ({ ...m, [c.ref]: !m[c.ref] }))}>
                                    <Wand2 size={12} /> White
                                  </button>
                                )}
                                {canCrop && (
                                  <button type="button" className={key === 'poster' ? 'btn-toolbar gallery-btn flex-1' : 'btn-toolbar gallery-btn'} title="Crop this image into square art" onClick={() => noScope ? showToast('Pick an artwork scope first', 'error') : setCropTarget(c)}>
                                    <CropIcon size={12} /> Crop → Square
                                  </button>
                                )}
                              </div>
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}
              </div>
            )
          })}
          {data && item.media_type === 'tv' && (source === 'tmdb' || source === 'tvdb') && (
            <EpisodeCardsSection
              key={source}
              item={item}
              syncTargetIndex={syncTargetIndex}
              scopeLabel={scopeLabel}
              source={source}
              onPreview={(still) => setPreview({
                src: still.source === 'tvdb' ? still.ref : `https://image.tmdb.org/t/p/original${still.ref}`,
                download: still.source === 'tvdb' ? getTvdbImageProxyUrl(still.ref) : getTmdbImageProxyUrl(still.ref),
                filename: still.filename,
                isLogo: false,
                white: false,
                dims: '',
              })}
            />
          )}
          {noScope && data && (
            <p className="art-gallery-note text-warning">Choose an artwork scope at the top to enable adding.</p>
          )}
          {!noScope && scopeLabel && data && (
            <p className="art-gallery-note">Adds land in scope: <strong>{scopeLabel}</strong> (IDarr renames + uploads on its next run).</p>
          )}
        </div>
      )}

      {/* Full-size preview lightbox — mirrors the TMDB search gallery */}
      {preview && (
        <div className="tmdb-lightbox-overlay" onClick={() => setPreview(null)}>
          <div className="tmdb-gallery-lightbox" onClick={(e) => e.stopPropagation()}>
            {preview.isLogo && preview.white ? (
              // The white filter also whitens an element's own background, so keep the backing on
              // a wrapper (not the filtered img) — dark, so the recolored white logo stays visible.
              <div className="checkerboard art-lightbox-logo-pane">
                <img src={preview.src} alt="Preview" className="art-lightbox-logo-img" />
              </div>
            ) : (
              <img
                className={`tmdb-gallery-lightbox-img${preview.isLogo ? ' tmdb-gallery-lightbox-img--logo' : ''}`}
                src={preview.src}
                alt="Preview"
              />
            )}
            <div className="tmdb-gallery-lightbox-actions">
              {preview.dims && <span className="tmdb-gallery-dims">{preview.dims}</span>}
              <button
                type="button"
                className="btn-toolbar btn-primary lightbox-btn"
                onClick={() => void downloadImage(preview.download, preview.filename)}
              >
                <Download size={13} /> Download
              </button>
            </div>
          </div>
          <button type="button" className="btn-icon btn-icon-filled tmdb-lightbox-close" onClick={() => setPreview(null)}>×</button>
        </div>
      )}

      {/* Overwrite confirmation — mirrors the PSD-export overwrite modal */}
      {overwriteConfirm && (
        <Modal onClose={() => setOverwriteConfirm(null)} closeOnOverlay={false}>
          <Modal.Header title="Overwrite existing artwork?" />
          <Modal.Body>
            <p className="modal-text">
              This scope already has a file with this name:
            </p>
            <div className="psd-not-found-filename"><code>{overwriteConfirm.filename}</code></div>
            {scopeLabel && (
              <div className="psd-not-found-folder">
                <span className="psd-not-found-folder-label">Scope:</span>
                <code>{scopeLabel}</code>
              </div>
            )}
            <p className="modal-note text-warning">
              Overwriting moves the existing file to the IDarr duplicates folder and saves this one in its place.
            </p>
          </Modal.Body>
          <Modal.Footer>
            <button className="btn-secondary" onClick={() => setOverwriteConfirm(null)}>Cancel</button>
            <button
              className="btn-danger"
              onClick={() => {
                const o = overwriteConfirm
                setOverwriteConfirm(null)
                void handleAdd(o.subtype, o.candidate, true)
              }}
            >
              Overwrite
            </button>
          </Modal.Footer>
        </Modal>
      )}

      {/* Crop-to-square tool */}
      {cropTarget && (
        <SquareCropModal
          imageUrl={fullUrl(cropTarget)}
          title={item.year ? `${item.title} (${item.year})` : item.title}
          saving={cropping}
          onCancel={() => { setCropTarget(null); setCropOverwrite(null) }}
          onSave={(crop) => void doCrop(cropTarget, crop, false)}
        />
      )}

      {/* Crop overwrite confirmation */}
      {cropOverwrite && (
        <Modal onClose={() => setCropOverwrite(null)} closeOnOverlay={false}>
          <Modal.Header title="Overwrite existing square art?" />
          <Modal.Body>
            <p className="modal-text">
              This scope already has square art for this title. Overwriting moves the existing file to the
              IDarr duplicates folder and saves the cropped one in its place.
            </p>
            {scopeLabel && (
              <div className="psd-not-found-folder">
                <span className="psd-not-found-folder-label">Scope:</span>
                <code>{scopeLabel}</code>
              </div>
            )}
          </Modal.Body>
          <Modal.Footer>
            <button className="btn-secondary" onClick={() => setCropOverwrite(null)}>Cancel</button>
            <button
              className="btn-danger"
              onClick={() => {
                const o = cropOverwrite
                setCropOverwrite(null)
                void doCrop(o.candidate, o.crop, true)
              }}
            >
              Overwrite
            </button>
          </Modal.Footer>
        </Modal>
      )}

      {/* Pick backgrounds / square art from a server-side folder */}
      {showLocalPicker && syncTargetIndex != null && (
        <LocalArtworkPickerModal
          item={item}
          syncTargetIndex={syncTargetIndex}
          scopeLabel={scopeLabel}
          onClose={() => setShowLocalPicker(false)}
        />
      )}

      {/* Render a styled text logo for this title */}
      {showTextLogo && syncTargetIndex != null && (
        <TextLogoModal
          item={item}
          syncTargetIndex={syncTargetIndex}
          scopeLabel={scopeLabel}
          onClose={() => setShowTextLogo(false)}
        />
      )}
    </div>
  )
}
