import { useState } from 'react'
import { Check, ChevronDown, ChevronUp, Plus } from 'lucide-react'
import {
  addEpisodeCard,
  getApiErrorMessage,
  getEpisodeStills,
  getTvDetails,
  type EpisodeStill,
  type TmdbSearchResult,
} from '../../api/client'
import type { EpisodeStillSource, TmdbSeasonInfo } from '../../api/makerTools'
import { useToast } from '../Toast'
import Modal from '../../components/Modal'

type Props = {
  item: TmdbSearchResult
  /** Index of the chosen artwork scope in the IDarr sync targets, or null if none. */
  syncTargetIndex: number | null
  scopeLabel: string | null
  /** The source tab being browsed. Seasons, episodes and stills all come from it. */
  source?: EpisodeStillSource
  /** Opens an episode's still full size in the card's lightbox. */
  onPreview?: (still: EpisodeStill) => void
}

// The still size TMDB serves for a tile; the full image is fetched only for a preview or an add.
const TMDB_STILL_THUMB = 'https://image.tmdb.org/t/p/w300'

const SOURCE_NAME: Record<EpisodeStillSource, string> = { tmdb: 'TMDB', tvdb: 'TheTVDB' }

// A TVDB ref is already the image's address.
const thumbUrl = (e: EpisodeStill) => (e.source === 'tvdb' ? e.ref : `${TMDB_STILL_THUMB}${e.ref}`)

const seasonLabel = (season: number) => (season === 0 ? 'Specials' : `S${String(season).padStart(2, '0')}`)
const episodeLabel = (e: EpisodeStill) => `E${String(e.episode).padStart(2, '0')}`

/**
 * Episode cards for a show in the Artwork Finder: pick a season, see each episode with the
 * still the source has for it, and add one or all into the scope's cards folder.
 */
