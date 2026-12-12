import type { TmdbType } from './mediaTypes'

// TMDB's own site, and where it serves images
export const TMDB_SITE = 'https://www.themoviedb.org'
const TMDB_IMAGES = 'https://image.tmdb.org/t/p'
// Where a TMDB API key is made
export const TMDB_KEY_PAGE = `${TMDB_SITE}/settings/api`

// The page of a movie, show, collection or person on TMDB's site
export const tmdbPageUrl = (kind: TmdbType | 'person', id: number): string => `${TMDB_SITE}/${kind}/${id}`

// TMDB's own search page for a kind of title
export const tmdbSearchPageUrl = (kind: TmdbType, query: string): string =>
  `${TMDB_SITE}/search/${kind}?query=${encodeURIComponent(query)}`

// Where TMDB serves an image, from the file path its API gives (it starts with a slash)
export const tmdbImageUrl = (filePath: string, size = 'original'): string => `${TMDB_IMAGES}/${size}${filePath}`
