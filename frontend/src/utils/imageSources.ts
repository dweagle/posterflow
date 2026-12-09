import type { EpisodeStillSource, ImageSource } from '../api/makerTools'
import tmdbIcon from '../assets/service-icons/tmdb.png'
import tvdbIcon from '../assets/service-icons/tvdb.png'
import fanartIcon from '../assets/service-icons/fanart.png'
import appleTvIcon from '../assets/service-icons/appletv.png'

// Every image source a gallery can browse, in tab order
export const SOURCE_LABEL: Record<ImageSource, string> = { tmdb: 'TMDB', tvdb: 'TheTVDB', fanart: 'fanart.tv', apple: 'Apple TV' }
export const SOURCE_ICON: Record<ImageSource, string> = { tmdb: tmdbIcon, tvdb: tvdbIcon, fanart: fanartIcon, apple: appleTvIcon }
export const IMAGE_SOURCES = Object.keys(SOURCE_LABEL) as ImageSource[]

// The sources that carry a still per episode
export const EPISODE_STILL_SOURCES: readonly EpisodeStillSource[] = ['tmdb', 'tvdb']
export const carriesEpisodeStills = (source: ImageSource): source is EpisodeStillSource =>
  (EPISODE_STILL_SOURCES as readonly ImageSource[]).includes(source)

// Fails the type check wherever a source is added but not handled
export function unhandledSource(source: never): never {
  throw new Error(`Unhandled image source: ${String(source)}`)
}
