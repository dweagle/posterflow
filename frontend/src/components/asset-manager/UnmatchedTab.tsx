import { AlertCircle, List } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { PlexLibrary, PlexLibraryConfig, UnmatchedStats } from '../../api/client'
import { useCommunityClaimStatus } from '../../hooks/useCommunityClaimStatus'
import CommunityStatusBadge from './CommunityStatusBadge'
import ArrMissingBadge from './ArrMissingBadge'
import LibrarySelectGrid from './LibrarySelectGrid'
import UnmatchedHeader from './UnmatchedHeader'
import UnmatchedIgnoreList from './UnmatchedIgnoreList'
import { UnmatchedScope } from './UnmatchedTypeSelector'
import type { UnmatchedModalType } from './UnmatchedItemsModal'

type PreviewItem = { title: string; year?: number | null; tmdb_id?: number | null; tvdb_id?: number | null; available?: boolean | null; source?: string | null; instance?: string | null }

type UnmatchedTabProps = {
  unmatchedStats: UnmatchedStats | null
  hasUnsavedLibraryChanges: boolean
  hasUnsavedUnmatchedSettings: boolean
  saving: boolean
  detectingUnmatched: boolean
  libraryConfigs: PlexLibraryConfig[]
  selectedLibraries: Set<string>
  cardPreviewLimit: number
  formatPercent: (percent: number) => string
  scope: UnmatchedScope
  onScopeChange: (scope: UnmatchedScope) => void
  /** True when the shared Detection Settings view replaces the stats. */
  settingsActive: boolean
  onShowSettings: () => void
  /** Asset noun used in card labels ("Posters", "Logos", …). */
  typeNoun?: string
  onSaveSettings: () => void
  onCancelSettings: () => void
  onDetectUnmatched: () => void
  onDownloadReport: () => void
  onToggleLibrarySelection: (instanceName: string, libraryKey: PlexLibrary['key']) => void
  unmatchedIgnoreRootFoldersText: string
  unmatchedIgnoreUnmonitored: boolean
  onSetUnmatchedIgnoreRootFoldersText: (value: string) => void
  onSetUnmatchedIgnoreUnmonitored: (value: boolean) => void
  onOpenModal: (type: NonNullable<UnmatchedModalType>) => void
  /** Called when the per-item ignore list changes so the page can refresh stats. */
  onIgnoreListChanged?: () => void
}

