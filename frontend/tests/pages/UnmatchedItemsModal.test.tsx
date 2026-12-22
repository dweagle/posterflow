import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import UnmatchedItemsModal, { type UnmatchedModalType } from '../../src/components/asset-manager/UnmatchedItemsModal'
import type { UnmatchedStats } from '../../src/api/client'

/**
 * The modal heading names the asset type it was opened for. One modal serves every type,
 * so poster wording must not leak into a logo/backdrop/square art view.
 */

vi.mock('../../src/components/Toast', () => ({
  useToast: () => ({ showToast: vi.fn() }),
}))

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  addUnmatchedIgnoreItem: vi.fn().mockResolvedValue({ items: [] }),
  searchUnmatchedTmdb: vi.fn(),
}))

vi.mock('../../src/hooks/useDiscordAuth', () => ({
  useDiscordAuth: () => ({ isConnected: false, token: null, login: vi.fn() }),
}))

vi.mock('../../src/hooks/useCommunityClaimStatus', () => ({
  useCommunityClaimStatus: () => ({ getStatus: () => undefined }),
}))

const posterStats = (): UnmatchedStats => ({
  summary: {
    movies: { total: 10, unmatched: 1, percent_complete: 90, released: 9, unreleased: 1 },
    shows: { total: 5, unmatched: 1, percent_complete: 80, continuing: 5, upcoming: 0 },
    seasons: { total: 8, unmatched: 1, percent_complete: 87.5 },
    collections: { total: 4, unmatched: 1, percent_complete: 75 },
    grand_total: { total: 19, unmatched: 4, percent_complete: 78.9 },
    by_library: {},
  },
  unmatched: {
    movies: [{ title: 'Inception', year: 2010, instance: 'Radarr' }],
    shows: [{ title: 'Breaking Bad', year: 2008, missing_seasons: [1], missing_main_poster: true, instance: 'Sonarr' }],
    collections: [{ title: 'Marvel Collection', year: 0, instance: 'Plex' }],
  },
  last_run: '2026-07-15T00:00:00Z',
})

// Artwork carries no seasons — the backend zeroes that dimension.
const artworkStats = (): UnmatchedStats => {
  const stats = posterStats()
  stats.summary.seasons = { total: 0, unmatched: 0, percent_complete: 100 }
  stats.unmatched.shows = [
    { title: 'Breaking Bad', year: 2008, missing_seasons: [], missing_main_poster: true, instance: 'Sonarr' },
  ]
  return stats
}

function renderModal(modalType: UnmatchedModalType, stats: UnmatchedStats, typeNoun?: string, tmdbApiKeyConfigured = false) {
  render(
    <UnmatchedItemsModal
      modalType={modalType}
      unmatchedStats={stats}
      modalDisplayLimit={50}
      tmdbApiKeyConfigured={tmdbApiKeyConfigured}
      onClose={vi.fn()}
      typeNoun={typeNoun}
      hideCommunity={Boolean(typeNoun && typeNoun !== 'Posters')}
    />,
  )
}

describe('UnmatchedItemsModal heading', () => {
  afterEach(() => {
    cleanup()
  })

  it('defaults to poster wording', () => {
    renderModal('movies', posterStats())
    expect(screen.getByText('Movies Missing Posters', { selector: 'h2' })).toBeTruthy()
  })

  it('names the artwork type for each media type', () => {
    renderModal('movies', artworkStats(), 'Logos')
    expect(screen.getByText('Movies Missing Logos', { selector: 'h2' })).toBeTruthy()

    cleanup()
    renderModal('collections', artworkStats(), 'Backdrops')
    expect(screen.getByText('Collections Missing Backdrops', { selector: 'h2' })).toBeTruthy()

    cleanup()
    renderModal('all', artworkStats(), 'Square Art')
    expect(screen.getByText('All Missing Square Art', { selector: 'h2' })).toBeTruthy()
  })

  it('keeps "Main" for posters, where season posters also exist', () => {
    renderModal('shows', posterStats())
    expect(screen.getByText('Series Missing Main Posters', { selector: 'h2' })).toBeTruthy()
  })

  it('drops "Main" for artwork, which has no season dimension', () => {
    renderModal('shows', artworkStats(), 'Logos')
    expect(screen.getByText('Series Missing Logos', { selector: 'h2' })).toBeTruthy()
    expect(screen.queryByText('Series Missing Main Logos')).toBeNull()
  })

  // 'movies' renders no season rows, so a row-derived flag would wrongly read false here.
  it('keeps "Main" on a poster series view even when the open view has no season rows', () => {
    renderModal('shows', posterStats(), 'Posters')
    expect(screen.getByText('Series Missing Main Posters', { selector: 'h2' })).toBeTruthy()
  })
})

