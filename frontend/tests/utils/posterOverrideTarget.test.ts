import { describe, expect, it } from 'vitest'
import {
  libraryItemToTarget,
  overrideLabel,
  overrideMatchesTarget,
  overridePayloadFor,
  parsePosterName,
  pinnedFileBadges,
} from '../../src/utils/posterOverrideTarget'
import type { PosterOverride, PosterOverridePayload } from '../../src/api/assetManager'

// A pick as the server answers it once saved: every field there, the ones not sent left empty
const saved = (id: number, sent: PosterOverridePayload): PosterOverride => ({
  tmdb_id: null, tvdb_id: null, imdb_id: null, year: null, domain: 'poster', scope: 'slot', season: null, slot: null, file: null, ...sent, id,
})

describe('parsePosterName', () => {
  it.each([
    ['Breaking Bad (2008) {tmdb-1396} - Season 2', 'Breaking Bad (2008)', 2],
    ['Breaking Bad (2008)_Season03', 'Breaking Bad (2008)', 3],
    ['Breaking Bad (2008) - Specials', 'Breaking Bad (2008)', 0],
    ['Heat (1995) {imdb-tt0113277}.jpg', 'Heat (1995)', null],
    ['Season of the Witch (2011)', 'Season of the Witch (2011)', null],
    ['Breaking Bad (2008) {tmdb-1396} - background', 'Breaking Bad (2008)', null],
    ['Heat (1995) - Logo', 'Heat (1995)', null],
    ['Heat (1995) {tmdb-949} - squareart', 'Heat (1995)', null],
  ])('%s -> %s / season %s', (name, query, season) => {
    expect(parsePosterName(name)).toEqual({ query, season })
  })
})

describe('libraryItemToTarget', () => {
  const item = {
    media_type: 'show' as const, title: 'Breaking Bad', year: 2008, tmdb_id: 1396, tvdb_id: 81189,
    imdb_id: 'tt0903747', seasons: [0, 1], source: 'Sonarr', poster_url: null, thumb_url: null,
  }

  it('carries the ids, the chosen season and the known seasons for shows only', () => {
    expect(libraryItemToTarget(item, 1)).toEqual({
      domain: 'poster', media_type: 'show', tmdb_id: 1396, tvdb_id: 81189, imdb_id: 'tt0903747',
      title: 'Breaking Bad', year: 2008, season: 1, seasons: [0, 1],
    })
    expect(libraryItemToTarget(item, 1, 'artwork')).toMatchObject({ domain: 'artwork', season: null, seasons: undefined })
    const movie = libraryItemToTarget({ ...item, media_type: 'movie' }, 1)
    expect(movie.season).toBeNull()
    expect(movie.seasons).toBeUndefined()
  })
})

describe('overrideLabel / pinnedFileBadges', () => {
  const base = saved(1, { media_type: 'show', title: 'Breaking Bad', year: 2008, scope: 'slot', drive_id: 'cl-1' })

  it('names what an override is pinned to', () => {
    expect(overrideLabel({ ...base, season: 2 })).toBe('Breaking Bad (2008) - Season 2')
    expect(overrideLabel({ ...base, season: 0 })).toBe('Breaking Bad (2008) - Specials')
    expect(overrideLabel({ ...base, scope: 'set' })).toBe('Breaking Bad (2008) - Whole set')
    expect(overrideLabel({ ...base, domain: 'artwork', slot: 'square' })).toBe('Breaking Bad (2008) - Square')
    // A slot the app has no name for adds nothing
    expect(overrideLabel({ ...base, domain: 'artwork', slot: 'banner' })).toBe('Breaking Bad (2008)')
    expect(overrideLabel({ ...base, year: null, title: 'Jump Street', media_type: 'collection' })).toBe('Jump Street')
  })

  it('badges file picks by file and skips the excluded ids', () => {
    const badges = pinnedFileBadges([
      { ...base, id: 1, season: 2, file: '/d/a.jpg' },
      { ...base, id: 2, season: 3, file: '/d/a.jpg' },
      { ...base, id: 3, season: null, file: null },
      { ...base, id: 4, season: 1, file: '/d/b.jpg' },
    ], new Set([4]))
    expect(Object.keys(badges)).toEqual(['/d/a.jpg'])
    expect(badges['/d/a.jpg'].map((b) => b.text)).toEqual([
      'Pinned · Breaking Bad (2008) - Season 2',
      'Pinned · Breaking Bad (2008) - Season 3',
    ])
  })
})

