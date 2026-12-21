// Shared community poster-style vocabulary, used by every request-creation
// surface (the New Community Request modal and the Lists "Move to Request" flow)
// so the two never drift.
import { useCallback, useEffect, useState } from 'react'
import { getFulfilledRequestStyles, type FulfilledStylesQuery } from '../../api/community'
import { isPosterStyleHidden, useHiddenPosterStyles } from '../../hooks/useHiddenPosterStyles'
import { POSTER_STYLES, styleTag, type PosterStyle } from '../../utils/posterStyles'

// Required, single-select style. The stored tag values keep the "… Style" suffix
// for consistency with existing requests; cards derive the badge from them.
export const POSTER_STYLE_OPTIONS: { value: string; label: string }[] = POSTER_STYLES.map((style) => ({ value: styleTag(style), label: style }))

// POSTER_STYLE_OPTIONS minus the ones hidden in General settings; every style picker renders this.
export function useVisiblePosterStyles(): { value: string; label: string }[] {
  const hidden = useHiddenPosterStyles()
  return POSTER_STYLE_OPTIONS.filter((s) => !hidden.has(s.label))
}

// Optional extra style preferences (multi-select).
export const EXTRA_TAGS = ['Anime Movie', 'Anime TV']

// Community poster style (CL2K/MM2K) from a request's style_tags or a list
// item's style_tag (tags carry either "CL2K Style" or bare "CL2K"). CL2K wins
// if both appear — mirrors the backend's _request_style().
export function getStyleLabel(tags: string[] | null | undefined): PosterStyle | null {
  const t = tags ?? []
  return POSTER_STYLES.find((style) => t.includes(styleTag(style)) || t.includes(style)) ?? null
}

export function isValidDiscordUsername(value: string): boolean {
  const v = value.trim()
  return v.length >= 2 && v.length <= 32 && !/^@?(everyone|here)$/i.test(v)
}

// ── Request flags ────────────────────────────────────────────────────────────
// Extra asks ride as leading "Includes: …" lines of the notes, after any season-set
// "Seasons: 1, 2, 3" line (no schema/RPC change); notify-discord lifts them into the
// thread title and the request card shows a chip per flag.
export const COLLECTION_ALL_MOVIES_NOTE = 'Includes: all movies in the collection'
export const ORIGINAL_LANGUAGE_NOTE = 'Includes: original-language poster/logo'

export type RequestFlags = { allCollectionMovies?: boolean; originalLanguage?: boolean }

const isFlagLine = (line: string) => line.startsWith('Includes: ') || line.startsWith('Seasons: ')

export function withRequestFlags(notes: string | null, flags: RequestFlags): string | null {
  const lines = [
    ...(flags.allCollectionMovies ? [COLLECTION_ALL_MOVIES_NOTE] : []),
    ...(flags.originalLanguage ? [ORIGINAL_LANGUAGE_NOTE] : []),
  ]
  if (lines.length === 0) return notes
  const rest = (notes ?? '').split('\n')
  // The season parsers read only the first line, so a "Seasons:" line stays first.
  const seasonLine = rest[0].startsWith('Seasons: ') ? rest.shift() : null
  const head = [seasonLine, ...lines].filter(Boolean).join('\n')
  const body = rest.join('\n').trim()
  return body ? `${head}\n\n${body}` : head
}

export function hasRequestFlag(notes: string | null | undefined, flag: string): boolean {
  for (const raw of (notes ?? '').split('\n')) {
    const line = raw.trim()
    if (line === flag) return true
    if (!isFlagLine(line)) return false
  }
  return false
}

export function hasCollectionMoviesNote(mediaType: string | null | undefined, notes: string | null | undefined): boolean {
  return mediaType === 'collection' && hasRequestFlag(notes, COLLECTION_ALL_MOVIES_NOTE)
}

// ── Remembered poster-style choice ───────────────────────────────────────────
// The last CL2K/MM2K the user picked, kept in localStorage so it sticks across
// modal opens and page reloads instead of resetting each time.
const POSTER_STYLE_STORAGE_KEY = 'posterflow.posterStyle'

function isKnownPosterStyle(value: unknown): value is string {
  return typeof value === 'string' && POSTER_STYLE_OPTIONS.some((s) => s.value === value)
}

export function getStoredPosterStyle(): string | null {
  try {
    const raw = localStorage.getItem(POSTER_STYLE_STORAGE_KEY)
    if (!isKnownPosterStyle(raw)) return null
    // a remembered style the user has since hidden must not preselect itself
    const label = POSTER_STYLE_OPTIONS.find((s) => s.value === raw)?.label ?? raw
    return isPosterStyleHidden(label) ? null : raw
  } catch {
    return null
  }
}

export function setStoredPosterStyle(value: string): void {
  try {
    localStorage.setItem(POSTER_STYLE_STORAGE_KEY, value)
  } catch {
    /* ignore blocked/unavailable storage */
  }
}

// ── "Already made" warning ───────────────────────────────────────────────────
// Re-requesting a fulfilled item is allowed, but the user should know it was
// already made and explain in the notes what they want different. Returns the
// warning text for the current item + chosen style, or null.
export function useAlreadyMadeWarning(
  item: {
    tmdb_id?: number | null
    media_type?: string | null
    season_number?: number | null
    title?: string | null
  } | null,
  styleValue: string | null,
): string | null {
  const [fulfilled, setFulfilled] = useState<string[] | null>(null)
  const tmdbId = item?.tmdb_id ?? null
  const mediaType = item?.media_type ?? null
  const seasonNumber = item?.season_number ?? null
  const title = (item?.title ?? '').trim()

  useEffect(() => {
    setFulfilled(null)
    if (!mediaType || (tmdbId == null && !title)) return
    // Multi-season list items carry no season number; a show-wide lookup would
    // false-warn off any one fulfilled season, so skip the check for those.
    if (mediaType === 'season' && seasonNumber == null) return
    const params: FulfilledStylesQuery = { media_type: mediaType }
    if (tmdbId != null) {
      params.tmdb_id = tmdbId
      if (seasonNumber != null) params.season_number = seasonNumber
    } else {
      params.title = title
    }
    let cancelled = false
    // Small debounce so typing a custom title doesn't fire a request per key.
    const id = setTimeout(() => {
      getFulfilledRequestStyles(params)
        .then((r) => { if (!cancelled) setFulfilled(r.styles) })
        .catch(() => { /* best-effort — no warning on lookup failure */ })
    }, 350)
    return () => { cancelled = true; clearTimeout(id) }
  }, [tmdbId, mediaType, seasonNumber, title])

  if (!fulfilled || !styleValue) return null
  const label = POSTER_STYLE_OPTIONS.find((s) => s.value === styleValue)?.label ?? styleValue
  if (fulfilled.includes(label)) {
    return `This poster was already made in ${label} style. Only request it again if you need something different — and say what in the notes.`
  }
  if (fulfilled.includes('')) {
    return 'This poster may have already been made (an earlier fulfilled request doesn’t say which style). Only request it if you need something different — and say what in the notes.'
  }
  return null
}

// State seeded from — and written back to — the persisted choice, so selecting a
// style remembers it for next time. For toggles that only ever set a value.
export function usePersistedPosterStyle(): [string | null, (value: string) => void] {
  const [style, setStyle] = useState<string | null>(getStoredPosterStyle)
  const update = useCallback((value: string) => {
    setStyle(value)
    setStoredPosterStyle(value)
  }, [])
  return [style, update]
}
