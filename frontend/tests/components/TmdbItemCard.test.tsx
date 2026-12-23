import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import TmdbItemCard, { EMPTY_PSD_CONFIG } from '../../src/components/maker-tools/TmdbItemCard'
import { exportToPsd, getAppleImages, getSeasonImages, getTmdbImages, getTmdbOverview, getTvDetails, getTvdbImages } from '../../src/api/client'
import type { TmdbImagesResponse } from '../../src/api/makerTools'
import { resetHiddenPosterStylesCache, setHiddenPosterStylesCache } from '../../src/hooks/useHiddenPosterStyles'

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  getTmdbOverview: vi.fn(),
  getTvDetails: vi.fn(),
  getSettings: vi.fn(),
  getTmdbImages: vi.fn(),
  getSeasonImages: vi.fn(),
  getTvdbImages: vi.fn(),
  getFanartImages: vi.fn(),
  getAppleImages: vi.fn(),
  getKeptGeminiImages: vi.fn(async () => []),
  exportToPsd: vi.fn(),
}))
vi.mock('../../src/components/Toast', () => ({ useToast: () => ({ showToast: vi.fn() }) }))
vi.mock('../../src/components/PosterDriveSearchModal', () => ({ default: () => null }))
vi.mock('../../src/components/maker-tools/SquareCropModal', () => ({ default: () => null }))
vi.mock('../../src/components/maker-tools/ServiceLinks', () => ({ default: () => null }))

const mockedOverview = vi.mocked(getTmdbOverview)
const mockedTvDetails = vi.mocked(getTvDetails)

const item = (overrides: Record<string, unknown> = {}) => ({
  tmdb_id: 153312,
  media_type: 'tv' as const,
  title: 'Tulsa King',
  year: '2022',
  overview: '',
  poster_url: '',
  homepage: '',
  imdb_id: null,
  tvdb_id: null,
  ...overrides,
})

const mount = (overrides: Record<string, unknown> = {}, props: { hideOverview?: boolean } = {}) =>
  render(<TmdbItemCard item={item(overrides)} psdConfig={EMPTY_PSD_CONFIG} hideTitle {...props} />)

describe('TmdbItemCard description with hideTitle', () => {
  beforeEach(() => {
    mockedOverview.mockReset()
    mockedTvDetails.mockReset()
    mockedTvDetails.mockResolvedValue({ season_count: 0, seasons: [], series_type: null, season_source: 'tmdb', tmdb_found: true, tmdb_seasons: [], tvdb_seasons: [] })
  })
  afterEach(() => { cleanup() })

  it('shows a lazily fetched description when the item carried none', async () => {
    mockedOverview.mockResolvedValue({ overview: 'A fetched synopsis.', poster_url: null, original_language: 'en', anime: false })
    const { container } = mount()

    expect(await screen.findByText('A fetched synopsis.')).toBeTruthy()
    expect(container.querySelector('.tmdb-result-title')).toBeNull()
    expect(mockedOverview).toHaveBeenCalledWith(153312, 'tv')
  })

  it('shows the item description directly without fetching', () => {
    mount({ overview: 'Carried synopsis.' })

    expect(screen.getByText('Carried synopsis.')).toBeTruthy()
    expect(mockedOverview).not.toHaveBeenCalled()
  })

  it('omits the info column entirely when nothing can describe the item', () => {
    const { container } = mount({ tmdb_id: 0 })

    expect(container.querySelector('.tmdb-result-info')).toBeNull()
    expect(mockedOverview).not.toHaveBeenCalled()
  })

  it('hideOverview keeps the column out and skips the lookup even with an id and text', () => {
    const { container } = mount({ overview: 'Carried synopsis.' }, { hideOverview: true })

    expect(container.querySelector('.tmdb-result-info')).toBeNull()
    expect(screen.queryByText('Carried synopsis.')).toBeNull()
    expect(mockedOverview).not.toHaveBeenCalled()
  })
})

// ---------------------------------------------------------------------------
// Image gallery availability — keyed by whichever ids the item carries
// ---------------------------------------------------------------------------

