import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import UnmatchedMakerTab from '../../src/components/maker-tools/UnmatchedMakerTab'
import { ArtworkUnmatchedCard } from '../../src/components/maker-tools/ArtworkUnmatchedMakerPanel'
import { tmdbCandidateType } from '../../src/api/client'

const searchUnmatchedTmdb = vi.fn()
const showToast = vi.fn()

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  searchUnmatchedTmdb: (...args: unknown[]) => searchUnmatchedTmdb(...args),
  checkTmdbPosterAvailability: () => Promise.resolve({}),
}))
vi.mock('react-router-dom', () => ({ useNavigate: () => vi.fn() }))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast: (...args: unknown[]) => showToast(...args) }) }))
vi.mock('../../src/components/maker-tools/IdarrScopePicker', () => ({ default: () => null }))
vi.mock('../../src/components/maker-tools/useArtworkScopes', () => ({
  useArtworkScopes: () => ({ scopes: [], selectedValue: '', selected: null, onSelectScope: vi.fn(), scopesLoaded: true }),
}))
// Each card shows the title it was handed, which is what a pick decides
vi.mock('../../src/components/maker-tools/TmdbItemCard', () => ({
  default: ({ item }: { item: object }) => <div data-testid="card">{JSON.stringify(item)}</div>,
}))
vi.mock('../../src/components/maker-tools/ArtworkFinderCard', () => ({
  default: ({ item }: { item: object }) => <div data-testid="card">{JSON.stringify(item)}</div>,
}))

const SHOW = { tmdb_id: 1399, media_type: 'show', title: 'Game of Thrones', year: 2011, imdb_id: 'tt0944947', tvdb_id: 121361 }
const MOVIE = { tmdb_id: 27205, media_type: 'movie', title: 'Inception', year: 2010, imdb_id: 'tt1375666', tvdb_id: null }
// A show TMDB does not have, found on TheTVDB
const TVDB_ONLY = { tmdb_id: null, media_type: 'show', title: 'Only On TheTVDB', year: 2001, imdb_id: null, tvdb_id: 555, source: 'tvdb' }

// The library's kind of the title, the candidate picked for it -> the kind, number and page of the card
const PICKS = [
  { name: 'a show picked for a movie', library: 'movie', candidate: SHOW, card: ['tv', 1399, 'https://www.themoviedb.org/tv/1399'] },
  { name: 'a movie picked for a show', library: 'show', candidate: MOVIE, card: ['movie', 27205, 'https://www.themoviedb.org/movie/27205'] },
  { name: 'a movie picked for a movie', library: 'movie', candidate: MOVIE, card: ['movie', 27205, 'https://www.themoviedb.org/movie/27205'] },
  { name: 'a show picked for a show', library: 'show', candidate: SHOW, card: ['tv', 1399, 'https://www.themoviedb.org/tv/1399'] },
  { name: 'a show only TheTVDB has', library: 'show', candidate: TVDB_ONLY, card: ['tv', 0, ''] },
] as const

const candidate = (c: object) => ({ poster_url: null, overview: '', popularity: 1, match_reason: 'id_exact', ...c })

// The card of the picked title: the last one, as a title with no TMDB id keeps an export-only card until it is picked
async function pickedCard(pick: (typeof PICKS)[number]) {
  searchUnmatchedTmdb.mockResolvedValue({ candidates: [candidate(pick.candidate)] })
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: /Find on TMDB/ }))
  await user.click(await screen.findByRole('button', { name: new RegExp(pick.candidate.title) }))
  return JSON.parse(screen.getAllByTestId('card').at(-1)?.textContent ?? '{}')
}

describe('a title picked for an unmatched item', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it.each(PICKS)('makes a poster card of the kind TMDB has it as: $name', async (pick) => {
    const row = { title: 'Library Title (1999)', year: 1999, instance: 'main', imdb_id: 'tt0000001' }
    const unmatched = pick.library === 'movie'
      ? { movies: [row], shows: [], collections: [] }
      : { movies: [], shows: [{ ...row, missing_main_poster: true, missing_seasons: [] }], collections: [] }
    render(<UnmatchedMakerTab unmatchedStats={{ unmatched, last_run: '2026-12-12' } as never} psdConfig={{} as never} />)

    const card = await pickedCard(pick)

    expect([card.media_type, card.tmdb_id, card.homepage]).toEqual(pick.card)
    // The card keeps the library's own name for the title, and takes the picked title's other ids
    expect([card.title, card.year]).toEqual(['Library Title', '1999'])
    expect([card.imdb_id, card.tvdb_id]).toEqual([pick.candidate.imdb_id, pick.candidate.tvdb_id])
    expect(searchUnmatchedTmdb).toHaveBeenCalledWith(expect.objectContaining({ type: pick.library, imdb_id: 'tt0000001' }))
  })

  it.each(PICKS)('makes an artwork card of the kind TMDB has it as: $name', async (pick) => {
    const item = {
      key: 'k', title: 'Library Title', year: 1999, category: pick.library, tmdbType: pick.library,
      mediaType: pick.library === 'movie' ? 'movie' : 'tv', tmdb_id: null, tvdb_id: null, imdb_id: 'tt0000001',
      poster_url: null, missing: ['logo'],
    }
    render(<ArtworkUnmatchedCard item={item as never} syncTargetIndex={0} scopeLabel="My Artwork" />)

    const card = await pickedCard(pick)

    expect([card.media_type, card.tmdb_id, card.homepage]).toEqual(pick.card)
    expect([card.title, card.year]).toEqual(['Library Title', '1999'])
    expect([card.imdb_id, card.tvdb_id]).toEqual([pick.candidate.imdb_id, pick.candidate.tvdb_id])
  })
})

describe('a failed search for an unmatched item', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  const artworkItem = {
    key: 'k', title: 'Library Title', year: 1999, category: 'movie', tmdbType: 'movie', mediaType: 'movie',
    tmdb_id: null, tvdb_id: null, imdb_id: null, poster_url: null, missing: ['logo'],
  }
  const unmatched = { movies: [{ title: 'Library Title (1999)', year: 1999, instance: 'main' }], shows: [], collections: [] }
  const CARDS = [
    { name: 'a poster card', card: () => <UnmatchedMakerTab unmatchedStats={{ unmatched, last_run: '2026-12-12' } as never} psdConfig={{} as never} /> },
    { name: 'an artwork card', card: () => <ArtworkUnmatchedCard item={artworkItem as never} syncTargetIndex={0} scopeLabel="My Artwork" /> },
  ]

  it.each(CARDS)('says why and leaves Find on TMDB to try again: $name', async ({ card }) => {
    searchUnmatchedTmdb.mockRejectedValue({ response: { status: 502, data: { detail: 'TMDB rejected the API key.' } } })
    const user = userEvent.setup()
    render(card())

    await user.click(screen.getByRole('button', { name: /Find on TMDB/ }))

    await screen.findByRole('button', { name: /Find on TMDB/ })
    expect(showToast).toHaveBeenCalledWith('TMDB rejected the API key.', 'error')
    expect(screen.queryByText('No matches found.')).toBeNull()
  })
})

describe('tmdbCandidateType', () => {
  it("names a candidate's kind as TMDB does, and has none for a person", () => {
    const kind = (media_type: string) => tmdbCandidateType({ media_type } as never)
    expect(['movie', 'show', 'collection', 'person'].map(kind)).toEqual(['movie', 'tv', 'collection', null])
  })
})
