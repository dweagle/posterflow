import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import EpisodeCardsSection from '../../src/components/maker-tools/EpisodeCardsSection'

const getTvDetails = vi.fn()
const getEpisodeStills = vi.fn()
const addEpisodeCard = vi.fn()
const showToast = vi.fn()

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  getTvDetails: (...args: unknown[]) => getTvDetails(...args),
  getEpisodeStills: (...args: unknown[]) => getEpisodeStills(...args),
  addEpisodeCard: (...args: unknown[]) => addEpisodeCard(...args),
}))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast }) }))

const item = { tmdb_id: 83867, tvdb_id: 393189, imdb_id: null, media_type: 'tv', title: 'Andor', year: '2022' } as never
const still = (episode: number, over = {}) => ({
  season: 1, episode, name: `Episode ${episode}`, air_date: null, source: 'tmdb', ref: `/s${episode}.jpg`,
  filename: `Andor (2022) - S01E0${episode}.jpg`, have: false, ...over,
})

describe('EpisodeCardsSection', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('lists a season by episode and adds one card or every missing one', async () => {
    getTvDetails.mockResolvedValue({ tmdb_seasons: [{ season_number: 0 }, { season_number: 1 }] })
    getEpisodeStills.mockResolvedValue({ season: 1, episodes: [still(1), still(2, { have: true }), still(3, { ref: '' }), still(4)] })
    addEpisodeCard.mockResolvedValue({ success: true, status: 'added', written: 'x.jpg', subfolder: 'cards', archived: false, source_dir: '/d' })
    const user = userEvent.setup()
    render(<EpisodeCardsSection item={item} syncTargetIndex={2} scopeLabel="My Artwork" />)

    await user.click(screen.getByRole('button', { name: /Browse by season/ }))
    expect(await screen.findByRole('button', { name: 'Specials' })).toBeTruthy()
    await user.click(screen.getByRole('button', { name: 'S01' }))
    await waitFor(() => expect(getEpisodeStills).toHaveBeenCalledWith(item, 1, 2, 'tmdb'))
    expect(await screen.findByText('Episode 1')).toBeTruthy()
    expect(screen.getByText('No still on TMDB')).toBeTruthy()
    // A tile shows TMDB's small still.
    expect(document.querySelector('img.tmdb-gallery-thumb')?.getAttribute('src')).toBe('https://image.tmdb.org/t/p/w300/s1.jpg')

    // "Add all" takes the episodes with a still and no card yet: 1 and 4.
    await user.click(screen.getByRole('button', { name: /Add all 2/ }))
    await waitFor(() => expect(addEpisodeCard).toHaveBeenCalledTimes(2))
    expect(addEpisodeCard.mock.calls.map((c) => c[0].episode)).toEqual([1, 4])
    expect(addEpisodeCard.mock.calls[0][0]).toMatchObject({ sync_target_index: 2, tmdb_id: 83867, season: 1, ref: '/s1.jpg', confirm_overwrite: false })
    await waitFor(() => expect(screen.getByRole('button', { name: /Add all 0/ })).toBeTruthy())
  })

  it('follows the TheTVDB tab for its seasons, stills and adds', async () => {
    const tvdbRef = 'https://artworks.thetvdb.com/banners/episodes/393189/one.jpg'
    getTvDetails.mockResolvedValue({ tmdb_seasons: [{ season_number: 1 }], tvdb_seasons: [{ season_number: 1 }, { season_number: 2 }] })
    getEpisodeStills.mockResolvedValue({ season: 2, episodes: [still(1, { season: 2, source: 'tvdb', ref: tvdbRef }), still(2, { season: 2, source: 'tvdb', ref: '' })] })
    addEpisodeCard.mockResolvedValue({ success: true, status: 'added', written: 'x.jpg', subfolder: 'cards', archived: false, source_dir: '/d' })
    const onPreview = vi.fn()
    const user = userEvent.setup()
    const { container } = render(<EpisodeCardsSection item={item} syncTargetIndex={2} scopeLabel="My Artwork" source="tvdb" onPreview={onPreview} />)

    await user.click(screen.getByRole('button', { name: /Browse by season/ }))
    await user.click(await screen.findByRole('button', { name: 'S02' }))
    await waitFor(() => expect(getEpisodeStills).toHaveBeenCalledWith(item, 2, 2, 'tvdb'))
    expect(await screen.findByText('No still on TheTVDB')).toBeTruthy()
    expect(container.querySelector('img.tmdb-gallery-thumb')?.getAttribute('src')).toBe(tvdbRef)

    await user.click(screen.getByTitle('Click to preview full size'))
    expect(onPreview).toHaveBeenCalledWith(expect.objectContaining({ source: 'tvdb', ref: tvdbRef }))
    // The episode with no still keeps a disabled Add, so take the first.
    await user.click(screen.getAllByRole('button', { name: /^Add$/ })[0])
    await waitFor(() => expect(addEpisodeCard).toHaveBeenCalledWith(expect.objectContaining({ source: 'tvdb', ref: tvdbRef, season: 2, episode: 1 })))
  })

  it('asks before replacing a card the scope already holds', async () => {
    getTvDetails.mockResolvedValue({ tmdb_seasons: [{ season_number: 1 }] })
    getEpisodeStills.mockResolvedValue({ season: 1, episodes: [still(2, { have: true })] })
    addEpisodeCard
      .mockResolvedValueOnce({ success: true, status: 'exists', written: 'Andor (2022) - S01E02.jpg', subfolder: 'cards', archived: false, source_dir: '/d' })
      .mockResolvedValueOnce({ success: true, status: 'added', written: 'Andor (2022) - S01E02.jpg', subfolder: 'cards', archived: true, source_dir: '/d' })
    const user = userEvent.setup()
    render(<EpisodeCardsSection item={item} syncTargetIndex={0} scopeLabel="My Artwork" />)
    await user.click(screen.getByRole('button', { name: /Browse by season/ }))
    await user.click(await screen.findByRole('button', { name: 'S01' }))

    await user.click(await screen.findByRole('button', { name: /Added/ }))
    expect(await screen.findByText('Overwrite existing card?')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: 'Overwrite' }))
    await waitFor(() => expect(addEpisodeCard).toHaveBeenLastCalledWith(expect.objectContaining({ episode: 2, confirm_overwrite: true })))
  })
})