describe('UnmatchedItemsModal needs-attention badge', () => {
  afterEach(() => {
    cleanup()
  })

  it('flags a row whose placed folder keeps it unmatched and explains it on hover', () => {
    const stats = posterStats()
    stats.unmatched.movies = [{
      title: 'Ballerina', year: 2025, instance: 'radarr-1080',
      attention: { reason: 'unfindable', folder: 'From the World of John Wick Ballerina (2025) {imdb-tt7181546}',
                   message: "A poster is placed in 'From the World of John Wick Ballerina (2025) {imdb-tt7181546}' and matches this item, but detection can't look that folder up." },
    }]
    renderModal('movies', stats)
    const badge = screen.getByText('Needs attention')
    expect(badge.getAttribute('title')).toContain('From the World of John Wick Ballerina')
  })

  it('shows no badge for a plainly missing poster', () => {
    renderModal('movies', posterStats())
    expect(screen.queryByText('Needs attention')).toBeNull()
  })
})

describe('UnmatchedItemsModal ignore button', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('adds the item to the ignore list and hides its row', async () => {
    const { addUnmatchedIgnoreItem } = await import('../../src/api/client')
    const user = userEvent.setup()
    renderModal('movies', posterStats())

    expect(screen.getByText('Inception')).toBeTruthy()
    await user.click(screen.getByTitle(/Ignore this item/))

    expect(addUnmatchedIgnoreItem).toHaveBeenCalledWith({
      media_type: 'movie',
      title: 'Inception',
      year: 2010,
      tmdb_id: null,
      tvdb_id: null,
      imdb_id: null,
    })
    await waitFor(() => expect(screen.queryByText('Inception')).toBeNull())
  })
})

describe("UnmatchedItemsModal row's TMDB lookup", () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('says why a failed search failed and searches again on Try again', async () => {
    const { searchUnmatchedTmdb } = await import('../../src/api/client')
    vi.mocked(searchUnmatchedTmdb)
      .mockRejectedValueOnce({ response: { status: 502, data: { detail: 'TMDB could not be reached.' } } })
      .mockResolvedValueOnce({ candidates: [] })
    const user = userEvent.setup()
    renderModal('movies', posterStats(), undefined, true)

    await user.click(screen.getByTitle('Search TMDB for this item'))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('TMDB could not be reached.'))
    expect(screen.queryByText(/no tmdb results found/i)).toBeNull()

    await user.click(screen.getByRole('button', { name: /try again/i }))
    await waitFor(() => expect(screen.getByText(/no tmdb results found/i)).toBeTruthy())
    expect(screen.queryByRole('alert')).toBeNull()
    expect(searchUnmatchedTmdb).toHaveBeenCalledTimes(2)
  })
})

describe('UnmatchedItemsModal match report button', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows on poster rows', () => {
    renderModal('movies', posterStats(), 'Posters')
    expect(screen.getByTitle(/Why isn't this matching/)).toBeTruthy()
  })

  it('shows on artwork rows too — the report scans the artwork drives there', () => {
    renderModal('shows', artworkStats(), 'Logos')
    expect(screen.getByTitle(/Why isn't this matching/)).toBeTruthy()
  })
})
