import type { ArtworkUnmatchedResults } from './generated/apiTypes'
import { api } from './typedApi'

// Each artwork type carries the same shape as the posters' Unmatched results (seasons zeroed), so the
// poster unmatched components can render it directly. Episode cards are counted per episode, and
// their block is absent until a detection run has checked them.
export type ArtworkUnmatchedStats = ArtworkUnmatchedResults

export type ArtworkType = 'logo' | 'background' | 'squareart'
// Every artwork scope the unmatched views can show: the per-title types plus episode cards.
export type ArtworkUnmatchedScope = ArtworkType | 'card'

export const getArtworkUnmatchedStats = async (): Promise<ArtworkUnmatchedStats> => {
  return api('GET /api/posterflow/artwork-unmatched-stats')
}
