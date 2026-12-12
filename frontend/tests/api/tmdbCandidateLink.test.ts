import { describe, expect, it } from 'vitest'
import { tmdbCandidateLink, type TmdbCandidate } from '../../src/api/assetManager'

const candidate = (over: Partial<TmdbCandidate>) => ({ tmdb_id: 27205, tvdb_id: null, media_type: 'movie', ...over }) as TmdbCandidate

describe("a candidate's link", () => {
  it.each([
    ['movie', 'https://www.themoviedb.org/movie/27205'],
    ['show', 'https://www.themoviedb.org/tv/27205'],
    ['collection', 'https://www.themoviedb.org/collection/27205'],
    ['person', 'https://www.themoviedb.org/person/27205'],
  ] as const)('opens a %s on TMDB under the kind TMDB has it as', (media_type, url) => {
    expect(tmdbCandidateLink(candidate({ media_type }))).toEqual({ url, label: 'TMDB' })
  })

  it('opens a title only TheTVDB has on TheTVDB', () => {
    expect(tmdbCandidateLink(candidate({ media_type: 'show', tmdb_id: null, tvdb_id: 121361 })))
      .toEqual({ url: 'https://thetvdb.com/dereferrer/series/121361', label: 'TVDB' })
  })
})
