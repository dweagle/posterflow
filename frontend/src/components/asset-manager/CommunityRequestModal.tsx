import type { TitleType } from '../../utils/mediaTypes'
import { useState, useEffect, useCallback, useRef } from 'react'
import { AlertCircle, Check, ExternalLink, Loader2, Star, LogOut, User } from 'lucide-react'
import { type TmdbCandidate, searchUnmatchedTmdb, tmdbCandidateKey, tmdbCandidateLink, tmdbSearchFailure } from '../../api/client'
import { submitCommunityRequest } from '../../api/client'
import { useToast } from '../Toast'
import { useDiscordAuth } from '../../hooks/useDiscordAuth'
import { useVisiblePosterStyles, EXTRA_TAGS, isValidDiscordUsername, getStoredPosterStyle, setStoredPosterStyle, useAlreadyMadeWarning, withRequestFlags } from '../community/posterStyles'
import { MATCHED_BY_ID_GENERIC } from '../../utils/mediaServer'
import Modal from '../../components/Modal'
import TmdbSearchFailure from './TmdbSearchFailure'

type TmdbSearchType = TitleType | 'person'

type CommunityRequestModalProps = {
  title: string
  year: number | null
  tmdbType: TmdbSearchType
  seasonNumbers?: number[]
  tmdbApiKeyConfigured: boolean
  onClose: () => void
  // Authoritative refs from Plex/*arr — used to resolve the exact TMDB match by
  // id and preselect it (fixes foreign titles the name search can't find).
  tmdbId?: number | null
  tvdbId?: number | null
  imdbId?: string | null
}

