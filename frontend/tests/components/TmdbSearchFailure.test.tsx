import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import TmdbSearchFailure from '../../src/components/asset-manager/TmdbSearchFailure'
import PosterStyleTmdbSearch from '../../src/components/asset-manager/PosterStyleTmdbSearch'
import { tmdbSearchFailure } from '../../src/api/client'
import { MATCHED_BY_ID_GENERIC } from '../../src/utils/mediaServer'

const searchUnmatchedTmdb = vi.fn()

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  searchUnmatchedTmdb: (...args: unknown[]) => searchUnmatchedTmdb(...args),
}))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast: vi.fn() }) }))

const failed = (detail: unknown) => ({ response: { status: 502, data: { detail } } })

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('tmdbSearchFailure', () => {
  it("gives the backend's reason, and a plain line when it gave none", () => {
    const plain = 'The TMDB search failed. Try again.'
    expect(tmdbSearchFailure(failed('TMDB rejected the API key.'))).toBe('TMDB rejected the API key.')
    expect([failed([{ msg: 'bad field' }]), failed('  '), new Error('Network Error'), null].map(tmdbSearchFailure)).toEqual([plain, plain, plain, plain])
  })
})

describe('TmdbSearchFailure', () => {
  it('shows the reason, with Try again only when the search can be run from it', async () => {
    const onRetry = vi.fn()
    const { unmount } = render(<TmdbSearchFailure reason="TMDB could not be reached." />)
    expect(screen.getByRole('alert').textContent).toBe('TMDB could not be reached.')
    expect(screen.queryByRole('button')).toBeNull()
    unmount()

    render(<TmdbSearchFailure reason="TMDB could not be reached." onRetry={onRetry} />)
    await userEvent.setup().click(screen.getByRole('button', { name: /try again/i }))
    expect(onRetry).toHaveBeenCalledOnce()
  })
})

describe("the poster style popup's TMDB lookup", () => {
  const item = { title: 'Inception (2010)', year: 2010, type: 'movie' as const }

  it('says why a failed search failed and searches again on Try again', async () => {
    searchUnmatchedTmdb
      .mockResolvedValue({ candidates: [{ tmdb_id: 27205, tvdb_id: null, imdb_id: null, title: 'Inception', year: 2010, poster_url: null, overview: '', popularity: 1, media_type: 'movie', match_reason: 'exact' }] })
      .mockRejectedValueOnce(failed('TMDB rejected the API key.'))
    const user = userEvent.setup()
    render(<PosterStyleTmdbSearch item={item} tmdbApiKeyConfigured />)

    await user.click(screen.getByTitle('Search TMDB for this item'))
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('TMDB rejected the API key.'))
    expect(screen.queryByText(/no tmdb results found/i)).toBeNull()

    await user.click(screen.getByRole('button', { name: /try again/i }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(searchUnmatchedTmdb).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(/no tmdb results found/i)).toBeNull()
  })

  it('does not credit Radarr or Sonarr alone for a match by id: the row does not say where its id came from', async () => {
    searchUnmatchedTmdb.mockResolvedValue({ candidates: [{ tmdb_id: 27205, tvdb_id: null, imdb_id: 'tt1375666', title: 'Inception', year: 2010, poster_url: null, overview: '', popularity: 1, media_type: 'movie', match_reason: 'id_exact', auto_matched: true }] })
    const user = userEvent.setup()
    render(<PosterStyleTmdbSearch item={{ ...item, tmdb_id: 27205 }} tmdbApiKeyConfigured />)

    await user.click(screen.getByTitle('Search TMDB for this item'))
    const badge = (await screen.findByText('Matched')).closest('.tmdb-matched-badge')
    expect(badge?.getAttribute('title')).toBe(MATCHED_BY_ID_GENERIC)
  })

  it('searches again when a failed lookup is closed and opened', async () => {
    searchUnmatchedTmdb.mockRejectedValue(new Error('down'))
    const user = userEvent.setup()
    render(<PosterStyleTmdbSearch item={item} tmdbApiKeyConfigured />)

    await user.click(screen.getByTitle('Search TMDB for this item'))
    await screen.findByRole('alert')
    await user.click(screen.getByTitle('Search TMDB for this item'))
    await user.click(screen.getByTitle('Search TMDB for this item'))
    await waitFor(() => expect(searchUnmatchedTmdb).toHaveBeenCalledTimes(2))
  })
})