const mockedTmdbImages = vi.mocked(getTmdbImages)
const mockedTvdbImages = vi.mocked(getTvdbImages)
const mockedAppleImages = vi.mocked(getAppleImages)
const noImages = { posters: [], backdrops: [], logos: [], season_posters: null }
const tvdbPoster = {
  posters: [{ file_path: '/tvdb/p1.jpg', width: 680, height: 1000, language: 'en', vote_average: 0, url_thumb: 'https://x/t.jpg', url_full: 'https://x/f.jpg', origin: null }],
  backdrops: [],
  logos: [],
  season_posters: null,
}
const withSources = { ...EMPTY_PSD_CONFIG, tvdbEnabled: true }

describe('TmdbItemCard gallery sources', () => {
  beforeEach(() => {
    mockedOverview.mockReset()
    mockedTvDetails.mockReset()
    mockedTmdbImages.mockReset()
    mockedTvdbImages.mockReset()
    mockedAppleImages.mockReset()
    mockedTvDetails.mockResolvedValue({ season_count: 0, seasons: [], series_type: null, season_source: 'tvdb', tmdb_found: true, tmdb_seasons: [], tvdb_seasons: [] })
  })
  afterEach(() => { cleanup() })

  it('offers the gallery for a TheTVDB-only show when TheTVDB is configured', async () => {
    mockedTvdbImages.mockResolvedValue(tvdbPoster)
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 0, tvdb_id: 78435, title: 'Popeye the Sailor', year: '1933' })} psdConfig={withSources} hideTitle hideOverview />,
    )

    expect(container.querySelector('.tmdb-psd-export-group--standalone')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    expect(mockedTvdbImages).toHaveBeenCalledTimes(1)
    expect(mockedTmdbImages).not.toHaveBeenCalled()
    // Seasons are looked up by the TheTVDB id alone.
    expect(mockedTvDetails).toHaveBeenCalledWith(0, 78435)
    expect(container.querySelector('.tmdb-gallery-sources')).toBeNull()   // one source → no tab row
  })

  it('browses only TMDB for a person, as photos, with no TV lookups for the show sharing its id', async () => {
    mockedTmdbImages.mockResolvedValue({
      posters: [{ file_path: '/face.jpg', width: 1000, height: 1500, language: null, vote_average: 5, url_thumb: 'https://x/t.jpg', url_full: 'https://x/f.jpg', origin: null }],
      backdrops: [],
      logos: [],
      season_posters: null,
    })
    const { container } = render(
      <TmdbItemCard
        item={item({ tmdb_id: 500, media_type: 'person', title: 'Tom Cruise', year: '' })}
        psdConfig={{ ...withSources, fanartEnabled: true, appleEnabled: true }}
        posterAvailability={[{ style: 'CL2K', seasons: [] }]}
        posterAvailabilityChecked
        hideTitle
        hideOverview
      />,
    )

    expect(screen.getByText('Person')).toBeTruthy()
    // Drive files are never attributed to a person: neither the check nor the X.
    expect(container.querySelector('.tmdb-poster-available')).toBeNull()
    expect(container.querySelector('.tmdb-poster-unavailable')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    expect(mockedTmdbImages).toHaveBeenCalledWith(500, 'person', expect.any(String))
    expect(mockedTvDetails).not.toHaveBeenCalled()
    expect(mockedTvdbImages).not.toHaveBeenCalled()
    expect(mockedAppleImages).not.toHaveBeenCalled()
    expect(container.querySelector('.tmdb-gallery-sources')).toBeNull()   // one source → no tab row
    expect(screen.getByText(/Photos/)).toBeTruthy()
  })

  it('shows the standalone export group when no source can be asked', () => {
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 0, tvdb_id: 78435 })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview />,
    )

    expect(screen.queryByRole('button', { name: /Browse images/ })).toBeNull()
    expect(container.querySelector('.tmdb-psd-export-group--standalone')).not.toBeNull()
    expect(mockedTvDetails).not.toHaveBeenCalled()
  })

  it('falls through to TheTVDB when the TMDB id is not a TV entry', async () => {
    mockedTmdbImages.mockRejectedValue(new Error('TMDB returned 404'))
    mockedTvdbImages.mockResolvedValue(tvdbPoster)
    // Fictional ids: the card caches tv-details per id pair across mounts, and the P90X2 test
    // below needs its own details response.
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 111111, tvdb_id: 222222, title: 'Dead TMDB id', year: '2011' })} psdConfig={withSources} hideTitle hideOverview />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    expect(mockedTmdbImages).toHaveBeenCalledTimes(1)
    expect(mockedTvdbImages).toHaveBeenCalledTimes(1)
    expect(container.querySelector('.tmdb-gallery-source--tvdb.active')).not.toBeNull()
    expect(container.querySelector('.tmdb-gallery-thumb')).not.toBeNull()
  })

  it('skips TMDB entirely once the details say TMDB has no entry for the show', async () => {
    // P90X2: TheTVDB's remote id is a TMDB movie, so /tv/<id> is a 404 — the details call reports it.
    mockedTvDetails.mockResolvedValue({ season_count: 3, seasons: [], series_type: null, season_source: 'tvdb', tmdb_found: false, tmdb_seasons: [], tvdb_seasons: [] })
    mockedTmdbImages.mockRejectedValue(new Error('TMDB returned 404'))
    mockedTvdbImages.mockResolvedValue(tvdbPoster)
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 498801, tvdb_id: 394871, title: 'P90X2', year: '2011' })} psdConfig={{ ...withSources, appleEnabled: true }} hideTitle hideOverview />,
    )
    await waitFor(() => expect(mockedTvDetails).toHaveBeenCalledWith(498801, 394871))

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    expect(mockedTmdbImages).not.toHaveBeenCalled()
    expect(mockedTvdbImages).toHaveBeenCalledTimes(1)
    const tabs = [...container.querySelectorAll('.tmdb-gallery-source')].map((el) => el.getAttribute('aria-label'))
    expect(tabs).toEqual(['Browse TheTVDB images', 'Browse Apple TV images'])

    // The Apple tab is asked without the dead id, so its storefront hints don't chase it either.
    mockedAppleImages.mockResolvedValue(noImages)
    fireEvent.click(screen.getByRole('button', { name: 'Browse Apple TV images' }))
    await waitFor(() => expect(mockedAppleImages).toHaveBeenCalledTimes(1))
    expect(mockedAppleImages.mock.calls[0][0]).toMatchObject({ tmdb_id: 0, title: 'P90X2' })
  })

  it('opens empty with the export buttons when every source fails', async () => {
    mockedTmdbImages.mockRejectedValue(new Error('TMDB returned 404'))
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 498801 })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    expect(screen.getByText('No images could be loaded for this title.')).toBeTruthy()
    expect(screen.getByRole('button', { name: /New Export/ })).toBeTruthy()
  })

  it('labels a collection\'s borrowed logos with the member movie they came from', async () => {
    mockedTmdbImages.mockResolvedValue({
      posters: [],
      backdrops: [],
      logos: [{ file_path: '/l1.png', width: 800, height: 300, language: 'en', vote_average: 6, url_thumb: 'https://x/l.png', url_full: 'https://x/l.png', origin: 'The Avengers' }],
      season_posters: null,
    })
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 86311, media_type: 'collection', title: 'The Avengers Collection', year: '' })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    expect(mockedTmdbImages).toHaveBeenCalledWith(86311, 'collection', 'en+textless')
    const badge = container.querySelector('.tmdb-gallery-origin-badge')
    expect(badge?.textContent).toBe('The Avengers')
    expect(badge?.getAttribute('title')).toBe('From The Avengers')
  })

  it('opens the gallery in the host\'s default language', async () => {
    mockedTmdbImages.mockResolvedValue(noImages)
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 153312, media_type: 'tv' })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview defaultGalleryLanguage="all" />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(mockedTmdbImages).toHaveBeenCalledWith(153312, 'tv', 'all'))
    const select = container.querySelector<HTMLSelectElement>('.tmdb-gallery-lang-select')
    expect(select?.value).toBe('all')
  })

  it('lights up the badges of the highlighted language', async () => {
    const poster = (file_path: string, language: string | null) =>
      ({ file_path, width: 680, height: 1000, language, vote_average: 0, url_thumb: `https://x${file_path}`, url_full: `https://x${file_path}`, origin: null })
    mockedTmdbImages.mockResolvedValue({ posters: [poster('/ko.jpg', 'ko'), poster('/en.jpg', 'en'), poster('/tl.jpg', null)], backdrops: [], logos: [], season_posters: null })
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 93405, media_type: 'tv' })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview highlightLanguage="ko" />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelectorAll('.tmdb-gallery-lang').length).toBe(3))
    const lit = container.querySelectorAll('.tmdb-gallery-lang--original')
    expect(lit.length).toBe(1)
    expect(lit[0].textContent).toBe('KO')
    expect(lit[0].getAttribute('title')).toBe('Original language')
  })

  it('only lists sources that can be asked', async () => {
    mockedTvdbImages.mockResolvedValue(noImages)
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 0, tvdb_id: 83294 })} psdConfig={{ ...withSources, appleEnabled: true }} hideTitle hideOverview />,
    )

    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))

    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    const tabs = [...container.querySelectorAll('.tmdb-gallery-source')].map((el) => el.getAttribute('aria-label'))
    expect(tabs).toEqual(['Browse TheTVDB images', 'Browse Apple TV images'])
  })
})

