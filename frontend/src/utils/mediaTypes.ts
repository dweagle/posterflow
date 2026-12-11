// The kinds of title on a media server. A backend test keeps this equal to the backend list.
export const TITLE_TYPES = ['movie', 'show', 'collection'] as const
export type TitleType = (typeof TITLE_TYPES)[number]
// The two a library can be, which Radarr and Sonarr hold
export type LibraryType = Exclude<TitleType, 'collection'>
// The groups a run sorts titles into. The same test keeps it equal to the backend list.
export type MediaGroup = 'movies' | 'shows' | 'collections'
// The same kinds under TMDB's names, kept equal to the backend list too
export const TMDB_TYPES = ['movie', 'tv', 'collection'] as const
export type TmdbType = (typeof TMDB_TYPES)[number]
