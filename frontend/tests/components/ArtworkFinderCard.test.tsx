import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ArtworkFinderCard from '../../src/components/maker-tools/ArtworkFinderCard'

const getArtworkCandidates = vi.fn()

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  getArtworkCandidates: (...args: unknown[]) => getArtworkCandidates(...args),
}))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast: vi.fn() }) }))
vi.mock('../../src/hooks/useImageSources', () => ({
  useEnabledImageSources: () => ({ tvdb: true, fanart: true, apple: true }),
}))
vi.mock('../../src/hooks/useCardOverview', () => ({ useCardOverview: () => ({ overview: '', posterUrl: null }) }))
vi.mock('../../src/hooks/useAppleTvStorefront', () => ({
  useAppleTvStorefront: () => ({ storefront: '143441', iso: 'US', sold_in: [], ensure: vi.fn() }),
}))
vi.mock('../../src/hooks/useIdarrDrop', () => ({
  useIdarrDrop: () => ({ enabled: false, dragOver: false, state: 'idle', targetLabel: '', handlers: {} }),
}))
vi.mock('../../src/components/maker-tools/ServiceLinks', () => ({ default: () => null }))
vi.mock('../../src/components/maker-tools/ReminderToggle', () => ({ default: () => null }))
vi.mock('../../src/components/maker-tools/EpisodeCardsSection', () => ({
  default: ({ source, onPreview }: { source: string; onPreview?: (still: unknown) => void }) => (
    <>
      <div data-testid="episode-cards">{source}</div>
      <button type="button" onClick={() => onPreview?.({ source: 'tmdb', ref: '/still.jpg', filename: 'still.jpg' })}>preview a still</button>
    </>
  ),
}))

const empty = { logos: [], backgrounds: [], squareart: [], posters: [], plex_available: true }
const show = { tmdb_id: 83867, tvdb_id: 393189, imdb_id: null, media_type: 'tv', title: 'Andor', year: '2022', overview: 'x' } as never

describe('ArtworkFinderCard pictures from TMDB', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows them small in the grid, a background wider, and full size in the preview', async () => {
    getArtworkCandidates.mockResolvedValue({
      ...empty,
      logos: [{ source: 'tmdb', ref: '/logo.png', width: 800, height: 300, language: 'en' }],
      backgrounds: [{ source: 'tmdb', ref: '/bg.jpg', width: 3840, height: 2160, language: null }],
    })
    const user = userEvent.setup()
    const { container } = render(<ArtworkFinderCard item={show} syncTargetIndex={0} scopeLabel="My Artwork" />)

    await user.click(screen.getByRole('button', { name: /Find artwork/ }))
    await waitFor(() => expect(container.querySelectorAll('img.tmdb-gallery-thumb')).toHaveLength(2))
    const thumbs = [...container.querySelectorAll('img.tmdb-gallery-thumb')].map((img) => img.getAttribute('src'))
    expect(thumbs.sort()).toEqual(['https://image.tmdb.org/t/p/w300/logo.png', 'https://image.tmdb.org/t/p/w780/bg.jpg'])

    await user.click(container.querySelector('img[src$="/bg.jpg"]')!.closest('button')!)
    expect(document.querySelector('.tmdb-lightbox-overlay img')?.getAttribute('src')).toBe('https://image.tmdb.org/t/p/original/bg.jpg')
  })

  it('previews an episode still at full size', async () => {
    getArtworkCandidates.mockResolvedValue(empty)
    const user = userEvent.setup()
    render(<ArtworkFinderCard item={show} syncTargetIndex={0} scopeLabel="My Artwork" />)

    await user.click(screen.getByRole('button', { name: /Find artwork/ }))
    await user.click(await screen.findByRole('button', { name: 'preview a still' }))
    expect(document.querySelector('.tmdb-lightbox-overlay img')?.getAttribute('src')).toBe('https://image.tmdb.org/t/p/original/still.jpg')
  })
})

describe('ArtworkFinderCard episode cards', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('offers episode cards on the TMDB and TheTVDB tabs only', async () => {
    getArtworkCandidates.mockResolvedValue(empty)
    const user = userEvent.setup()
    render(<ArtworkFinderCard item={show} syncTargetIndex={0} scopeLabel="My Artwork" />)

    await user.click(screen.getByRole('button', { name: /Find artwork/ }))
    expect((await screen.findByTestId('episode-cards')).textContent).toBe('tmdb')

    await user.click(screen.getByRole('button', { name: 'Browse TheTVDB artwork' }))
    await waitFor(() => expect(screen.getByTestId('episode-cards').textContent).toBe('tvdb'))

    await user.click(screen.getByRole('button', { name: 'Browse fanart.tv artwork' }))
    await waitFor(() => expect(screen.queryByTestId('episode-cards')).toBeNull())

    await user.click(screen.getByRole('button', { name: 'Browse Apple TV artwork' }))
    await waitFor(() => expect(getArtworkCandidates).toHaveBeenCalledTimes(4))
    expect(screen.queryByTestId('episode-cards')).toBeNull()
  })

  it('offers none for a movie', async () => {
    getArtworkCandidates.mockResolvedValue(empty)
    const user = userEvent.setup()
    render(<ArtworkFinderCard item={{ ...(show as object), media_type: 'movie' } as never} syncTargetIndex={0} scopeLabel="My Artwork" />)

    await user.click(screen.getByRole('button', { name: /Find artwork/ }))
    await waitFor(() => expect(getArtworkCandidates).toHaveBeenCalled())
    await screen.findByRole('button', { name: /Hide/ })
    expect(screen.queryByTestId('episode-cards')).toBeNull()
  })
})