// ---------------------------------------------------------------------------
// Seasons tab — gated on the seasons the active source has posters for
// ---------------------------------------------------------------------------

const mockedSeasonImages = vi.mocked(getSeasonImages)
const twoSeasons = [1, 2].map((n) => ({ season_number: n, name: `Season ${n}`, episode_count: 10, air_date: '2020-01-01', poster_url: null, has_air_date: true }))

describe('TmdbItemCard seasons tab', () => {
  beforeEach(() => {
    mockedOverview.mockReset()
    mockedTvDetails.mockReset()
    mockedTmdbImages.mockReset()
    mockedSeasonImages.mockReset()
    mockedTvDetails.mockResolvedValue({ season_count: 2, seasons: twoSeasons, series_type: null, season_source: 'tmdb', tmdb_found: true, tmdb_seasons: twoSeasons, tvdb_seasons: [] })
    mockedSeasonImages.mockResolvedValue(noImages)
  })
  afterEach(() => { cleanup() })

  // Fresh ids per test: tv-details are cached per id across mounts.
  const open = async (tmdb_id: number) => {
    const { container } = render(<TmdbItemCard item={item({ tmdb_id })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview />)
    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))
    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    return screen.getByRole('button', { name: 'Seasons' }) as HTMLButtonElement
  }

  it('dims the Seasons tab when the source has no season posters', async () => {
    mockedTmdbImages.mockResolvedValue({ ...tvdbPoster, season_posters: [] })
    const tab = await open(333001)
    expect(tab.disabled).toBe(true)
    expect(tab.getAttribute('title')).toBe('No season posters on TMDB')
    // Every empty tab says what's missing and where; a live one carries no tip.
    const tip = (name: RegExp) => screen.getByRole('button', { name }).getAttribute('title')
    expect(tip(/^Backdrops/)).toBe('No backdrops on TMDB')
    expect(tip(/^Logos/)).toBe('No logos on TMDB')
    expect(tip(/^Posters/)).toBeNull()
  })

  it('keeps the tab live and dims only the chips without posters', async () => {
    mockedTmdbImages.mockResolvedValue({ ...tvdbPoster, season_posters: [2] })
    const tab = await open(333002)
    expect(tab.disabled).toBe(false)
    fireEvent.click(tab)
    // The auto-load skips straight to the first season that has posters.
    await waitFor(() => expect(mockedSeasonImages).toHaveBeenCalledWith(333002, 2, 'en+textless'))
    // The chips arrive together with the first season's posters, in one render.
    const s1 = await screen.findByRole('button', { name: 'S01' }) as HTMLButtonElement
    expect(s1.disabled).toBe(true)
    expect(s1.getAttribute('title')).toBe('No TMDB posters for this season')
    await waitFor(() => expect((screen.getByRole('button', { name: 'S02' }) as HTMLButtonElement).disabled).toBe(false))
  })

  it('stays clickable when the server cannot say', async () => {
    mockedTmdbImages.mockResolvedValue(tvdbPoster)
    const tab = await open(333003)
    expect(tab.disabled).toBe(false)
    fireEvent.click(tab)
    await waitFor(() => expect(mockedSeasonImages).toHaveBeenCalledWith(333003, 1, 'en+textless'))
    expect((await screen.findByRole('button', { name: 'S02' }) as HTMLButtonElement).disabled).toBe(false)
  })

  // A season fetch the test resolves when it wants to.
  const deferred = () => {
    let resolve!: (v: TmdbImagesResponse) => void
    const promise = new Promise<TmdbImagesResponse>((r) => { resolve = r })
    return { promise, resolve }
  }
  const seasonPosters = (n: number): TmdbImagesResponse => ({ posters: [{ ...tvdbPoster.posters[0], file_path: `/tmdb/s${n}.jpg` }], backdrops: [], logos: [], season_posters: null })

  it('keeps the posters grid in view until the first season has loaded', async () => {
    mockedTmdbImages.mockResolvedValue(tvdbPoster)
    const d = deferred()
    mockedSeasonImages.mockReturnValue(d.promise)
    const tab = await open(333006)
    fireEvent.click(tab)
    await waitFor(() => expect(mockedSeasonImages).toHaveBeenCalledWith(333006, 1, 'en+textless'))
    // Still the posters tab and grid, the Seasons tab pulsing: no chips, no loading line.
    await waitFor(() => expect(tab.className).toContain('tmdb-gallery-tab--pending'))
    expect(tab.className).not.toContain('active')
    expect(screen.queryByRole('button', { name: 'S01' })).toBeNull()
    expect(screen.queryByText('Loading posters…')).toBeNull()
    expect(document.querySelector('.tmdb-gallery-grid--posters')).not.toBeNull()
    d.resolve(seasonPosters(1))
    const s1 = await screen.findByRole('button', { name: 'S01' })
    expect(s1.className).toContain('active')
    expect(tab.className).toContain('active')
    expect(tab.className).not.toContain('tmdb-gallery-tab--pending')
  })

  it('keeps the current season in view until the next one has loaded', async () => {
    mockedTmdbImages.mockResolvedValue(tvdbPoster)
    mockedSeasonImages.mockResolvedValueOnce(seasonPosters(1))
    const tab = await open(333007)
    fireEvent.click(tab)
    const s1 = await screen.findByRole('button', { name: 'S01' })
    await waitFor(() => expect(s1.className).toContain('active'))
    const d = deferred()
    mockedSeasonImages.mockReturnValueOnce(d.promise)
    const s2 = screen.getByRole('button', { name: 'S02' }) as HTMLButtonElement
    fireEvent.click(s2)
    await waitFor(() => expect(mockedSeasonImages).toHaveBeenCalledWith(333007, 2, 'en+textless'))
    // S01 stays selected with its grid up; S02 pulses until its posters land.
    await waitFor(() => expect(s2.className).toContain('tmdb-season-chip--pending'))
    expect(s2.disabled).toBe(true)
    expect(s1.className).toContain('active')
    expect(screen.queryByText('Loading posters…')).toBeNull()
    expect(document.querySelector('.tmdb-season-picker .tmdb-gallery-grid')).not.toBeNull()
    d.resolve(seasonPosters(2))
    await waitFor(() => expect(s2.className).toContain('active'))
    expect(s1.className).not.toContain('active')
    expect(s2.disabled).toBe(false)
  })

  it('pads the panel so a shorter season cannot drag the chips up the page', async () => {
    mockedTmdbImages.mockResolvedValue(tvdbPoster)
    mockedSeasonImages.mockResolvedValueOnce(seasonPosters(1))
    const tab = await open(333008)
    fireEvent.click(tab)
    const s1 = await screen.findByRole('button', { name: 'S01' })
    await waitFor(() => expect(s1.className).toContain('active'))
    const panel = document.querySelector('.tmdb-gallery-panel') as HTMLElement
    // jsdom lays nothing out, so stand in for the page scroller: an 800px viewport scrolled to
    // 579px over content measuring 1777px with S01 up and 1119px once S02 replaces it, the
    // panel's padding counted in, and the scroll position clamped the way a browser would.
    const scroller = (document.scrollingElement ?? document.documentElement) as HTMLElement
    const content = () => (document.querySelector('.tmdb-season-chip.active')?.textContent === 'S02' ? 1119 : 1777) + (parseFloat(panel.style.minHeight) || 0)
    let scrollTop = 579
    Object.defineProperty(scroller, 'clientHeight', { configurable: true, get: () => 800 })
    Object.defineProperty(scroller, 'scrollHeight', { configurable: true, get: content })
    Object.defineProperty(scroller, 'scrollTop', { configurable: true, get: () => Math.min(scrollTop, content() - 800), set: (v: number) => { scrollTop = v } })
    try {
      const d = deferred()
      mockedSeasonImages.mockReturnValueOnce(d.promise)
      fireEvent.click(screen.getByRole('button', { name: 'S02' }))
      d.resolve(seasonPosters(2))
      await waitFor(() => expect(screen.getByRole('button', { name: 'S02' }).className).toContain('active'))
      expect(panel.style.minHeight).toBe('260px')   // 579 + 800 - 1119
      expect(scroller.scrollTop).toBe(579)
    } finally {
      for (const k of ['clientHeight', 'scrollHeight', 'scrollTop']) delete (scroller as unknown as Record<string, unknown>)[k]
    }
  })

  it('dims the tab once the details say the show has no seasons', async () => {
    mockedTvDetails.mockResolvedValue({ season_count: 0, seasons: [], series_type: null, season_source: 'tmdb', tmdb_found: true, tmdb_seasons: [], tvdb_seasons: [] })
    mockedTmdbImages.mockResolvedValue(tvdbPoster)
    const tab = await open(333004)
    await waitFor(() => expect(tab.disabled).toBe(true))
  })

  it('dims the tab when a source has nothing at all for the title and could not say which seasons it covers', async () => {
    mockedTmdbImages.mockResolvedValue(tvdbPoster)
    mockedAppleImages.mockReset()
    mockedAppleImages.mockResolvedValue(noImages)
    const { container } = render(<TmdbItemCard item={item({ tmdb_id: 333005 })} psdConfig={{ ...EMPTY_PSD_CONFIG, appleEnabled: true }} hideTitle hideOverview />)
    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))
    await waitFor(() => expect(container.querySelector('.tmdb-gallery-panel')).not.toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Browse Apple TV images' }))
    await waitFor(() => expect(screen.getByText('No Apple TV artwork for this title.')).toBeTruthy())
    const tab = screen.getByRole('button', { name: 'Seasons' }) as HTMLButtonElement
    expect(tab.disabled).toBe(true)
    expect(tab.getAttribute('title')).toBe('No season posters on Apple TV')
  })
})

