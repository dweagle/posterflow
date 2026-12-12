import { describe, expect, it } from 'vitest'
import { TMDB_KEY_PAGE, TMDB_SITE, tmdbImageUrl, tmdbPageUrl, tmdbSearchPageUrl } from '../../src/utils/tmdb'

describe('TMDB addresses', () => {
  it('names the site and the page a key is made on', () => {
    expect(TMDB_SITE).toBe('https://www.themoviedb.org')
    expect(TMDB_KEY_PAGE).toBe('https://www.themoviedb.org/settings/api')
  })

  it.each([
    ['movie', 27205, 'https://www.themoviedb.org/movie/27205'],
    ['tv', 1399, 'https://www.themoviedb.org/tv/1399'],
    ['collection', 8091, 'https://www.themoviedb.org/collection/8091'],
    ['person', 500, 'https://www.themoviedb.org/person/500'],
  ] as const)('gives the page of a %s', (kind, id, url) => {
    expect(tmdbPageUrl(kind, id)).toBe(url)
  })

  it('gives the search page of a kind with what was typed made safe for an address', () => {
    expect(tmdbSearchPageUrl('movie', 'Heat y:1995')).toBe('https://www.themoviedb.org/search/movie?query=Heat%20y%3A1995')
    expect(tmdbSearchPageUrl('tv', 'Law & Order')).toBe('https://www.themoviedb.org/search/tv?query=Law%20%26%20Order')
    expect(tmdbSearchPageUrl('collection', 'Alien')).toBe('https://www.themoviedb.org/search/collection?query=Alien')
  })

  it('gives an image at full size unless a size is named', () => {
    expect(tmdbImageUrl('/abc.jpg')).toBe('https://image.tmdb.org/t/p/original/abc.jpg')
    expect(tmdbImageUrl('/abc.jpg', 'w300')).toBe('https://image.tmdb.org/t/p/w300/abc.jpg')
  })
})