function EpisodeCardsSection({ item, syncTargetIndex, scopeLabel, source = 'tmdb', onPreview }: Props) {
  const { showToast } = useToast()
  const [open, setOpen] = useState(false)
  const [seasons, setSeasons] = useState<TmdbSeasonInfo[] | null>(null)
  const [season, setSeason] = useState<number | null>(null)
  const [episodes, setEpisodes] = useState<EpisodeStill[] | null>(null)
  const [loading, setLoading] = useState(false)
  const [adding, setAdding] = useState<Record<number, boolean>>({})
  const [addingAll, setAddingAll] = useState(false)
  const [overwrite, setOverwrite] = useState<EpisodeStill | null>(null)
  const noScope = syncTargetIndex == null
  const sourceName = SOURCE_NAME[source]

  const toggle = async () => {
    const next = !open
    setOpen(next)
    if (!next || seasons) return
    try {
      const details = await getTvDetails(item.tmdb_id, item.tvdb_id)
      // The seasons listed are the source's own, since its episode numbers name the cards.
      setSeasons((source === 'tvdb' ? details.tvdb_seasons : details.tmdb_seasons) ?? [])
    } catch (e) {
      setSeasons([])
      showToast(getApiErrorMessage(e, 'Could not load the seasons'), 'error')
    }
  }

  const showSeason = async (number: number) => {
    setSeason(number)
    setEpisodes(null)
    setLoading(true)
    try {
      const res = await getEpisodeStills(item, number, syncTargetIndex, source)
      setEpisodes(res.episodes)
    } catch (e) {
      setEpisodes([])
      showToast(getApiErrorMessage(e, 'Could not load the episodes'), 'error')
    } finally {
      setLoading(false)
    }
  }

  // Returns what happened so "Add all" can count; a card already there is asked about only for a single add.
  const addOne = async (e: EpisodeStill, confirmOverwrite = false, ask = true): Promise<'added' | 'exists' | 'error'> => {
    if (syncTargetIndex == null) {
      showToast('Pick an artwork scope first', 'error')
      return 'error'
    }
    setAdding((a) => ({ ...a, [e.episode]: true }))
    try {
      const res = await addEpisodeCard({
        sync_target_index: syncTargetIndex,
        tmdb_id: item.tmdb_id,
        title: item.title,
        year: item.year || undefined,
        tvdb_id: item.tvdb_id,
        imdb_id: item.imdb_id,
        season: e.season,
        episode: e.episode,
        ref: e.ref,
        source: e.source,
        confirm_overwrite: confirmOverwrite,
      })
      if (res.status === 'exists') {
        if (ask) setOverwrite(e)
        return 'exists'
      }
      setEpisodes((list) => (list ?? []).map((row) => (row.episode === e.episode ? { ...row, have: true } : row)))
      if (ask) showToast(`Added ${res.written}`, 'success')
      return 'added'
    } catch (err) {
      showToast(getApiErrorMessage(err, 'Add failed'), 'error')
      return 'error'
    } finally {
      setAdding((a) => ({ ...a, [e.episode]: false }))
    }
  }

  const addAll = async () => {
    const wanted = (episodes ?? []).filter((e) => e.ref && !e.have)
    if (!wanted.length) return
    setAddingAll(true)
    let added = 0
    for (const e of wanted) {
      if ((await addOne(e, false, false)) === 'added') added += 1
    }
    setAddingAll(false)
    showToast(`Added ${added} of ${wanted.length} episode card${wanted.length === 1 ? '' : 's'} for ${seasonLabel(season ?? 0)}`, added ? 'success' : 'error')
  }

  const missing = (episodes ?? []).filter((e) => e.ref && !e.have).length

  return (
    <div className="art-gallery-section">
      <div className="art-gallery-head">
        <strong>Episode cards</strong>
        <button type="button" className="btn-toolbar gallery-btn" onClick={() => void toggle()} aria-expanded={open}>
          {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />} {open ? 'Hide' : 'Browse by season'}
        </button>
      </div>
      {open && (
        <div className="tmdb-season-picker">
          {seasons == null
            ? <p className="art-gallery-note">Loading seasons…</p>
            : seasons.length === 0
              ? <p className="art-gallery-note">{sourceName} lists no seasons for this show.</p>
              : (
                <>
                  <div className="tmdb-season-chips">
                    {seasons.map((s) => (
                      <button
                        key={s.season_number}
                        type="button"
                        className={`tmdb-season-chip${season === s.season_number ? ' active' : ''}`}
                        onClick={() => void showSeason(s.season_number)}
                        disabled={loading}
                      >
                        {seasonLabel(s.season_number)}
                      </button>
                    ))}
                  </div>
                  {season != null && (loading
                    ? <p className="art-gallery-note">Loading episodes…</p>
                    : !episodes || episodes.length === 0
                      ? <p className="art-gallery-note">{sourceName} lists no episodes for {seasonLabel(season)}.</p>
                      : (
                        <>
                          <div className="art-gallery-head">
                            <span className="art-gallery-count">{episodes.length} episodes</span>
                            <button type="button" className="btn-toolbar gallery-btn btn-primary" onClick={() => void addAll()} disabled={noScope || addingAll || missing === 0}>
                              <Plus size={12} /> {addingAll ? 'Adding…' : `Add all ${missing}`}
                            </button>
                          </div>
                          <p className="art-gallery-note art-gallery-note--spaced">The still {sourceName} has for each episode. A card is saved as a JPG named for its episode.</p>
                          <div className="tmdb-gallery-grid tmdb-gallery-grid--backdrops">
                            {episodes.map((e) => (
                              <div key={e.episode} className="tmdb-gallery-item">
                                <div className="tmdb-gallery-thumb-wrapper">
                                  {e.ref
                                    ? (
                                      <button type="button" className="tmdb-gallery-thumb-btn" onClick={() => onPreview?.(e)} title="Click to preview full size">
                                        <img className="tmdb-gallery-thumb" src={thumbUrl(e)} alt="" loading="lazy" />
                                      </button>
                                    )
                                    : <div className="episode-card-no-still">No still on {sourceName}</div>}
                                </div>
                                <div className="tmdb-gallery-item-meta">
                                  {/* One line per tile, so every tile is the same height and the buttons line up. */}
                                  <div className="tmdb-gallery-meta-row tmdb-gallery-meta-row--tight">
                                    <span className="badge badge-grey">{episodeLabel(e)}</span>
                                    <span className="episode-card-name" title={e.name}>{e.name}</span>
                                  </div>
                                  <div className="art-gallery-actions">
                                    <button
                                      type="button"
                                      className={`btn-toolbar gallery-btn flex-1 ${e.have ? '' : 'btn-primary'}`}
                                      onClick={() => void addOne(e)}
                                      disabled={noScope || !e.ref || addingAll || !!adding[e.episode]}
                                      title={e.have ? `${e.filename} is already in the scope. Click to replace it.` : undefined}
                                    >
                                      {adding[e.episode] ? 'Adding…' : e.have ? <><Check size={12} /> Added</> : <><Plus size={12} /> Add</>}
                                    </button>
                                  </div>
                                </div>
                              </div>
                            ))}
                          </div>
                        </>
                      ))}
                </>
              )}
        </div>
      )}

      {overwrite && (
        <Modal onClose={() => setOverwrite(null)} closeOnOverlay={false}>
          <Modal.Header title="Overwrite existing card?" />
          <Modal.Body>
            <p className="modal-text">This scope already has a file with this name:</p>
            <div className="psd-not-found-filename"><code>{overwrite.filename}</code></div>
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
            <button className="btn-secondary" onClick={() => setOverwrite(null)}>Cancel</button>
            <button
              className="btn-danger"
              onClick={() => {
                const target = overwrite
                setOverwrite(null)
                void addOne(target, true)
              }}
            >
              Overwrite
            </button>
          </Modal.Footer>
        </Modal>
      )}
    </div>
  )
}

export default EpisodeCardsSection
