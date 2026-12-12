import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import IDarr from '../../src/pages/IDarr'
import {
  getMakerIdarrCacheStats, getMakerIdarrConfig, getMakerIdarrIgnoredTitles, getMakerIdarrLastRun,
  getMakerIdarrPendingCandidates, getMakerIdarrPendingMatches,
} from '../../src/api/client'

vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => vi.fn(),
}))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast: vi.fn() }) }))
vi.mock('../../src/contexts/AppEventsContext', () => ({
  useAppEvents: () => ({ jobs: [], refreshIdarrPendingCount: vi.fn() }),
}))
vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  getMakerIdarrConfig: vi.fn(),
  getMakerIdarrLastRun: vi.fn(),
  getMakerIdarrPendingMatches: vi.fn(),
  getMakerIdarrCacheStats: vi.fn(),
  getMakerIdarrIgnoredTitles: vi.fn(),
  getMakerIdarrPendingCandidates: vi.fn(),
}))

const pending = { asset_key: 'movie|heat|1995', title: 'Heat', year: 1995, type: 'movie' }
const candidates = [
  { tmdb_id: 949, media_type: 'movie', title: 'Heat', year: 1995 },
  { tmdb_id: 1399, media_type: 'show', title: 'Heat', year: 1995 },
  { tmdb_id: 8091, media_type: 'collection', title: 'Heat Collection', year: null },
]

// jsdom has no scrolling; the resolver scrolls to its top when it opens.
Element.prototype.scrollTo = vi.fn() as never

const openResolver = async (found: unknown[]) => {
  vi.mocked(getMakerIdarrConfig).mockResolvedValue({ sync_targets: [{ label: 'Drive 1', source_dir: '/data/idarr', personal_drive_id: 'd1' }] } as never)
  vi.mocked(getMakerIdarrLastRun).mockResolvedValue({} as never)
  vi.mocked(getMakerIdarrPendingMatches).mockResolvedValue({ items: [pending], total: 1 } as never)
  vi.mocked(getMakerIdarrCacheStats).mockResolvedValue({ total: 0, matched: 0, unmatched: 0, never_checked: 0 } as never)
  vi.mocked(getMakerIdarrIgnoredTitles).mockResolvedValue({ items: [] } as never)
  vi.mocked(getMakerIdarrPendingCandidates).mockResolvedValue({ candidates: found, resolution_history: [] } as never)
  const user = userEvent.setup()
  render(<IDarr />)

  const open = await screen.findByRole('button', { name: 'Open First' })
  await waitFor(() => expect((open as HTMLButtonElement).disabled).toBe(false))
  await user.click(open)
}

describe('the IDarr resolver', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it("links a pending title with no candidates to TMDB's own searches", async () => {
    await openResolver([])

    // TMDB's own search takes the year as "y:1995".
    expect((await screen.findByTitle('Search TMDB Movies')).getAttribute('href')).toBe('https://www.themoviedb.org/search/movie?query=Heat%20y%3A1995')
    expect(screen.getByTitle('Search TMDB Shows').getAttribute('href')).toBe('https://www.themoviedb.org/search/tv?query=Heat%20y%3A1995')
    expect(screen.getByTitle('Search TMDB Collections').getAttribute('href')).toBe('https://www.themoviedb.org/search/collection?query=Heat%20y%3A1995')
  })

  it('links each candidate to its page on TMDB under the kind TMDB has it as', async () => {
    await openResolver(candidates)

    await waitFor(() => expect(document.querySelectorAll('a.resolver-candidate-tmdb-link')).toHaveLength(3))
    const pages = [...document.querySelectorAll('a.resolver-candidate-tmdb-link')].map((link) => link.getAttribute('href'))
    expect(pages).toEqual([
      'https://www.themoviedb.org/movie/949',
      'https://www.themoviedb.org/tv/1399',
      'https://www.themoviedb.org/collection/8091',
    ])
  })
})