describe('TmdbItemCard with a hidden poster style', () => {
  beforeEach(() => {
    mockedOverview.mockReset()
    mockedTvDetails.mockReset()
    mockedTvDetails.mockResolvedValue({ season_count: 0, seasons: [], series_type: null, season_source: 'tmdb', tmdb_found: true, tmdb_seasons: [], tvdb_seasons: [] })
    setHiddenPosterStylesCache(['MM2K'])
  })
  afterEach(() => {
    cleanup()
    resetHiddenPosterStylesCache()
  })

  it('drops the hidden style from the export toggle and the drive-availability tooltip', () => {
    const { container } = render(
      <TmdbItemCard
        item={item({ tmdb_id: 0, tvdb_id: 78435 })}
        psdConfig={EMPTY_PSD_CONFIG}
        posterAvailability={[{ style: 'CL2K', seasons: [1] }, { style: 'MM2K', seasons: [2] }]}
        posterAvailabilityChecked
        hideTitle
        hideOverview
      />,
    )

    expect(container.querySelector('.tmdb-poster-available')).not.toBeNull()
    const styleRows = Array.from(container.querySelectorAll('.tmdb-poster-available-style')).map((el) => el.textContent?.trim())
    expect(styleRows).toEqual(['CL2K'])
    const exportOptions = Array.from(container.querySelectorAll('.tmdb-psd-style-opt')).map((el) => el.textContent?.trim())
    expect(exportOptions).toEqual(['CL2K'])
  })

  it('shows the X when the only drive posters are in a hidden style', () => {
    const { container } = render(
      <TmdbItemCard
        item={item({ tmdb_id: 0, tvdb_id: 78435 })}
        psdConfig={EMPTY_PSD_CONFIG}
        posterAvailability={[{ style: 'MM2K', seasons: [2] }]}
        posterAvailabilityChecked
        hideTitle
        hideOverview
      />,
    )
    expect(container.querySelector('.tmdb-poster-available')).toBeNull()
    expect(container.querySelector('.tmdb-poster-unavailable')).not.toBeNull()
  })
})