export default function CommunityRequestModal({
  title,
  year,
  tmdbType,
  seasonNumbers,
  tmdbApiKeyConfigured,
  onClose,
  tmdbId,
  tvdbId,
  imdbId,
}: CommunityRequestModalProps) {
  const visibleStyles = useVisiblePosterStyles()
  const { showToast } = useToast()
  const { isConnected, username, token, connecting, connectError, login, logout } = useDiscordAuth()
  const [candidates, setCandidates] = useState<TmdbCandidate[] | null>(null)
  const [personCandidates, setPersonCandidates] = useState<TmdbCandidate[]>([])
  const [loading, setLoading] = useState(tmdbApiKeyConfigured)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [selected, setSelected] = useState<TmdbCandidate | null>(null)
  const [isCustomRequest, setIsCustomRequest] = useState(false)
  // Seed from the remembered CL2K/MM2K choice so it sticks between requests.
  const [posterStyle, setPosterStyle] = useState<string | null>(getStoredPosterStyle)
  const [extraTags, setExtraTags] = useState<string[]>([])
  const [notes, setNotes] = useState('')
  const [pingDiscordId, setPingDiscordId] = useState('')
  const [includeCollectionMovies, setIncludeCollectionMovies] = useState(false)
  const [wantOriginalLanguage, setWantOriginalLanguage] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [submitted, setSubmitted] = useState(false)
  // Set when the user hits submit without picking a TMDB match (and not custom);
  // surfaces an inline warning + highlights the results. Auto-clears once resolved.
  const [pickWarning, setPickWarning] = useState(false)
  const candidatesRef = useRef<HTMLDivElement>(null)

  const effectiveName = username ?? ''

  const cleanTitle = year ? title.replace(/\s*\(\d{4}\)\s*$/, '').trim() : title

  // Combine main + person candidates, deduplicating by tmdb_id
  const allCandidates: TmdbCandidate[] = (() => {
    const main = candidates ?? []
    // Only append person results that aren't already in the main list
    const mainIds = new Set(main.map(tmdbCandidateKey))
    const extra = personCandidates.filter((c) => !mainIds.has(tmdbCandidateKey(c)))
    return [...main, ...extra]
  })()

  const runSearch = useCallback(() => {
    setLoading(true)
    setSearchError(null)
    // A fresh search starts over on the custom box and its warning
    setIsCustomRequest(false)
    setPickWarning(false)
    // Run main search + person search in parallel (skip person search if already searching persons)
    const mainSearch = searchUnmatchedTmdb({ title: cleanTitle, year, type: tmdbType, tmdb_id: tmdbId, tvdb_id: tvdbId, imdb_id: imdbId, tvdb_fallback: true })
    // People are only a fallback, so a failed person search leaves the title's own results standing
    const personSearch = tmdbType !== 'person'
      ? searchUnmatchedTmdb({ title: cleanTitle, year: null, type: 'person' }).catch(() => ({ candidates: [] as TmdbCandidate[] }))
      : Promise.resolve({ candidates: [] as TmdbCandidate[] })

    Promise.all([mainSearch, personSearch])
      .then(([mainResult, personResult]) => {
        setCandidates(mainResult.candidates)
        // Preselect the exact id-resolved match if the backend found one; otherwise
        // fall back to auto-selecting a single unambiguous result.
        const matched = mainResult.candidates.find((c) => c.auto_matched)
        // Person results are a fallback for when the media search is unsure. When we
        // already have a confident match (exact id match, or a single media result)
        // they're just noise that pushes the list into a scrollbar — drop them so the
        // one real card shows in full.
        const confident = !!matched || mainResult.candidates.length === 1
        setPersonCandidates(confident ? [] : personResult.candidates)
        if (matched) setSelected(matched)
        else if (mainResult.candidates.length === 1) setSelected(mainResult.candidates[0])
      })
      .catch((err) => {
        setCandidates([])
        setPersonCandidates([])
        setSearchError(tmdbSearchFailure(err))
      })
      .finally(() => setLoading(false))
  }, [cleanTitle, year, tmdbType, tmdbId, tvdbId, imdbId])

  // Auto-search on open
  useEffect(() => {
    if (tmdbApiKeyConfigured) runSearch()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const toggleExtraTag = useCallback((tag: string) => {
    setExtraTags((prev) => (prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag]))
  }, [])

  // Non-blocking notice when this item was already fulfilled in the chosen style.
  // Mirrors the submit payload: 'season' only carries a number when single-season.
  // A person picked from the fallback results is its own request: never a season of the show
  // that shares its TMDB id, and never carrying the unmatched item's year.
  const isPersonRequest = selected?.media_type === 'person'
  const isSeasonRequest = !isPersonRequest && seasonNumbers != null && seasonNumbers.length > 0
  const isCollectionRequest = !isSeasonRequest && (selected?.media_type ?? tmdbType) === 'collection'
  const canWantOriginalLanguage = (selected?.media_type ?? tmdbType) !== 'person'
  const alreadyMade = useAlreadyMadeWarning(
    {
      tmdb_id: selected?.tmdb_id ?? null,
      media_type: isSeasonRequest ? 'season' : (selected?.media_type ?? tmdbType),
      season_number: isSeasonRequest && seasonNumbers!.length === 1 ? seasonNumbers![0] : null,
      title: selected?.title ?? cleanTitle,
    },
    posterStyle,
  )

  const hasResults = allCandidates.length > 0
  // No match can be picked: there is no key to search with, or the search failed
  const searchUnavailable = !tmdbApiKeyConfigured || searchError != null
  // The search ran and found nothing, so the request can only be a custom one
  const nothingFound = !searchUnavailable && !hasResults
  // Sending without a TMDB match takes the custom box, unless the search found nothing
  const tmdbSelectionRequired = (hasResults || searchUnavailable) && !selected && !isCustomRequest
  // Only show the warning while the selection is actually still missing — picking a
  // match or checking "custom request" flips tmdbSelectionRequired and hides it.
  const showPickWarning = pickWarning && tmdbSelectionRequired

  const handleSubmit = useCallback(async () => {
    if (submitting || loading) return
    // Block + warn when no TMDB match is picked and the request is not marked custom.
    if (tmdbSelectionRequired) {
      setPickWarning(true)
      showToast(
        hasResults
          ? 'Pick the correct TMDB match below, or check “This is a custom request.”'
          : 'No TMDB match is selected. Check “This is a custom request” to send without one.',
        'error',
      )
      candidatesRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
      return
    }
    const trimmedName = effectiveName.trim()
    if (!trimmedName || !token) return
    setSubmitting(true)
    try {
      const isSeason = isSeasonRequest
      const isMultiSeason = isSeason && seasonNumbers!.length > 1
      let notesValue = notes.trim() || null
      let seasonNumber: number | null = null
      if (isSeason) {
        if (!isMultiSeason) {
          seasonNumber = seasonNumbers![0]
        } else {
          const seasonsStr = `Seasons: ${seasonNumbers!.join(', ')}`
          notesValue = notesValue ? `${seasonsStr}\n\n${notesValue}` : seasonsStr
        }
      }
      notesValue = withRequestFlags(notesValue, {
        allCollectionMovies: isCollectionRequest && includeCollectionMovies,
        originalLanguage: canWantOriginalLanguage && wantOriginalLanguage,
      })
      // Use TMDB match if selected, otherwise fall back to the original asset title/year
      const trimmedPingId = pingDiscordId.trim()
      const validPingId = trimmedPingId && isValidDiscordUsername(trimmedPingId) ? trimmedPingId : null
      const styleTags = [posterStyle, ...extraTags].filter(Boolean) as string[]
      const result = await submitCommunityRequest({
        tmdb_id: selected?.tmdb_id ?? null,
        media_type: isSeason ? 'season' : (selected?.media_type ?? tmdbType),
        title: selected?.title ?? cleanTitle,
        year: isPersonRequest ? null : (selected?.year ?? year),
        season_number: seasonNumber,
        poster_path: selected?.poster_url ?? null,
        imdb_id: selected?.imdb_id ?? null,
        tvdb_id: selected?.tvdb_id ?? null,
        notes: notesValue,
        style_tags: styleTags.length > 0 ? styleTags : undefined,
        requested_by: trimmedName,
        ping_discord_id: validPingId,
        discord_token: token,
      })

      setSubmitted(true)
      showToast(
        result.status === 'already_requested'
          ? 'Already requested!'
          : result.status === 'upgraded'
            ? 'Upgraded the open season request to a show-level request!'
            : 'Request submitted!',
        result.status === 'already_requested' ? 'info' : 'success',
      )
    } catch (err: unknown) {
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      showToast(detail ?? 'Failed to submit request', 'error')
    } finally {
      setSubmitting(false)
    }
  }, [selected, submitting, loading, hasResults, effectiveName, notes, posterStyle, extraTags, pingDiscordId, token, showToast, tmdbSelectionRequired, isPersonRequest, isSeasonRequest, isCollectionRequest, includeCollectionMovies, canWantOriginalLanguage, wantOriginalLanguage])

  // Auto-close shortly after a successful submit. Cleared on unmount so a pending
  // close can't fire after the modal is gone.
  useEffect(() => {
    if (!submitted) return
    const id = setTimeout(onClose, 1200)
    return () => clearTimeout(id)
  }, [submitted, onClose])

  return (
    <Modal onClose={onClose} className="community-req-modal">
      <Modal.Header title="Request Community Poster" />
      <div className="creq-rate-limit-notice">
        Limited to 5 new requests per day.
      </div>

      
      <Modal.Body>
        {/* Item being requested */}
        <div className="creq-item-label">
          Requesting a poster for:
          <strong className="creq-item-title"> {cleanTitle}</strong>
          {year && <span className="creq-item-year"> ({year})</span>}
          {seasonNumbers && seasonNumbers.length > 0 ? (
            <span className="tmdb-type-badge tmdb-type-badge--season">
              {seasonNumbers.length === 1
                ? `Season ${seasonNumbers[0]}`
                : `Seasons: ${seasonNumbers.join(', ')}`}
            </span>
          ) : (
            <span className={`tmdb-type-badge tmdb-type-badge--${tmdbType === 'show' ? 'show' : tmdbType}`}>
              {tmdbType}
            </span>
          )}
        </div>

        {/* TMDB match picker */}
        <div className="creq-section-label">Pick the correct TMDB match:</div>

        {showPickWarning && (
          <div className="creq-pick-warning" role="alert">
            <AlertCircle size={14} />
            {hasResults ? (
              <span>Pick the correct TMDB match below, or check <strong>“This is a custom request.”</strong></span>
            ) : (
              <span>No TMDB match is selected. Check <strong>“This is a custom request”</strong> to send without one.</span>
            )}
          </div>
        )}

        {!tmdbApiKeyConfigured ? (
          <div className="tmdb-candidates-warning">
            <AlertCircle size={14} />
            <span>No TMDB API key configured. Add it in <strong>Settings → General → API Keys</strong>.</span>
          </div>
        ) : loading ? (
          <div className="creq-loading">
            <Loader2 size={16} className="spinning" />
            <span>Searching TMDB…</span>
          </div>
        ) : searchError ? (
          <TmdbSearchFailure reason={searchError} onRetry={runSearch} />
        ) : allCandidates.length === 0 ? (
          <div className="creq-no-results">
            No TMDB results found.
          </div>
        ) : (
          <div className={`creq-candidates${allCandidates.length <= 1 ? ' creq-candidates--single' : ''}${showPickWarning ? ' creq-candidates--warn' : ''}`} ref={candidatesRef}>
            {allCandidates.map((c, i) => {
              const isSelected = selected != null && tmdbCandidateKey(selected) === tmdbCandidateKey(c)
              const isPerson = c.media_type === 'person'
              const link = tmdbCandidateLink(c)
              return (
                <button
                  key={i}
                  type="button"
                  className={`creq-candidate${isSelected ? ' selected' : ''}`}
                  onClick={() => { setSelected(isSelected ? null : c); setIsCustomRequest(false) }}
                >
                  {c.poster_url ? (
                    <img src={c.poster_url} alt="" className="creq-candidate-poster" loading="lazy" />
                  ) : (
                    <div className={`creq-candidate-poster creq-candidate-poster--empty${isPerson ? ' creq-candidate-poster--person' : ''}`}>
                      {isPerson && <User size={22} className="is-dimmed" />}
                    </div>
                  )}
                  <div className="creq-candidate-info">
                    <div className="creq-candidate-title">
                      {c.title}
                      {c.year && <span className="creq-candidate-year"> ({c.year})</span>}
                      {c.auto_matched && (
                        <span className="tmdb-matched-badge" title={MATCHED_BY_ID_GENERIC}>
                          <Check size={11} /> Matched
                        </span>
                      )}
                    </div>
                    {isPerson && (
                      <span className="tmdb-type-badge tmdb-type-badge--person">Person</span>
                    )}
                    <a
                      href={link.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="creq-tmdb-link"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <ExternalLink size={11} />
                      {link.label}
                    </a>
                  </div>
                  {isSelected && <Check size={16} className="creq-selected-check" />}
                </button>
              )
            })}
          </div>
        )}

        {/* Custom request checkbox: shown while nothing is selected, and already ticked when the search found nothing */}
        {!loading && !selected && (
          <label className="creq-custom-request-label">
            <input
              type="checkbox"
              checked={isCustomRequest || nothingFound}
              disabled={nothingFound}
              onChange={(e) => setIsCustomRequest(e.target.checked)}
            />
            This is a custom request — no matching TMDB item available
          </label>
        )}

        {isCollectionRequest && (
          <label className="creq-custom-request-label">
            <input
              type="checkbox"
              checked={includeCollectionMovies}
              onChange={(e) => setIncludeCollectionMovies(e.target.checked)}
            />
            Also request posters for every movie in this collection
          </label>
        )}

        {canWantOriginalLanguage && (
          <label className="creq-custom-request-label">
            <input
              type="checkbox"
              checked={wantOriginalLanguage}
              onChange={(e) => setWantOriginalLanguage(e.target.checked)}
            />
            Also request an original-language poster/logo
          </label>
        )}

        {/* Poster style — required, single choice */}
        <div className="creq-section-label mt-md">
          Poster style <span className="request-required">required</span>
        </div>
        <div className="request-style-tags">
          {visibleStyles.map((s) => (
            <button
              key={s.value}
              type="button"
              className={`request-style-tag${posterStyle === s.value ? ' selected' : ''}`}
              onClick={() => setPosterStyle((prev) => {
                const next = prev === s.value ? null : s.value
                if (next) setStoredPosterStyle(next)
                return next
              })}
            >
              {s.label}
            </button>
          ))}
          <span className="request-style-tags-sep" aria-hidden="true" />
          <span className="request-style-tags-hint">Preferences <span className="request-optional">(optional)</span></span>
          {EXTRA_TAGS.map((tag) => (
            <button
              key={tag}
              type="button"
              className={`request-style-tag${extraTags.includes(tag) ? ' selected' : ''}`}
              onClick={() => toggleExtraTag(tag)}
            >
              {tag}
            </button>
          ))}
        </div>

        {alreadyMade && (
          <div className="tmdb-candidates-warning mt-sm" role="alert">
            <AlertCircle size={14} />
            <span>{alreadyMade}</span>
          </div>
        )}

        {/* Discord identity */}
        <div className="creq-section-label mt-md">
          Discord account <span className="request-required">required</span>
        </div>
        {isConnected && username ? (
          <div className="creq-discord-connected">
            <span className="creq-discord-username">✓ {username}</span>
            <button type="button" className="creq-discord-logout" onClick={logout} title="Disconnect Discord">
              <LogOut size={12} />
              Disconnect
            </button>
          </div>
        ) : (
          <div className="creq-discord-connect-row">
            <button
              type="button"
              className="creq-discord-btn"
              onClick={login}
              disabled={connecting}
            >
              {connecting ? <Loader2 size={13} className="spinning" /> : null}
              {connecting ? 'Connecting…' : 'Connect with Discord'}
            </button>
          </div>
        )}
        {connectError && <div className="creq-discord-error">{connectError}</div>}

        {/* Ping a user */}
        <div className="creq-section-label mt-md">
          Ping a Discord user <span className="request-optional">(optional)</span>
        </div>
        <input
          type="text"
          className="request-notes-textarea request-single-input"
          placeholder="Discord username (e.g. dweagle79)"
          value={pingDiscordId}
          onChange={(e) => setPingDiscordId(e.target.value.slice(0, 32))}
          maxLength={32}
        />
        {pingDiscordId.length > 0 && !isValidDiscordUsername(pingDiscordId) && (
          <div className="creq-field-hint text-warning-strong">
            Must be 2–32 characters. @everyone and @here are not allowed.
          </div>
        )}

        {/* Notes */}
        <div className="creq-section-label mt-md">
          Notes <span className="request-optional">(optional)</span>
        </div>
        <textarea
          className="request-notes-textarea"
          placeholder="Any special instructions, season numbers, extra context…"
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          rows={3}
          maxLength={500}
        />
      </Modal.Body>
      <Modal.Footer>
        <button className="btn-secondary" onClick={onClose}>Cancel</button>
        <button
          className="btn-primary"
          onClick={handleSubmit}
          disabled={submitting || submitted || loading || !isConnected || !effectiveName.trim() || !posterStyle}
          title={
            !posterStyle ? 'Select a poster style (CL2K or MM2K)' :
            loading ? 'Waiting for the TMDB search' :
            tmdbSelectionRequired ? 'Pick a TMDB match or check "custom request"' :
            undefined
          }
        >
          {submitting ? (
            <Loader2 size={14} className="spinning" />
          ) : submitted ? (
            <Check size={14} />
          ) : (
            <Star size={14} />
          )}
          {submitted ? 'Submitted!' : 'Request Poster'}
        </button>
      </Modal.Footer>
    </Modal>
  )
}
