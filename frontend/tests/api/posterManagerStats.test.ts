import { describe, expect, it } from 'vitest'
import { unpackCards, type FallbackItem, type PackedCards } from '../../src/api/posterManager'

const show = { title: 'Loki', year: 2021, type: 'show' as const, tmdb_id: 1, tvdb_id: 84958, imdb_id: 'tt9140554', poster_url: 'https://img/loki.jpg', available: true }

describe('unpackCards', () => {
  it('gives every card of a packed season an item of its own, as Drive Usage lists them', () => {
    const logo: FallbackItem = { ...show, season: null, slot: 'logo', file: '/drives/maker/logos/Loki (2021).png' }
    const season: PackedCards = { ...show, season: 1, folder: '/drives/maker/cards', cards: { S01E01: 'Loki (2021) - S01E01.jpg', S01E02: 'Loki (2021) - S01E02.jpg' } }
    expect(unpackCards({ 'art-a': [logo, season], 'art-b': [] })).toEqual({
      'art-a': [
        logo,   // anything but cards passes through as it is
        { ...show, season: null, slot: 'S01E01', file: '/drives/maker/cards/Loki (2021) - S01E01.jpg' },
        { ...show, season: null, slot: 'S01E02', file: '/drives/maker/cards/Loki (2021) - S01E02.jpg' },
      ],
      'art-b': [],
    })
  })

  it('joins a Windows folder with its own separator, and takes a missing list as empty', () => {
    const season: PackedCards = { ...show, season: 2, folder: 'C:\\drives\\maker\\cards', cards: { S02E05: 'Loki (2021) - S02E05.jpg' } }
    expect(unpackCards({ d: [season] }).d[0].file).toBe('C:\\drives\\maker\\cards\\Loki (2021) - S02E05.jpg')
    expect(unpackCards(undefined)).toEqual({})
  })
})
