import { Dispatch, SetStateAction } from 'react'
import type { TitleType } from '../utils/mediaTypes'
import {
  getApiErrorMessage,
  getMakerIdarrPendingCandidates,
  MakerIdarrPendingCandidate,
  MakerIdarrPendingItem,
  MakerIdarrResolutionEvent,
} from '../api/client'

type ToastType = 'success' | 'error' | 'info'

interface UseIDarrResolverWorkflowParams {
  selectedSyncTargetIndex: number
  showToast: (message: string, type?: ToastType) => void
  setResolverItem: Dispatch<SetStateAction<MakerIdarrPendingItem | null>>
  setResolverTmdbId: Dispatch<SetStateAction<string>>
  setResolverTmdbType: Dispatch<SetStateAction<TitleType | ''>>
  setResolverTvdbId: Dispatch<SetStateAction<string>>
  setResolverImdbId: Dispatch<SetStateAction<string>>
  setResolverCandidates: Dispatch<SetStateAction<MakerIdarrPendingCandidate[]>>
  setResolverCandidatesLoading: Dispatch<SetStateAction<boolean>>
  setResolverHistory: Dispatch<SetStateAction<MakerIdarrResolutionEvent[]>>
  setResolverManualSearch: Dispatch<SetStateAction<string>>
  setManualSectionOpen: Dispatch<SetStateAction<boolean>>
}

export const useIDarrResolverWorkflow = ({
  selectedSyncTargetIndex,
  showToast,
  setResolverItem,
  setResolverTmdbId,
  setResolverTmdbType,
  setResolverTvdbId,
  setResolverImdbId,
  setResolverCandidates,
  setResolverCandidatesLoading,
  setResolverHistory,
  setResolverManualSearch,
  setManualSectionOpen,
}: UseIDarrResolverWorkflowParams) => {
  const loadResolverCandidates = async (item: MakerIdarrPendingItem) => {
    try {
      setResolverCandidatesLoading(true)
      const response = await getMakerIdarrPendingCandidates({
        asset_key: item.asset_key,
        title: item.title,
        year: item.year ?? null,
        type: item.type,
        sync_target_index: selectedSyncTargetIndex,
      })
      setResolverCandidates(response.candidates || [])
      setResolverHistory(response.resolution_history || [])
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to fetch candidate matches'), 'error')
      setResolverCandidates([])
      setResolverHistory([])
    } finally {
      setResolverCandidatesLoading(false)
    }
  }

  const openResolver = async (item: MakerIdarrPendingItem) => {
    // The manual section opens when an id is filled in, so what Resolve saves is on screen.
    setManualSectionOpen(Boolean(item.suggested_ids?.tmdb_id || item.suggested_ids?.tvdb_id || item.suggested_ids?.imdb_id))
    setResolverManualSearch('')
    setResolverItem(item)
    setResolverTmdbId(item.suggested_ids?.tmdb_id ? String(item.suggested_ids.tmdb_id) : '')
    // A show's files pick TV Show, so a manual search leaves movies out too.
    setResolverTmdbType(item.files_type === 'show' ? 'show' : '')
    setResolverTvdbId(item.suggested_ids?.tvdb_id ? String(item.suggested_ids.tvdb_id) : '')
    setResolverImdbId(item.suggested_ids?.imdb_id || '')
    setResolverCandidates(Array.isArray(item.candidates) ? item.candidates : [])
    setResolverHistory(Array.isArray(item.resolution_history) ? item.resolution_history : [])
    await loadResolverCandidates(item)
  }

  return {
    loadResolverCandidates,
    openResolver,
  }
}