function UnmatchedTab({
  unmatchedStats,
  hasUnsavedLibraryChanges,
  hasUnsavedUnmatchedSettings,
  saving,
  detectingUnmatched,
  libraryConfigs,
  selectedLibraries,
  cardPreviewLimit,
  formatPercent,
  scope,
  onScopeChange,
  settingsActive,
  onShowSettings,
  typeNoun = 'Posters',
  onSaveSettings,
  onCancelSettings,
  onDetectUnmatched,
  onDownloadReport,
  onToggleLibrarySelection,
  unmatchedIgnoreRootFoldersText,
  unmatchedIgnoreUnmonitored,
  onSetUnmatchedIgnoreRootFoldersText,
  onSetUnmatchedIgnoreUnmonitored,
  onOpenModal,
  onIgnoreListChanged,
}: UnmatchedTabProps) {
  const navigate = useNavigate()
  const { getStatus: getClaimStatus } = useCommunityClaimStatus()

  // Per-style "already claimed/made" checks for a preview row (color = style,
  // tooltip spells it out).
  const claimBadge = (item: PreviewItem, mediaType: string) => (
    <CommunityStatusBadge status={getClaimStatus({ tmdb_id: item.tmdb_id, tvdb_id: item.tvdb_id, media_type: mediaType, title: item.title, year: item.year })} />
  )
  // Red "M" indicator when the item is tracked in *arr but not downloaded.
  const arrBadge = (item: PreviewItem) => <ArrMissingBadge available={item.available} source={item.source} instance={item.instance} />

  const hasUnsavedChanges = hasUnsavedLibraryChanges || hasUnsavedUnmatchedSettings

  // Artwork has no season dimension (its seasons stats are zeroed), so the seasons card
  // drops out on its own and the series card reads plainly as "Series".
  const hasSeasons = Boolean(unmatchedStats?.summary?.seasons && unmatchedStats.summary.seasons.total > 0)
  const seriesHeading = hasSeasons ? `Series (Main ${typeNoun})` : 'Series'
  // Episode cards are counted per episode: their own card stands in for the series one.
  const episodes = unmatchedStats?.summary?.episodes
  const showsMissingCards = (unmatchedStats?.unmatched?.shows ?? []).filter((s) => (s.missing_episodes?.length ?? 0) > 0)
  const EPISODES_SHOWN = 8

  return (
    <>
      <UnmatchedHeader
        scope={scope}
        onScopeChange={onScopeChange}
        settingsActive={settingsActive}
        onShowSettings={onShowSettings}
        saving={saving}
        hasUnsavedChanges={hasUnsavedChanges}
        detecting={detectingUnmatched}
        hasResults={Boolean(unmatchedStats && unmatchedStats.last_run)}
        onSaveSettings={onSaveSettings}
        onCancelSettings={onCancelSettings}
        onDetect={onDetectUnmatched}
        onViewSearch={() => onOpenModal('all')}
        onDownloadReport={onDownloadReport}
      />

      {!settingsActive && (unmatchedStats && unmatchedStats.last_run ? (
        <div className="unmatched-tab-content">
          <div className="unmatched-grid">
            {unmatchedStats.summary.movies && unmatchedStats.summary.movies.total > 0 && (
              <div className="unmatched-card">
                <div className="card-header">
                  <h3>Movies</h3>
                  <span className={`badge ${unmatchedStats.summary.movies.unmatched > 0 ? 'badge-warning' : 'badge-success'}`}>
                    {unmatchedStats.summary.movies.unmatched} missing
                  </span>
                </div>
                <div className="card-stats">
                  <div className="stat-row">
                    <span>Total:</span>
                    <span>{unmatchedStats.summary.movies.total}</span>
                  </div>
                  <div className="stat-row">
                    <span>With {typeNoun}:</span>
                    <span>{unmatchedStats.summary.movies.total - unmatchedStats.summary.movies.unmatched}</span>
                  </div>
                  <div className="progress-bar">
                    <div className="progress-fill" style={{ width: `${unmatchedStats.summary.movies.percent_complete}%` }} />
                  </div>
                  <div className="progress-label">{formatPercent(unmatchedStats.summary.movies.percent_complete)}% Complete</div>
                </div>
                {unmatchedStats.unmatched.movies && unmatchedStats.unmatched.movies.length > 0 && (
                  <div className="card-list">
                    <div className="list-header">Missing {typeNoun}:</div>
                    {unmatchedStats.unmatched.movies.slice(0, cardPreviewLimit).map((item, idx: number) => (
                      <div key={idx} className="list-item">
                        <span className="list-item-main">
                          <span>{item.title}</span>
                          {item.year && <span className="item-year">({item.year})</span>}
                        </span>
                        <span className="list-item-badges">
                          {claimBadge(item, 'movie')}
                          {arrBadge(item)}
                          {item.instance && <span className="item-instance" title={item.instance}>{item.instance}</span>}
                        </span>
                      </div>
                    ))}
                    {unmatchedStats.unmatched.movies.length > cardPreviewLimit && (
                      <div className="list-more">+ {unmatchedStats.unmatched.movies.length - cardPreviewLimit} more...</div>
                    )}
                  </div>
                )}
                {unmatchedStats.unmatched.movies && unmatchedStats.unmatched.movies.length > 0 && (
                  <button className="btn-secondary btn-sm btn-block card-view-all-btn" onClick={() => onOpenModal('movies')}>
                    <List size={14} />
                    View All {unmatchedStats.unmatched.movies.length} Missing
                  </button>
                )}
              </div>
            )}

            {episodes && episodes.total > 0 && (
              <div className="unmatched-card">
                <div className="card-header">
                  <h3>Episode Cards</h3>
                  <span className={`badge ${episodes.unmatched > 0 ? 'badge-warning' : 'badge-success'}`}>
                    {episodes.unmatched} missing
                  </span>
                </div>
                <div className="card-stats">
                  <div className="stat-row">
                    <span>Episodes:</span>
                    <span>{episodes.total}</span>
                  </div>
                  <div className="stat-row">
                    <span>With a card:</span>
                    <span>{episodes.total - episodes.unmatched}</span>
                  </div>
                  <div className="stat-row">
                    <span>Shows with every card:</span>
                    <span>{unmatchedStats.summary.shows.total - unmatchedStats.summary.shows.unmatched} of {unmatchedStats.summary.shows.total}</span>
                  </div>
                  <div className="progress-bar">
                    <div className="progress-fill" style={{ width: `${episodes.percent_complete}%` }} />
                  </div>
                  <div className="progress-label">{formatPercent(episodes.percent_complete)}% Complete</div>
                </div>
                {showsMissingCards.length > 0 && (
                  <div className="card-list">
                    <div className="list-header">Shows with Missing Cards:</div>
                    {showsMissingCards.slice(0, cardPreviewLimit).map((item, idx: number) => (
                      <div key={idx} className="list-item-group">
                        <div className="list-item-title">
                          <div className="list-item-title-main">
                            <span>{item.title}</span>
                            {item.year && <span className="item-year">({item.year})</span>}
                          </div>
                          <span className="list-item-badges">
                            {arrBadge(item)}
                            {item.instance && <span className="item-instance" title={item.instance}>{item.instance}</span>}
                          </span>
                        </div>
                        <div className="missing-seasons-list">
                          Missing {item.missing_episodes!.length} of {item.episode_count ?? item.missing_episodes!.length}: {item.missing_episodes!.slice(0, EPISODES_SHOWN).join(', ')}
                          {item.missing_episodes!.length > EPISODES_SHOWN && ` and ${item.missing_episodes!.length - EPISODES_SHOWN} more`}
                        </div>
                      </div>
                    ))}
                    {showsMissingCards.length > cardPreviewLimit && (
                      <div className="list-more">+ {showsMissingCards.length - cardPreviewLimit} more...</div>
                    )}
                  </div>
                )}
                {showsMissingCards.length > 0 && (
                  <button className="btn-secondary btn-sm btn-block card-view-all-btn" onClick={() => onOpenModal('episodes')}>
                    <List size={14} />
                    View All {showsMissingCards.length} Shows
                  </button>
                )}
              </div>
            )}

            {!episodes && unmatchedStats.summary.shows && unmatchedStats.summary.shows.total > 0 && (
              <div className="unmatched-card">
                <div className="card-header">
                  <h3>{seriesHeading}</h3>
                  <span className={`badge ${unmatchedStats.summary.shows.unmatched > 0 ? 'badge-warning' : 'badge-success'}`}>
                    {unmatchedStats.summary.shows.unmatched} missing
                  </span>
                </div>
                <div className="card-stats">
                  <div className="stat-row">
                    <span>Total:</span>
                    <span>{unmatchedStats.summary.shows.total}</span>
                  </div>
                  <div className="stat-row">
                    <span>With {typeNoun}:</span>
                    <span>{unmatchedStats.summary.shows.total - unmatchedStats.summary.shows.unmatched}</span>
                  </div>
                  <div className="progress-bar">
                    <div className="progress-fill" style={{ width: `${unmatchedStats.summary.shows.percent_complete}%` }} />
                  </div>
                  <div className="progress-label">{formatPercent(unmatchedStats.summary.shows.percent_complete)}% Complete</div>
                </div>
                {unmatchedStats.unmatched.shows && unmatchedStats.unmatched.shows.filter((s) => s.missing_main_poster).length > 0 && (
                  <div className="card-list">
                    <div className="list-header">Missing Main {typeNoun}:</div>
                    {unmatchedStats.unmatched.shows
                      .filter((s) => s.missing_main_poster)
                      .slice(0, cardPreviewLimit)
                      .map((item, idx: number) => (
                        <div key={idx} className="list-item">
                          <span className="list-item-main">
                            <span>{item.title}</span>
                            {item.year && <span className="item-year">({item.year})</span>}
                          </span>
                          <span className="list-item-badges">
                            {claimBadge(item, 'show')}
                            {arrBadge(item)}
                            {item.instance && <span className="item-instance" title={item.instance}>{item.instance}</span>}
                          </span>
                        </div>
                      ))}
                    {unmatchedStats.unmatched.shows.filter((s) => s.missing_main_poster).length > cardPreviewLimit && (
                      <div className="list-more">+ {unmatchedStats.unmatched.shows.filter((s) => s.missing_main_poster).length - cardPreviewLimit} more...</div>
                    )}
                  </div>
                )}
                {unmatchedStats.unmatched.shows && unmatchedStats.unmatched.shows.filter((s) => s.missing_main_poster).length > 0 && (
                  <button className="btn-secondary btn-sm btn-block card-view-all-btn" onClick={() => onOpenModal('shows')}>
                    <List size={14} />
                    View All {unmatchedStats.unmatched.shows.filter((s) => s.missing_main_poster).length} Missing
                  </button>
                )}
              </div>
            )}

            {unmatchedStats.summary.seasons && unmatchedStats.summary.seasons.total > 0 && (
              <div className="unmatched-card">
                <div className="card-header">
                  <h3>Season Posters</h3>
                  <span className={`badge ${unmatchedStats.summary.seasons.unmatched > 0 ? 'badge-warning' : 'badge-success'}`}>
                    {unmatchedStats.summary.seasons.unmatched} missing
                  </span>
                </div>
                <div className="card-stats">
                  <div className="stat-row">
                    <span>Total:</span>
                    <span>{unmatchedStats.summary.seasons.total}</span>
                  </div>
                  <div className="stat-row">
                    <span>With {typeNoun}:</span>
                    <span>{unmatchedStats.summary.seasons.total - unmatchedStats.summary.seasons.unmatched}</span>
                  </div>
                  <div className="progress-bar">
                    <div className="progress-fill" style={{ width: `${unmatchedStats.summary.seasons.percent_complete}%` }} />
                  </div>
                  <div className="progress-label">{formatPercent(unmatchedStats.summary.seasons.percent_complete)}% Complete</div>
                </div>
                {unmatchedStats.unmatched.shows && unmatchedStats.unmatched.shows.filter((s) => s.missing_seasons?.length > 0).length > 0 && (
                  <div className="card-list">
                    <div className="list-header">Series with Missing Seasons:</div>
                    {unmatchedStats.unmatched.shows
                      .filter((s) => s.missing_seasons?.length > 0)
                      .slice(0, cardPreviewLimit)
                      .map((item, idx: number) => (
                        <div key={idx} className="list-item-group">
                          <div className="list-item-title">
                            <div className="list-item-title-main">
                              <span>{item.title}</span>
                              {item.year && <span className="item-year">({item.year})</span>}
                            </div>
                            <span className="list-item-badges">
                              {claimBadge(item, 'show')}
                              {arrBadge(item)}
                              {item.instance && <span className="item-instance" title={item.instance}>{item.instance}</span>}
                            </span>
                          </div>
                          <div className="missing-seasons-list">Missing: {item.missing_seasons.map((s: number) => `S${s}`).join(', ')}</div>
                        </div>
                      ))}
                    {unmatchedStats.unmatched.shows.filter((s) => s.missing_seasons?.length > 0).length > cardPreviewLimit && (
                      <div className="list-more">+ {unmatchedStats.unmatched.shows.filter((s) => s.missing_seasons?.length > 0).length - cardPreviewLimit} more...</div>
                    )}
                  </div>
                )}
                {unmatchedStats.unmatched.shows && unmatchedStats.unmatched.shows.filter((s) => s.missing_seasons?.length > 0).length > 0 && (
                  <button className="btn-secondary btn-sm btn-block card-view-all-btn" onClick={() => onOpenModal('seasons')}>
                    <List size={14} />
                    View All {unmatchedStats.unmatched.shows.filter((s) => s.missing_seasons?.length > 0).length} Missing
                  </button>
                )}
              </div>
            )}

            {unmatchedStats.summary.collections && unmatchedStats.summary.collections.total > 0 && (
              <div className="unmatched-card">
                <div className="card-header">
                  <h3>Collections</h3>
                  <span className={`badge ${unmatchedStats.summary.collections.unmatched > 0 ? 'badge-warning' : 'badge-success'}`}>
                    {unmatchedStats.summary.collections.unmatched} missing
                  </span>
                </div>
                <div className="card-stats">
                  <div className="stat-row">
                    <span>Total:</span>
                    <span>{unmatchedStats.summary.collections.total}</span>
                  </div>
                  <div className="stat-row">
                    <span>With {typeNoun}:</span>
                    <span>{unmatchedStats.summary.collections.total - unmatchedStats.summary.collections.unmatched}</span>
                  </div>
                  <div className="progress-bar">
                    <div className="progress-fill" style={{ width: `${unmatchedStats.summary.collections.percent_complete}%` }} />
                  </div>
                  <div className="progress-label">{formatPercent(unmatchedStats.summary.collections.percent_complete)}% Complete</div>
                </div>
                {unmatchedStats.unmatched.collections && unmatchedStats.unmatched.collections.length > 0 && (
                  <div className="card-list">
                    <div className="list-header">Missing {typeNoun}:</div>
                    {unmatchedStats.unmatched.collections.slice(0, cardPreviewLimit).map((item, idx: number) => (
                      <div key={idx} className="list-item">
                        <span className="list-item-main">
                          <span>{item.title}</span>
                        </span>
                        <span className="list-item-badges">
                          {claimBadge(item, 'collection')}
                          {arrBadge(item)}
                          {item.instance && <span className="item-instance" title={item.instance}>{item.instance}</span>}
                        </span>
                      </div>
                    ))}
                    {unmatchedStats.unmatched.collections.length > cardPreviewLimit && (
                      <div className="list-more">+ {unmatchedStats.unmatched.collections.length - cardPreviewLimit} more...</div>
                    )}
                  </div>
                )}
                {unmatchedStats.unmatched.collections && unmatchedStats.unmatched.collections.length > 0 && (
                  <button className="btn-secondary btn-sm btn-block card-view-all-btn" onClick={() => onOpenModal('collections')}>
                    <List size={14} />
                    View All {unmatchedStats.unmatched.collections.length} Missing
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="empty-state">
          <AlertCircle size={48} />
          <h3>No Unmatched Detection Results</h3>
          <p>Click "Detect Unmatched" to check which media items are missing {typeNoun.toLowerCase()}</p>
        </div>
      ))}

      {settingsActive && (
      <div className="renamer-layout-row">
        <div className="settings-section renamer-config-card">
          <h2>Detection Settings</h2>
          <p className="section-description">Configure which items to include or exclude from unmatched detection. Shared across all asset types.</p>

          <div className="field-group">
            <label className="field-label">TMDB API Key</label>
            <p className="field-hint">
              Configured globally in{' '}
              <a
                href="/settings"
                onClick={(e) => { e.preventDefault(); localStorage.setItem('posterflow.settings.activeTab', 'basic'); navigate('/settings') }}
              >Settings → General → API Keys</a>.
            </p>

            <UnmatchedIgnoreList onChanged={onIgnoreListChanged} />

            <label className="field-label mt-lg">Ignore Root Folders</label>
            <small>
              Excludes every movie and series stored under a matching Radarr/Sonarr root folder — use it to
              skip whole locations, like a 4K or kids library. Enter folder names (movies, tv) or full paths
              (/mnt/media/movies), comma-separated; matching is case-insensitive. Collections aren't affected.
            </small>
            <textarea
              rows={2}
              className="unmatched-settings-textarea"
              value={unmatchedIgnoreRootFoldersText}
              onChange={(e) => onSetUnmatchedIgnoreRootFoldersText(e.target.value)}
              placeholder="Ignore root folders (example: movies, tv, /mnt/media/movies)"
            />


            <label className="checkbox-label checkbox-label--inline">
              <input
                type="checkbox"
                checked={unmatchedIgnoreUnmonitored}
                onChange={(e) => onSetUnmatchedIgnoreUnmonitored(e.target.checked)}
              />
              <span>
                <strong>Ignore Unmonitored</strong>
                <small>Exclude unmonitored movies, series, and seasons from detection. Sonarr/Radarr only — media-server-sourced items are always treated as monitored.</small>
              </span>
            </label>
          </div>
        </div>

        <div className="settings-section renamer-library-card">
          <h2>Library Selection</h2>
          <p className="section-description">Select which media server libraries to scan. Shared across all asset types.</p>

          <div className="field-group">
            {libraryConfigs.length === 0 ? (
              <div className="empty-state">
                <p className="empty-note">No media server instances configured. Configure in Settings → Media Servers.</p>
              </div>
            ) : (
              <LibrarySelectGrid
                libraryConfigs={libraryConfigs}
                selected={selectedLibraries}
                onToggle={(instance, key) => onToggleLibrarySelection(instance, key)}
              />
            )}
            <small>Only media from selected libraries will be scanned</small>
          </div>
        </div>
      </div>
      )}
    </>
  )
}

export default UnmatchedTab