describe('overrideMatchesTarget / overridePayloadFor', () => {
  const pick = { poster_name: 'x', drive_id: 'cl-1', drive_name: 'CL', file_path: '/d/x.jpg' }

  it('round-trips a payload back onto its target and keys by tmdb id first', () => {
    const target = libraryItemToTarget({
      media_type: 'show', title: 'Breaking Bad', year: 2008, tmdb_id: 1396, tvdb_id: 81189,
      imdb_id: 'tt0903747', seasons: [1, 2], source: 'Sonarr', poster_url: null, thumb_url: null,
    }, 2)
    const payload = saved(1, overridePayloadFor(target, pick))
    expect(payload).toMatchObject({ scope: 'slot', domain: 'poster', season: 2, file: '/d/x.jpg', drive_id: 'cl-1' })
    expect(overrideMatchesTarget(payload, target)).toBe(true)
    expect(overrideMatchesTarget(payload, { ...target, season: null })).toBe(false)
    expect(overrideMatchesTarget({ ...payload, tmdb_id: 999 }, target)).toBe(false)
  })

  it('maps an artwork pick to the artwork domain and the piece matching its type', () => {
    const target = libraryItemToTarget({
      media_type: 'show', title: 'Breaking Bad', year: 2008, tmdb_id: 1396, tvdb_id: null, imdb_id: null,
      seasons: [1], source: 'Sonarr', poster_url: null, thumb_url: null,
    }, 1)
    const artPick = { ...pick, artwork_type: 'squareart' as const }
    const payload = saved(3, overridePayloadFor(target, artPick))
    expect(payload).toMatchObject({ domain: 'artwork', scope: 'slot', slot: 'square', season: null, file: '/d/x.jpg' })
    expect(overrideMatchesTarget(payload, { ...target, domain: 'artwork' }, 'square')).toBe(true)
    expect(overrideMatchesTarget(payload, { ...target, domain: 'artwork' }, 'logo')).toBe(false)
    expect(overrideMatchesTarget(payload, target)).toBe(false)
  })

  it('falls back to title + year without ids', () => {
    const target = { media_type: 'movie' as const, title: 'Heat', year: 1995 }
    const payload = saved(2, overridePayloadFor(target, pick))
    expect(overrideMatchesTarget(payload, { ...target, title: 'heat ' })).toBe(true)
    expect(overrideMatchesTarget(payload, { ...target, year: 1996 })).toBe(false)
  })
})

describe('episode cards', () => {
  it('reads a card file name into its episode slot and its show', async () => {
    const { cardSlotOf, pickSlot, parsePosterName, artSlotLabel, isCardSlot } = await import('../../src/utils/posterOverrideTarget')
    expect(cardSlotOf('Andor (2022) {tvdb-393189} - S01E02.jpg')).toBe('S01E02')
    expect(cardSlotOf('Andor (2022)_s1e2')).toBe('S01E02')
    expect(cardSlotOf('Andor (2022) - S10E100')).toBe('S10E100')
    expect(cardSlotOf('Andor (2022) - logo')).toBeNull()
    const pick = { poster_name: 'Andor (2022) {tvdb-393189} - S01E02', drive_id: 'd', drive_name: 'D', file_path: '/d/cards/x.jpg', artwork_type: 'card' as const }
    expect(pickSlot(pick)).toBe('S01E02')
    expect(pickSlot({ ...pick, artwork_type: 'squareart' as const })).toBe('square')
    expect(parsePosterName('Andor (2022) {tvdb-393189} - S01E02.jpg')).toEqual({ query: 'Andor (2022)', season: null })
    expect(isCardSlot('S01E02')).toBe(true)
    expect(isCardSlot('logo')).toBe(false)
    expect(artSlotLabel('S01E02')).toBe('Card S01E02')
    expect(artSlotLabel('square')).toBe('Square')
  })

  it('labels and builds a card pin for one episode of a show', async () => {
    const { overrideLabel, overridePayloadFor, overrideMatchesTarget } = await import('../../src/utils/posterOverrideTarget')
    const target = { domain: 'artwork' as const, media_type: 'show' as const, tmdb_id: 83867, title: 'Andor', year: 2022 }
    const pick = { poster_name: 'Andor (2022) - S01E02', drive_id: 'd', drive_name: 'D', file_path: '/d/cards/Andor (2022) - S01E02.jpg', artwork_type: 'card' as const }
    const payload = overridePayloadFor(target, pick)
    expect(payload).toMatchObject({ domain: 'artwork', scope: 'slot', slot: 'S01E02', season: null, media_type: 'show', file: pick.file_path })
    expect(overrideLabel(saved(1, payload))).toBe('Andor (2022) - Card S01E02')
    expect(overrideMatchesTarget(saved(1, payload), target, 'S01E02')).toBe(true)
    expect(overrideMatchesTarget(saved(1, payload), target, 'S01E03')).toBe(false)
  })
})