describe('TmdbItemCard with CL2K hidden', () => {
  beforeEach(() => {
    mockedOverview.mockReset()
    mockedTvDetails.mockReset()
    mockedTvDetails.mockResolvedValue({ season_count: 0, seasons: [], series_type: null, season_source: 'tmdb', tmdb_found: true, tmdb_seasons: [], tvdb_seasons: [] })
    setHiddenPosterStylesCache(['CL2K'])
  })
  afterEach(() => {
    cleanup()
    resetHiddenPosterStylesCache()
  })

  it('exports in the remaining style instead of the CL2K default', async () => {
    const { container } = render(
      <TmdbItemCard item={item({ tmdb_id: 0, tvdb_id: 78435 })} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview />,
    )
    await waitFor(() => {
      const options = Array.from(container.querySelectorAll('.tmdb-psd-style-opt'))
      expect(options.map((el) => el.textContent?.trim())).toEqual(['MM2K'])
      expect(options[0].classList.contains('active')).toBe(true)
    })
  })
})

describe('TmdbItemCard poster tags on the tile', () => {
  const mockedExport = vi.mocked(exportToPsd)
  beforeEach(() => {
    mockedOverview.mockReset()
    mockedTvDetails.mockReset()
    mockedTmdbImages.mockReset()
    mockedSeasonImages.mockReset()
    mockedExport.mockReset()
    mockedTvDetails.mockResolvedValue({ season_count: 2, seasons: twoSeasons, series_type: null, season_source: 'tmdb', tmdb_found: true, tmdb_seasons: twoSeasons, tvdb_seasons: [] })
    mockedTmdbImages.mockResolvedValue({ ...tvdbPoster, season_posters: [1] })
  })
  afterEach(() => { cleanup() })

  const open = async (overrides: Record<string, unknown>) => {
    const { container } = render(<TmdbItemCard item={item(overrides)} psdConfig={EMPTY_PSD_CONFIG} hideTitle hideOverview />)
    fireEvent.click(screen.getByRole('button', { name: /Browse images/ }))
    await waitFor(() => expect(container.querySelector('.tmdb-thumb-actions')).not.toBeNull())
    return container
  }
  const labels = (container: HTMLElement) =>
    Array.from(container.querySelectorAll('.tmdb-thumb-actions .tmdb-psd-select-btn')).map((el) => el.textContent)
  // The tag button can read the same as a one-click tag; only the one-click tag carries a pressed state.
  const quick = (name: string) => screen.getAllByRole('button', { name }).find((el) => el.hasAttribute('aria-pressed')) as HTMLElement
  const pressed = (name: string) => quick(name).getAttribute('aria-pressed')

  it('tags a movie poster as main from M, and clears it on a second click', async () => {
    const container = await open({ tmdb_id: 444001, media_type: 'movie' })
    expect(labels(container)).toEqual(['M'])

    fireEvent.click(quick('M'))
    expect(pressed('M')).toBe('true')
    expect(container.querySelector('.tmdb-psd-tag-btn')?.textContent).toBe('M')

    fireEvent.click(quick('M'))
    expect(pressed('M')).toBe('false')
    expect(container.querySelector('.tmdb-psd-tag-btn.tagged')).toBeNull()
  })

  it('sends the tile tag with the export', async () => {
    mockedExport.mockResolvedValue({ mode: 'exists', existingFilename: 'Heat (1995).psd' })
    await open({ tmdb_id: 444002, media_type: 'movie', title: 'Heat', year: '1995' })

    fireEvent.click(quick('M'))
    fireEvent.click(screen.getByRole('button', { name: /New Export/ }))

    await waitFor(() => expect(mockedExport).toHaveBeenCalledTimes(1))
    expect(mockedExport.mock.calls[0][0]).toMatchObject({ poster_paths: ['/tvdb/p1.jpg'], poster_layer_names: ['main'] })
  })

  const showLabels = ['S', '0', 'CLS', '1', '2', '3', '4', '5', '6', '7', '8', '9', '10']
  const chip = (container: HTMLElement) => container.querySelector('.tmdb-psd-tag-btn')

  it('offers S, then 0 and CLS, then seasons 1 to 10 on a show poster, one tag at a time', async () => {
    const container = await open({ tmdb_id: 444003 })
    expect(labels(container)).toEqual(showLabels)
    expect(Array.from(container.querySelectorAll('.tmdb-thumb-actions-row')).map((row) => row.textContent)).toEqual(['S', '0CLS', '12345', '678910'])

    fireEvent.click(quick('8'))
    expect(pressed('8')).toBe('true')
    expect(chip(container)?.textContent).toBe('s8')
    expect(chip(container)?.classList.contains('tmdb-psd-tag-btn--small')).toBe(false)

    fireEvent.click(quick('S'))
    expect(pressed('S')).toBe('true')
    expect(pressed('8')).toBe('false')
    expect(chip(container)?.textContent).toBe('S')

    fireEvent.click(quick('CLS'))
    expect(pressed('CLS')).toBe('true')
    expect(chip(container)?.textContent).toBe('CLS')
    expect(chip(container)?.classList.contains('tmdb-psd-tag-btn--small')).toBe(true)

    fireEvent.click(quick('0'))
    expect(pressed('0')).toBe('true')
    expect(chip(container)?.textContent).toBe('s0')
  })

  it('names the tag beside S and keeps the trash on a tagged show poster', async () => {
    const container = await open({ tmdb_id: 444007 })
    const firstRow = () => container.querySelector('.tmdb-thumb-actions-row') as HTMLElement

    fireEvent.click(quick('3'))
    expect(Array.from(firstRow().children).map((el) => el.className)).toEqual(['tmdb-psd-select-btn tmdb-psd-select-btn--tag', 'tmdb-psd-tag-btn tagged', 'tmdb-psd-untag-btn'])
    expect(chip(container)?.textContent).toBe('s3')

    fireEvent.click(container.querySelector('.tmdb-psd-untag-btn') as HTMLElement)
    expect(pressed('3')).toBe('false')
    expect(container.querySelector('.tmdb-psd-tag-btn.tagged')).toBeNull()
    expect(container.querySelector('.tmdb-psd-untag-btn')).toBeNull()

    fireEvent.click(chip(container) as HTMLElement)
    fireEvent.click(screen.getByRole('button', { name: 'Specials' }))
    expect(pressed('0')).toBe('true')
    expect(chip(container)?.textContent).toBe('s0')
  })

  it('offers the same tags on a season poster', async () => {
    mockedSeasonImages.mockResolvedValue(tvdbPoster)
    const container = await open({ tmdb_id: 444004 })

    fireEvent.click(screen.getByRole('button', { name: 'Seasons' }))
    await waitFor(() => expect(container.querySelector('.tmdb-season-chip.active')).not.toBeNull())
    expect(labels(container)).toEqual(showLabels)
  })

  it('tags a collection poster as c from C', async () => {
    const container = await open({ tmdb_id: 444005, media_type: 'collection' })
    expect(labels(container)).toEqual(['C'])

    fireEvent.click(quick('C'))
    expect(pressed('C')).toBe('true')
    expect(container.querySelector('.tmdb-psd-tag-btn')?.textContent).toBe('C')
  })

  it('picks a logo turned white from L or as is from O, and tells the export which', async () => {
    mockedExport.mockRejectedValue(new Error('no export folder'))
    const logo = { ...tvdbPoster.posters[0], file_path: '/l1.png', width: 800, height: 300 }
    mockedTmdbImages.mockResolvedValue({ ...tvdbPoster, logos: [logo] })
    const container = await open({ tmdb_id: 444009, media_type: 'movie' })
    fireEvent.click(screen.getByRole('button', { name: /^Logos/ }))
    await waitFor(() => expect(labels(container)).toEqual(['L', 'O']))
    const exported = async () => {
      const before = mockedExport.mock.calls.length
      fireEvent.click(screen.getByRole('button', { name: /New Export/ }))
      await waitFor(() => expect(mockedExport.mock.calls.length).toBe(before + 1))
      await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: /New Export/ }).disabled).toBe(false))
      const { logo_paths, logo_as_is } = mockedExport.mock.calls[before][0]
      return { logo_paths, logo_as_is }
    }

    fireEvent.click(screen.getByRole('button', { name: 'O' }))
    expect(pressed('O')).toBe('true')
    expect(await exported()).toEqual({ logo_paths: ['/l1.png'], logo_as_is: [true] })

    fireEvent.click(screen.getByRole('button', { name: 'L' }))
    expect(pressed('O')).toBe('false')
    expect(labels(container)).toEqual(['1', 'O'])
    expect(await exported()).toEqual({ logo_paths: ['/l1.png'], logo_as_is: [false] })

    fireEvent.click(screen.getByRole('button', { name: '1' }))
    expect(await exported()).toEqual({ logo_paths: [], logo_as_is: [] })
  })

  it('keeps the plain P select on a person photo and B on a show backdrop', async () => {
    const backdrop = { ...tvdbPoster.posters[0], file_path: '/b1.jpg', width: 1920, height: 1080 }
    mockedTmdbImages.mockResolvedValue({ ...tvdbPoster, backdrops: [backdrop] })
    const person = await open({ tmdb_id: 444008, media_type: 'person' })
    expect(labels(person)).toEqual(['P'])
    cleanup()

    const show = await open({ tmdb_id: 444006 })
    fireEvent.click(screen.getByRole('button', { name: /^Backdrops/ }))
    await waitFor(() => expect(labels(show)).toEqual(['B']))
  })
})
