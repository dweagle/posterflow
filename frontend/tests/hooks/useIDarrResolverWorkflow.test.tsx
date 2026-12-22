import { describe, expect, it, vi } from 'vitest'
import type { MakerIdarrPendingItem } from '../../src/api/client'

vi.mock('../../src/api/client', () => ({
  getMakerIdarrPendingCandidates: vi.fn().mockResolvedValue({ candidates: [], resolution_history: [] }),
  getApiErrorMessage: (_e: unknown, fallback: string) => fallback,
}))

import { useIDarrResolverWorkflow } from '../../src/hooks/useIDarrResolverWorkflow'

// A pending title as the list answers it, with the ids its files carry and the kind they are
const item = (ids: Partial<MakerIdarrPendingItem['suggested_ids']>, filesType: MakerIdarrPendingItem['files_type']): MakerIdarrPendingItem => ({
  asset_key: 'pending::looneytunes::1929', title: 'Looney Tunes', year: 1929, type: 'pending', created_at: null, updated_at: null,
  suggested_ids: { tmdb_id: null, tvdb_id: null, imdb_id: null, ...ids },
  cache_context: { matched: false, last_checked_at: null, candidate_refreshed_at: null },
  preview_url: null, source_filenames: null, files_type: filesType, asset_subtype: null, pending_status: null,
  conflict_files: null, conflict_file_tracked: null, conflict_target_name: null, conflict_file_previews: null,
  pending_entry: { add_tmdb_url_here: '', google_search: '', files: '' }, pending_reason: null, candidates: [], resolution_history: [],
  history: { unmatched_run_count: 1, last_unmatched_at: null },
})

async function open(ids: Partial<MakerIdarrPendingItem['suggested_ids']>, filesType: MakerIdarrPendingItem['files_type'] = null) {
  const set = {
    setResolverItem: vi.fn(), setResolverTmdbId: vi.fn(), setResolverTmdbType: vi.fn(), setResolverTvdbId: vi.fn(),
    setResolverImdbId: vi.fn(), setResolverCandidates: vi.fn(), setResolverCandidatesLoading: vi.fn(),
    setResolverHistory: vi.fn(), setResolverManualSearch: vi.fn(), setManualSectionOpen: vi.fn(),
  }
  // The hook keeps no state of its own, so it can be called as a plain function.
  await useIDarrResolverWorkflow({ selectedSyncTargetIndex: 0, showToast: vi.fn(), ...set }).openResolver(item(ids, filesType))
  return set
}

describe('opening a pending title in the resolve popup', () => {
  it('fills in the ids its files have and opens the manual section, so what Resolve saves is on screen', async () => {
    const set = await open({ tmdb_id: null, tvdb_id: 72514, imdb_id: 'tt0046587' })

    expect(set.setResolverTvdbId).toHaveBeenCalledWith('72514')
    expect(set.setResolverImdbId).toHaveBeenCalledWith('tt0046587')
    expect(set.setManualSectionOpen).toHaveBeenCalledWith(true)
  })

  it('opens it for an IMDb id alone too', async () => {
    expect((await open({ imdb_id: 'tt6878760' })).setManualSectionOpen).toHaveBeenCalledWith(true)
  })

  it("picks TV Show for a title whose files are a show's, so a manual search leaves movies out", async () => {
    expect((await open({ tvdb_id: 72514 }, 'show')).setResolverTmdbType).toHaveBeenCalledWith('show')
  })

  it('picks no type for a movie, which the run only guessed, or when the type is not known', async () => {
    expect((await open({ imdb_id: 'tt0064494' }, 'movie')).setResolverTmdbType).toHaveBeenCalledWith('')
    expect((await open({ imdb_id: 'tt0064494' })).setResolverTmdbType).toHaveBeenCalledWith('')
  })

  it('leaves the manual section closed for a title with no ids', async () => {
    const set = await open({ tmdb_id: null, tvdb_id: null, imdb_id: null })

    expect(set.setResolverTvdbId).toHaveBeenCalledWith('')
    expect(set.setManualSectionOpen).toHaveBeenCalledWith(false)
  })
})
