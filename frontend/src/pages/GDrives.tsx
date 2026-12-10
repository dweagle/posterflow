import { useState, useEffect, useRef } from 'react'
import { useHiddenPosterStyles } from '../hooks/useHiddenPosterStyles'
import { useNavigate } from 'react-router-dom'
import { getDrives, subscribeDrive, unsubscribeDrive, startSync, startSyncAll, updateDrive, createCustomDrive, deleteDrive, reloadDrives, markNewDrivesSeen, dismissNewDrives, Drive, NewDriveEntry, getApiErrorMessage } from '../api/client'
import DriveEditModal from '../components/DriveEditModal'
import AddCustomDriveModal from '../components/AddCustomDriveModal'
import DriveSyncOffIcon from '../components/DriveSyncOffIcon'
import ConfirmDialog from '../components/ConfirmDialog'
import GdriveStorageModal from '../components/GdriveStorageModal'
import ArtworkDrivesPanel from '../components/ArtworkDrivesPanel'
import { HardDriveDownload, RefreshCw, Settings as SettingsIcon, Settings2, BookmarkMinus, Trash2, RotateCw, Plus, Info, Copy, Check, ExternalLink, Image, Layers, BookOpen, Sparkles, X } from 'lucide-react'
import { useToast } from '../components/Toast'
import { useAppEvents } from '../contexts/AppEventsContext'
import './GDrives.css'
import Toolbar from '../components/Toolbar'
import { getAddToPriorityPref, setAddToPriorityPref } from '../utils/priorityPrompt'
import { formatDateShortTime } from '../utils/datetime'
import Tabs from '../components/Tabs'

// Build a Google Drive folder URL, skipping placeholder IDs for custom drives without a real ID
const driveFolderUrl = (driveId: string): string | null =>
  driveId && !driveId.startsWith('manual-')
    ? `https://drive.google.com/drive/folders/${driveId}`
    : null

const GDRIVES_GUIDE_URL = 'https://dweagle.github.io/posterflow/gdrives/'
const GUIDE_ANCHORS: Record<string, string> = {
  CL2K: 'cl2k-style-drives',
  MM2K: 'mm2k-style-drives',
}

type CustomDriveModalInput = {
  name: string
  drive_id: string
  custom_path: string | null
  subscribed: boolean
  sync_enabled: boolean
}

function GDrives() {
  const navigate = useNavigate()
  const hiddenStyles = useHiddenPosterStyles()
  const [drives, setDrives] = useState<Drive[]>([])
  const [loading, setLoading] = useState(true)
  const [scope, setScope] = useState<'posters' | 'artwork'>(
    () => (localStorage.getItem('posterflow.gdrives.scope') === 'artwork' ? 'artwork' : 'posters')
  )
  const [filter, setFilter] = useState<string>('all')
  useEffect(() => { if (filter !== 'all' && filter !== 'custom' && hiddenStyles.has(filter)) setFilter('all') }, [hiddenStyles, filter])
  const [sortBy, setSortBy] = useState<string>('name-asc')
  const [syncingDrive, setSyncingDrive] = useState<number | null>(null)
  const [syncingAll, setSyncingAll] = useState(false)
  const [reloading, setReloading] = useState(false)
  const [editingDrive, setEditingDrive] = useState<Drive | null>(null)
  const [showAddModal, setShowAddModal] = useState(false)
  const [deleteConfirm, setDeleteConfirm] = useState<{show: boolean, driveId: number | null, driveName: string, isDeprecated: boolean}>({show: false, driveId: null, driveName: '', isDeprecated: false})
  // bulkStyle set = the prompt covers a Subscribe All batch rather than one drive
  const [priorityPrompt, setPriorityPrompt] = useState<{show: boolean, driveIds: number[], label: string, bulkStyle: string | null}>({show: false, driveIds: [], label: '', bulkStyle: null})
  const [promptDontAsk, setPromptDontAsk] = useState(false)
  const [deleteFiles, setDeleteFiles] = useState(false)
  const [unsubscribeConfirm, setUnsubscribeConfirm] = useState<{show: boolean, driveId: number | null, driveName: string}>({show: false, driveId: null, driveName: ''})
  const [unsubscribeDeleteFiles, setUnsubscribeDeleteFiles] = useState(false)
  const [showStorageModal, setShowStorageModal] = useState(false)
  const { showToast } = useToast()
  const { jobs, newDrives, refreshNewDrives } = useAppEvents()
  const prevJobStatusRef = useRef<Record<number, string>>({})
  const jobsInitializedRef = useRef(false)
  const [idTooltip, setIdTooltip] = useState<number | null>(null)
  const [tooltipAlign, setTooltipAlign] = useState<'left' | 'center' | 'right'>('center')
  const [copiedId, setCopiedId] = useState<number | null>(null)
  const tooltipHideTimer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const showIdTooltip = (id: number) => {
    if (tooltipHideTimer.current) clearTimeout(tooltipHideTimer.current)
    setIdTooltip(id)
  }

  // Flip the tooltip's anchor based on the icon's position so it never spills off-screen
  const openIdTooltip = (id: number, e: React.MouseEvent) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const center = rect.left + rect.width / 2
    const half = 170 // ~half of tooltip max-width plus a small margin
    setTooltipAlign(center + half > window.innerWidth - 8 ? 'left' : center - half < 8 ? 'right' : 'center')
    showIdTooltip(id)
  }

  const hideIdTooltip = () => {
    tooltipHideTimer.current = setTimeout(() => setIdTooltip(null), 200)
  }

  useEffect(() => {
    fetchDrives()
  }, [])

  // Opening this page is the acknowledgement: the sidebar badge clears, the New tags stay.
  useEffect(() => {
    if (newDrives.unseen_count === 0) return
    void markNewDrivesSeen().then(() => refreshNewDrives()).catch(() => {})
  }, [newDrives.unseen_count])

  const newPosterIds = new Set(newDrives.poster.map(d => d.drive_id))
  const allNewDrives = [
    ...newDrives.poster.map(d => ({ ...d, domain: 'poster' as const })),
    ...newDrives.artwork.map(d => ({ ...d, domain: 'artwork' as const })),
  ]

  const jumpToDrive = (entry: NewDriveEntry, domain: 'poster' | 'artwork') => {
    const nextScope = domain === 'artwork' ? 'artwork' : 'posters'
    if (scope !== nextScope) {
      setScope(nextScope)
      localStorage.setItem('posterflow.gdrives.scope', nextScope)
    }
    if (domain === 'poster') setFilter('all')
    // Let the tab/filter switch render before scrolling to the card.
    window.setTimeout(() => {
      document.getElementById(`drive-card-${domain}-${entry.drive_id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }, 50)
  }

  const handleDismissNewDrives = async () => {
    try {
      await dismissNewDrives()
      await refreshNewDrives()
    } catch (error) {
      showToast(getApiErrorMessage(error, 'Failed to dismiss new drive notices'), 'error')
    }
  }

  // Sync/workflow jobs run in the background and update poster/file counts
  // server-side, so refresh the drive list whenever one finishes.
  useEffect(() => {
    let shouldRefresh = false
    for (const job of jobs) {
      const affectsDrives = job.job_type === 'sync_one' || job.job_type === 'sync_all' || job.job_type === 'workflow'
      const prev = prevJobStatusRef.current[job.id]
      if (
        jobsInitializedRef.current &&
        affectsDrives &&
        (job.status === 'completed' || job.status === 'failed') &&
        prev !== job.status
      ) {
        shouldRefresh = true
      }
      prevJobStatusRef.current[job.id] = job.status
    }
    jobsInitializedRef.current = true
    if (shouldRefresh) {
      fetchDrives()
    }
  }, [jobs])

  const runWithBooleanLoading = async (
    setLoadingState: (value: boolean) => void,
    action: () => Promise<void>
  ) => {
    setLoadingState(true)
    try {
      await action()
    } finally {
      setLoadingState(false)
    }
  }

  const runWithDriveLoading = async (driveId: number, action: () => Promise<void>) => {
    setSyncingDrive(driveId)
    try {
      await action()
    } finally {
      setSyncingDrive(null)
    }
  }

  const fetchWithLogging = async (action: () => Promise<void>, errorMessage: string) => {
    try {
      await action()
    } catch (error) {
      console.error(errorMessage, error)
    }
  }

  const fetchDrives = async () => {
    await fetchWithLogging(async () => {
      const data = await getDrives()
      setDrives(data)
    }, 'Error fetching drives:')
    if (loading) {
      setLoading(false)
    }
  }

  const handleSubscribe = (driveId: number) => {
    const pref = getAddToPriorityPref('poster')
    if (pref === 'always') { void doSubscribe(driveId, true); return }
    if (pref === 'never') { void doSubscribe(driveId, false); return }
    const drive = drives.find(d => d.id === driveId)
    setPromptDontAsk(false)
    setPriorityPrompt({ show: true, driveIds: [driveId], label: drive?.display_name || drive?.name || 'this drive', bulkStyle: null })
  }

  const doSubscribe = async (driveId: number, addToPriority: boolean) => {
    await fetchWithLogging(async () => {
      const result = await subscribeDrive(driveId, addToPriority)
      fetchDrives()
      void refreshNewDrives()
      if (result.restored_to_priority) {
        showToast('Subscribed. This drive was restored to its previous position in Asset Manager → Drive Priority.', 'info')
      } else if (result.added_to_priority) {
        showToast('Subscribed and added to Asset Manager → Drive Priority.', 'info')
      } else {
        showToast('Subscribed. Remember to add this drive to your list in Asset Manager → Drive Priority.', 'info')
      }
      if (result.scan_job_id) {
        showToast('Initial scan queued. Check Dashboard for progress.', 'info')
      }
    }, 'Error subscribing:')
  }

  const resolvePriorityPrompt = (add: boolean) => {
    const { driveIds, bulkStyle } = priorityPrompt
    if (!bulkStyle && promptDontAsk) setAddToPriorityPref('poster', add ? 'always' : 'never')
    setPriorityPrompt({ show: false, driveIds: [], label: '', bulkStyle: null })
    if (driveIds.length === 0) return
    if (bulkStyle) { void doBulkSubscribe(bulkStyle, driveIds, add); return }
    void doSubscribe(driveIds[0], add)
  }

  const handleUnsubscribe = (driveId: number) => {
    const drive = drives.find(d => d.id === driveId)
    setUnsubscribeDeleteFiles(false)
    setUnsubscribeConfirm({ show: true, driveId, driveName: drive?.display_name || drive?.name || 'this drive' })
  }

  const doUnsubscribe = async (driveId: number, deleteDownloadedFiles: boolean) => {
    setUnsubscribeConfirm({ show: false, driveId: null, driveName: '' })
    await fetchWithLogging(async () => {
      const result = await unsubscribeDrive(driveId, deleteDownloadedFiles)
      fetchDrives()
      if (result.removed_from_priority) {
        showToast('Unsubscribed and removed from Drive Priority. Its position is saved for when you resubscribe.', 'info')
      }
      if (deleteDownloadedFiles) {
        showToast(result.files_deleted
          ? 'Downloaded poster files deleted from disk.'
          : 'No downloaded files found on disk to delete.', 'info')
      }
    }, 'Error unsubscribing:')
  }

  const handleBulkSubscribe = (styleType: string) => {
    const drivesToSubscribe = drives.filter(d => {
      if (styleType === 'custom') return d.is_custom && !d.subscribed
      return d.style_type === styleType && !d.subscribed
    })

    if (drivesToSubscribe.length === 0) {
      showToast(`All ${styleType} drives are already subscribed`, 'info')
      return
    }

    // Bulk always asks, even when the single-drive pref is set
    const driveIds = drivesToSubscribe.map(d => d.id)
    setPromptDontAsk(false)
    setPriorityPrompt({ show: true, driveIds, label: `${driveIds.length} ${styleType} drive(s)`, bulkStyle: styleType })
  }

  const doBulkSubscribe = async (styleType: string, driveIds: number[], addToPriority: boolean) => {
    try {
      // One at a time — parallel subscribes race the shared priority setting
      const results = []
      for (const id of driveIds) results.push(await subscribeDrive(id, addToPriority))
      const restoredCount = results.filter(result => result.restored_to_priority).length
      const addedCount = results.filter(result => result.added_to_priority).length
      fetchDrives()
      void refreshNewDrives()
      showToast(`Subscribed to ${driveIds.length} ${styleType} drives`)
      if (restoredCount > 0) {
        showToast(`${restoredCount} drive(s) restored to their previous spot in Asset Manager → Drive Priority`, 'info')
      }
      if (addedCount > 0) {
        showToast(`${addedCount} drive(s) added to Asset Manager → Drive Priority`, 'info')
      }
      // Only nag when the user declined adding them
      if (!addToPriority && driveIds.length - restoredCount > 0) {
        showToast(`Remember to add ${driveIds.length - restoredCount} drive(s) to your list in Asset Manager → Drive Priority`, 'info')
      }
    } catch (error) {
      console.error('Error bulk subscribing:', error)
      showToast('Failed to subscribe to some drives', 'error')
    }
  }

  const handleBulkUnsubscribe = async (styleType: string) => {
    const drivesToUnsubscribe = drives.filter(d => {
      if (styleType === 'custom') return d.is_custom && d.subscribed
      return d.style_type === styleType && d.subscribed
    })

    if (drivesToUnsubscribe.length === 0) {
      showToast(`No ${styleType} drives are subscribed`, 'info')
      return
    }

    try {
      // Sequential — the prune rewrites the same shared setting
      const results = []
      for (const d of drivesToUnsubscribe) results.push(await unsubscribeDrive(d.id))
      const prunedCount = results.filter(result => result.removed_from_priority).length
      fetchDrives()
      showToast(`Unsubscribed from ${drivesToUnsubscribe.length} ${styleType} drives`)
      if (prunedCount > 0) {
        showToast(`${prunedCount} drive(s) left Drive Priority — unsubscribed drives can't stay in the list. Their positions are saved for when you resubscribe.`, 'info')
      }
    } catch (error) {
      console.error('Error bulk unsubscribing:', error)
      showToast('Failed to unsubscribe from some drives', 'error')
    }
  }

  const openSchedulingSettings = () => {
    localStorage.setItem('posterflow.settings.activeTab', 'scheduling')
    navigate('/settings')
  }

  const openNotificationSettings = () => {
    localStorage.setItem('posterflow.settings.activeTab', 'notifications')
    navigate('/settings')
  }

  const handleSync = async (driveId: number) => {
    await runWithDriveLoading(driveId, async () => {
      try {
        await startSync(driveId)
        showToast('Sync started! Check Dashboard for progress.')
      } catch (error) {
        console.error('Error starting sync:', error)
        showToast(getApiErrorMessage(error, 'Failed to start sync'), 'error')
      }
    })
  }

  const handleSyncAll = async () => {
    const subscribedCount = drives.filter(d => d.subscribed).length
    
    if (subscribedCount === 0) {
      showToast('No subscribed drives to sync', 'error')
      return
    }
    
    await runWithBooleanLoading(setSyncingAll, async () => {
      try {
        await startSyncAll()
        showToast(`Sync started for ${subscribedCount} drives! Check Dashboard for progress.`)
      } catch (error) {
        console.error('Error starting sync all:', error)
        showToast(getApiErrorMessage(error, 'Failed to start sync'), 'error')
      }
    })
  }

  const handleSaveDrive = async (driveId: number, updates: { custom_path: string | null; sync_enabled: boolean; drive_id?: string }) => {
    try {
      await updateDrive(driveId, {
        custom_path: updates.custom_path || null,
        sync_enabled: updates.sync_enabled,
        drive_id: updates.drive_id,
      })
      fetchDrives()
      setEditingDrive(null)
      showToast('Drive updated successfully')
    } catch (error) {
      console.error('Error updating drive:', error)
      showToast('Failed to update drive', 'error')
    }
  }

  const handleAddCustomDrive = async (drive: CustomDriveModalInput) => {
    try {
      await createCustomDrive({
        ...drive,
        style_type: 'Custom',
        custom_path: drive.custom_path ?? undefined,
        subscribed: drive.subscribed,
        sync_enabled: drive.sync_enabled,
      })
      fetchDrives()
      setShowAddModal(false)
      showToast('Custom drive added successfully')
    } catch (error) {
      console.error('Error adding custom drive:', error)
      showToast(getApiErrorMessage(error, 'Failed to add custom drive'), 'error')
    }
  }

  const handleDeleteDrive = async (driveId: number) => {
    setDeleteConfirm({show: false, driveId: null, driveName: '', isDeprecated: false})
    try {
      await deleteDrive(driveId, deleteFiles)
      fetchDrives()
      showToast(`Drive deleted successfully${deleteFiles ? ' (files removed)' : ''}`)
      setDeleteFiles(false)
    } catch (error) {
      console.error('Error deleting drive:', error)
      showToast(getApiErrorMessage(error, 'Failed to delete drive'), 'error')
    }
  }

  const confirmDeleteDrive = (driveId: number, driveName: string, isDeprecated: boolean = false) => {
    setDeleteConfirm({show: true, driveId, driveName, isDeprecated})
    setDeleteFiles(false)
  }

  const handleCopyId = async (driveId: number, driveIdStr: string) => {
    try {
      await navigator.clipboard.writeText(driveIdStr)
      setCopiedId(driveId)
      setTimeout(() => setCopiedId(null), 2000)
    } catch {
      // Fallback for non-secure (HTTP) contexts where Clipboard API is unavailable
      try {
        const textArea = document.createElement('textarea')
        textArea.value = driveIdStr
        textArea.style.position = 'fixed'
        textArea.style.left = '-9999px'
        textArea.style.top = '-9999px'
        document.body.appendChild(textArea)
        textArea.focus()
        textArea.select()
        ;(document as unknown as { execCommand(cmd: string): boolean }).execCommand('copy')
        document.body.removeChild(textArea)
        setCopiedId(driveId)
        setTimeout(() => setCopiedId(null), 2000)
      } catch (fallbackError) {
        console.error('Failed to copy drive ID:', fallbackError)
      }
    }
  }

  const handleReloadDrives = async () => {
    await runWithBooleanLoading(setReloading, async () => {
      try {
        const result = await reloadDrives()

        if (result.success) {
          const added = result.added || 0
          const updated = result.updated || 0
          const deprecated = result.deprecated || 0
          const reactivated = result.reactivated || 0

          const changes = []
          if (added > 0) changes.push(`${added} added`)
          if (updated > 0) changes.push(`${updated} updated`)
          if (deprecated > 0) changes.push(`${deprecated} deprecated`)
          if (reactivated > 0) changes.push(`${reactivated} reactivated`)

          const message = changes.length > 0
            ? `Drives reloaded! ${changes.join(', ')}`
            : 'Drives reloaded - no changes detected'

          showToast(message)
          fetchDrives()
          void refreshNewDrives()
        } else {
          showToast(`Failed to reload drives: ${result.error || 'Unknown error'}`, 'error')
        }
      } catch (error) {
        console.error('Error reloading drives:', error)
        showToast(getApiErrorMessage(error, 'Failed to reload drives'), 'error')
      }
    })
  }

  const filteredDrives = drives.filter(drive => {
    if (!drive.is_custom && hiddenStyles.has(drive.style_type)) return false
    if (filter === 'all') return true
    if (filter === 'custom') return drive.is_custom
    return drive.style_type === filter
  })

  // Sort drives based on sortBy value
  const sortedDrives = [...filteredDrives].sort((a, b) => {
    switch (sortBy) {
      case 'name-asc':
        return a.name.localeCompare(b.name)
      case 'name-desc':
        return b.name.localeCompare(a.name)
      case 'posters-desc':
        return b.poster_count - a.poster_count
      case 'posters-asc':
        return a.poster_count - b.poster_count
      case 'subscribed':
        if (a.subscribed === b.subscribed) return a.name.localeCompare(b.name)
        return a.subscribed ? -1 : 1
      case 'unsubscribed':
        if (a.subscribed === b.subscribed) return a.name.localeCompare(b.name)
        return a.subscribed ? 1 : -1
      default:
        return a.name.localeCompare(b.name)
    }
  })

  // Group drives by type when showing "All"
  const groupedDrives = filter === 'all' 
    ? {
        'CL2K': sortedDrives.filter(d => d.style_type === 'CL2K'),
        'MM2K': sortedDrives.filter(d => d.style_type === 'MM2K'),
        'Custom': sortedDrives.filter(d => d.is_custom)
      }
    : null

  const subscribedCount = drives.filter(d => d.subscribed).length

  if (loading) {
    return <div className="loading">Loading drives...</div>
  }

  return (
    <div className="page-container gdrives">
      <div className="page-header gdrives-header">
        <h1>Google Drives</h1>
        <p>{scope === 'artwork' ? 'Logo, backdrop & square-art drives' : 'Subscribe to community poster collections'}</p>
      </div>

      <Tabs
        ariaLabel="Drive scope"
        value={scope}
        onChange={(next) => { setScope(next); localStorage.setItem('posterflow.gdrives.scope', next) }}
        items={[
          { key: 'posters', label: 'Posters', icon: <Image size={16} /> },
          { key: 'artwork', label: 'Artwork', icon: <Layers size={16} /> },
        ]}
      />

      {allNewDrives.length > 0 && (
        <div className="new-drives-notice" role="status">
          <Sparkles size={14} className="new-drives-notice-icon" />
          <span className="new-drives-notice-label">
            {allNewDrives.length === 1 ? 'New community drive:' : `${allNewDrives.length} new community drives:`}
          </span>
          <span className="new-drives-notice-list">
            {allNewDrives.map(entry => (
              <button
                key={`${entry.domain}-${entry.drive_id}`}
                type="button"
                className="new-drives-notice-drive"
                onClick={() => jumpToDrive(entry, entry.domain)}
                title="Show this drive"
              >
                {entry.display_name || entry.name}
                <span className="new-drives-notice-kind">{entry.domain === 'artwork' ? 'Artwork' : entry.style_type}</span>
              </button>
            ))}
          </span>
          <button
            type="button"
            className="btn-secondary btn-sm new-drives-notice-dismiss"
            onClick={() => void handleDismissNewDrives()}
            title="Remove the New tags now (they fade on their own after two weeks)"
          >
            <X size={13} /> Dismiss
          </button>
        </div>
      )}

      {scope === 'artwork' ? (
        <ArtworkDrivesPanel />
      ) : (
      <>
      <Toolbar
        title="Poster Drives"
        description={
          <>
            Subscribe to community poster collections from Google Drive. Use <strong>Scheduling</strong> to automate syncs, <strong>Configure</strong> to set your local storage path, and <strong>Reload</strong> to refresh the community drive list.
          </>
        }
        titleControl={
          <a
            className="section-guide-link"
            href={GDRIVES_GUIDE_URL}
            target="_blank"
            rel="noopener noreferrer"
            title="Open the community drive guide"
          >
            <BookOpen size={12} /> Guide
          </a>
        }
      >
          <div className="btn-pair">
            <button
              className="btn-toolbar btn-toolbar-link"
              onClick={openSchedulingSettings}
              title="Open scheduling settings"
            >
              Scheduling
            </button>
            <button
              className="btn-toolbar btn-toolbar-link"
              onClick={openNotificationSettings}
              title="Open Discord notification settings"
            >
              Discord
            </button>
          </div>
          <button
            className="btn-toolbar btn-toolbar-link"
            onClick={() => setShowStorageModal(true)}
            title="Configure poster storage location"
          >
            <Settings2 size={16} /> Configure
          </button>
          <button 
            className="btn-toolbar" 
            onClick={handleReloadDrives}
            disabled={reloading}
            title="Reload community drives from remote source"
          >
            {reloading ? (<><RotateCw size={16} className="spinning" /> Reloading...</>) : (<><RotateCw size={16} /> Reload</>)}
          </button>
          <button 
            className="btn-toolbar" 
            onClick={() => setShowAddModal(true)}
            title="Add a custom Google Drive"
          >
            <Plus size={16} /> Custom
          </button>
          <button
            className="btn-toolbar btn-primary"
            onClick={handleSyncAll}
            disabled={syncingAll || subscribedCount === 0}
            title={subscribedCount > 0 ? `Sync all ${subscribedCount} subscribed drives` : 'No subscribed drives to sync'}
          >
            {syncingAll ? 'Syncing...' : (<><RefreshCw size={16} /> Sync All{subscribedCount > 0 ? ` (${subscribedCount})` : ''}</>)}
          </button>
      </Toolbar>

      {/* Bulk Actions */}
      <div className="bulk-actions">
        {!hiddenStyles.has('CL2K') && (
          <div className="bulk-action-group">
            <span className="bulk-label">CL2K:</span>
            <button className="btn-secondary" onClick={() => handleBulkSubscribe('CL2K')}>Subscribe All</button>
            <button className="btn-secondary" onClick={() => handleBulkUnsubscribe('CL2K')}>Unsubscribe All</button>
          </div>
        )}
        {!hiddenStyles.has('MM2K') && (
          <div className="bulk-action-group">
            <span className="bulk-label">MM2K:</span>
            <button className="btn-secondary" onClick={() => handleBulkSubscribe('MM2K')}>Subscribe All</button>
            <button className="btn-secondary" onClick={() => handleBulkUnsubscribe('MM2K')}>Unsubscribe All</button>
          </div>
        )}
        <div className="bulk-action-group">
          <span className="bulk-label">Custom:</span>
          <button className="btn-secondary" onClick={() => handleBulkSubscribe('custom')}>Subscribe All</button>
          <button className="btn-secondary" onClick={() => handleBulkUnsubscribe('custom')}>Unsubscribe All</button>
        </div>
      </div>

      {/* Drives controls: filter + sort */}
      <div className="drives-controls">
        <div className="filter-buttons pf-subtabs">
          <button 
            className={filter === 'all' ? 'active' : ''} 
            onClick={() => setFilter('all')}
          >
            All
          </button>
          {!hiddenStyles.has('CL2K') && (
            <button
              className={filter === 'CL2K' ? 'active' : ''}
              onClick={() => setFilter('CL2K')}
            >
              CL2K
            </button>
          )}
          {!hiddenStyles.has('MM2K') && (
            <button
              className={filter === 'MM2K' ? 'active' : ''}
              onClick={() => setFilter('MM2K')}
            >
              MM2K
            </button>
          )}
          <button 
            className={filter === 'custom' ? 'active' : ''} 
            onClick={() => setFilter('custom')}
          >
            Custom
          </button>
        </div>
        <div className="sort-dropdown">
          <label htmlFor="sort-select">Sort:</label>
          <select 
            id="sort-select"
            value={sortBy} 
            onChange={(e) => setSortBy(e.target.value)}
          >
            <option value="name-asc">Name (A-Z)</option>
            <option value="name-desc">Name (Z-A)</option>
            <option value="posters-desc">Most Posters</option>
            <option value="posters-asc">Fewest Posters</option>
            <option value="subscribed">Subscribed First</option>
            <option value="unsubscribed">Unsubscribed First</option>
          </select>
        </div>
      </div>

      {groupedDrives ? (
        // Show grouped drives with section headers
        <>
          {Object.entries(groupedDrives).map(([type, typeDrives]) => 
            typeDrives.length > 0 ? (
              <div key={type} className="drive-section">
                <h2 className="section-header">
                  {type} Drives
                  {GUIDE_ANCHORS[type] && (
                    <a
                      className="section-guide-link"
                      href={`${GDRIVES_GUIDE_URL}#${GUIDE_ANCHORS[type]}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      title={`Open the ${type} drive guide`}
                    >
                      <BookOpen size={12} /> Guide
                    </a>
                  )}
                </h2>
                <div className="drives-grid">
                  {typeDrives.map(drive => (
                    <div key={drive.id} id={`drive-card-poster-${drive.drive_id}`} className={`drive-card ${drive.subscribed ? 'subscribed' : ''} ${drive.is_deprecated ? 'deprecated' : ''} ${newPosterIds.has(drive.drive_id) ? 'is-new' : ''} drive-type-${drive.is_custom ? 'custom' : drive.style_type.toLowerCase()}`} style={idTooltip === drive.id ? { zIndex: 50 } : undefined}>
                      {newPosterIds.has(drive.drive_id) && <span className="drive-new-tag" title="Recently added to the community list">New</span>}
                      {drive.is_deprecated && (
                        <div className="deprecated-overlay">
                          <div className="deprecated-badge">⚠️ DEPRECATED</div>
                          <p className="deprecated-message">This drive has been removed from the community list</p>
                          <button 
                            className="btn-icon btn-icon-sm btn-icon-danger btn-delete-icon" 
                            onClick={() => confirmDeleteDrive(drive.id, drive.name, drive.is_deprecated)}
                            title="Delete drive"
                          >
                            <Trash2 size={18} />
                          </button>
                        </div>
                      )}
                      {drive.is_custom && !drive.is_deprecated && (
                        <button 
                          className="btn-icon btn-icon-sm btn-icon-danger btn-delete-icon" 
                          onClick={() => confirmDeleteDrive(drive.id, drive.name, drive.is_deprecated)}
                          title="Delete drive"
                        >
                          <Trash2 size={18} />
                        </button>
                      )}
                      <div className="drive-header">
                        {drive.sync_enabled ? <div className="drive-icon"><HardDriveDownload size={18} color="#4285F4" /></div> : <DriveSyncOffIcon />}
                        <div className={`drive-badge drive-badge-${drive.is_custom ? 'custom' : drive.style_type.toLowerCase()}`}>
                          {drive.is_custom ? 'Custom' : drive.style_type}
                        </div>
                        <div
                          className="drive-id-wrapper"
                          onMouseEnter={(e) => openIdTooltip(drive.id, e)}
                          onMouseLeave={hideIdTooltip}
                        >
                          <button className="btn-icon btn-icon-sm">
                            <Info size={13} />
                          </button>
                          {idTooltip === drive.id && (
                            <div
                              className="drive-id-tooltip"
                              data-align={tooltipAlign}
                              onMouseEnter={() => showIdTooltip(drive.id)}
                              onMouseLeave={hideIdTooltip}
                            >
                              {drive.description && (
                                <span className="drive-id-tooltip-desc">{drive.description}</span>
                              )}
                              <div className="drive-id-tooltip-row">
                                <span className="drive-id-tooltip-text">{drive.drive_id}</span>
                                <button
                                  className="btn-icon btn-icon-sm btn-icon-outlined btn-copy-id"
                                  onClick={(e) => { e.stopPropagation(); handleCopyId(drive.id, drive.drive_id) }}
                                  title="Copy to clipboard"
                                >
                                  {copiedId === drive.id ? <Check size={11} /> : <Copy size={11} />}
                                </button>
                              </div>
                              {driveFolderUrl(drive.drive_id) && (
                                <a
                                  className="drive-id-tooltip-link"
                                  href={driveFolderUrl(drive.drive_id)!}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  onClick={(e) => e.stopPropagation()}
                                >
                                  <ExternalLink size={11} /> Open in Drive
                                </a>
                              )}
                            </div>
                          )}
                        </div>
                      </div>
                      <h3>{drive.display_name || drive.name}</h3>
                      <div className="drive-meta">
                        {drive.custom_path && (
                          <p className="custom-path">Path: {drive.custom_path}</p>
                        )}
                        <p className="poster-count">
                          📁 {drive.poster_count.toLocaleString()} in DB
                          {drive.sync_file_count != null && drive.sync_file_count !== drive.poster_count && (
                            <span className="file-count-mismatch" title="Filesystem count differs from database">
                              {' '}• {drive.sync_file_count.toLocaleString()} on disk
                            </span>
                          )}
                        </p>
                        <p className="last-synced">
                          {drive.last_synced 
                            ? `Synced: ${formatDateShortTime(drive.last_synced)}`
                            : 'Not synced yet'
                          }
                        </p>
                      </div>
                      
                      <div className="drive-actions">
                        {drive.subscribed ? (
                          <>
                            <button 
                              className="btn-icon btn-icon-primary" 
                              onClick={() => handleSync(drive.id)}
                              disabled={syncingDrive === drive.id}
                              title={syncingDrive === drive.id ? 'Starting sync...' : 'Sync drive'}
                            >
                              <RefreshCw size={16} />
                            </button>
                            <button 
                              className="btn-icon btn-icon-filled" 
                              onClick={() => setEditingDrive(drive)}
                              title="Drive settings"
                            >
                              <SettingsIcon size={16} />
                            </button>
                            <button 
                              className="btn-icon btn-icon-filled btn-icon-danger" 
                              onClick={() => handleUnsubscribe(drive.id)}
                              title="Unsubscribe from drive"
                            >
                              <BookmarkMinus size={16} />
                            </button>
                          </>
                        ) : (
                          <>
                            <button 
                              className="btn-icon btn-icon-filled" 
                              onClick={() => setEditingDrive(drive)}
                              title="Drive settings"
                            >
                              <SettingsIcon size={16} />
                            </button>
                            <button 
                              className="btn-primary" 
                              onClick={() => handleSubscribe(drive.id)}
                              title="Subscribe to drive"
                            >
                              Subscribe
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ) : null
          )}
        </>
      ) : (
        // Show ungrouped filtered drives
        <div className="drives-grid">
          {sortedDrives.map(drive => (
            <div key={drive.id} id={`drive-card-poster-${drive.drive_id}`} className={`drive-card ${drive.subscribed ? 'subscribed' : ''} ${drive.is_deprecated ? 'deprecated' : ''} ${newPosterIds.has(drive.drive_id) ? 'is-new' : ''} drive-type-${drive.is_custom ? 'custom' : drive.style_type.toLowerCase()}`} style={idTooltip === drive.id ? { zIndex: 50 } : undefined}>
                      {newPosterIds.has(drive.drive_id) && <span className="drive-new-tag" title="Recently added to the community list">New</span>}
              {drive.is_deprecated && (
                <div className="deprecated-overlay">
                  <div className="deprecated-badge">⚠️ DEPRECATED</div>
                  <p className="deprecated-message">This drive has been removed from the community list</p>
                  <button 
                    className="btn-icon btn-icon-sm btn-icon-danger btn-delete-icon" 
                    onClick={() => confirmDeleteDrive(drive.id, drive.name, drive.is_deprecated)}
                    title="Delete drive"
                  >
                    <Trash2 size={18} />
                  </button>
                </div>
              )}
              {drive.is_custom && !drive.is_deprecated && (
                <button 
                  className="btn-icon btn-icon-sm btn-icon-danger btn-delete-icon" 
                  onClick={() => confirmDeleteDrive(drive.id, drive.name, drive.is_deprecated)}
                  title="Delete drive"
                >
                  <Trash2 size={18} />
                </button>
              )}
              <div className="drive-header">
                {drive.sync_enabled ? <div className="drive-icon">🗄️</div> : <DriveSyncOffIcon />}
                <div className={`drive-badge drive-badge-${drive.is_custom ? 'custom' : drive.style_type.toLowerCase()}`}>
                  {drive.is_custom ? 'Custom' : drive.style_type}
                </div>
                <div
                  className="drive-id-wrapper"
                  onMouseEnter={(e) => openIdTooltip(drive.id, e)}
                  onMouseLeave={hideIdTooltip}
                >
                  <button className="btn-icon btn-icon-sm">
                    <Info size={13} />
                  </button>
                  {idTooltip === drive.id && (
                    <div
                      className="drive-id-tooltip"
                      data-align={tooltipAlign}
                      onMouseEnter={() => showIdTooltip(drive.id)}
                      onMouseLeave={hideIdTooltip}
                    >
                      {drive.description && (
                        <span className="drive-id-tooltip-desc">{drive.description}</span>
                      )}
                      <div className="drive-id-tooltip-row">
                        <span className="drive-id-tooltip-text">{drive.drive_id}</span>
                        <button
                          className="btn-icon btn-icon-sm btn-icon-outlined btn-copy-id"
                          onClick={(e) => { e.stopPropagation(); handleCopyId(drive.id, drive.drive_id) }}
                          title="Copy to clipboard"
                        >
                          {copiedId === drive.id ? <Check size={11} /> : <Copy size={11} />}
                        </button>
                      </div>
                      {driveFolderUrl(drive.drive_id) && (
                        <a
                          className="drive-id-tooltip-link"
                          href={driveFolderUrl(drive.drive_id)!}
                          target="_blank"
                          rel="noopener noreferrer"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <ExternalLink size={11} /> Open in Drive
                        </a>
                      )}
                    </div>
                  )}
                </div>
              </div>
              <h3>{drive.display_name || drive.name}</h3>
              <div className="drive-meta">
                {drive.custom_path && (
                  <p className="custom-path">Path: {drive.custom_path}</p>
                )}
                <p className="poster-count">
                  📁 {drive.poster_count.toLocaleString()} in DB
                  {drive.sync_file_count != null && drive.sync_file_count !== drive.poster_count && (
                    <span className="file-count-mismatch" title="Filesystem count differs from database">
                      {' '}• {drive.sync_file_count.toLocaleString()} on disk
                    </span>
                  )}
                </p>
                <p className="last-synced">
                  {drive.last_synced 
                    ? `Synced: ${formatDateShortTime(drive.last_synced)}`
                    : 'Not synced yet'
                  }
                </p>
              </div>
              
              <div className="drive-actions">
                {drive.subscribed ? (
                  <>
                    <button 
                      className="btn-icon btn-icon-primary" 
                      onClick={() => handleSync(drive.id)}
                      disabled={syncingDrive === drive.id}
                      title={syncingDrive === drive.id ? 'Starting sync...' : 'Sync drive'}
                    >
                      <RefreshCw size={16} />
                    </button>
                    <button 
                      className="btn-icon btn-icon-filled" 
                      onClick={() => setEditingDrive(drive)}
                      title="Drive settings"
                    >
                      <SettingsIcon size={16} />
                    </button>
                    <button 
                      className="btn-icon btn-icon-filled btn-icon-danger" 
                      onClick={() => handleUnsubscribe(drive.id)}
                      title="Unsubscribe from drive"
                    >
                      <BookmarkMinus size={16} />
                    </button>
                  </>
                ) : (
                  <>
                    <button 
                      className="btn-icon btn-icon-filled" 
                      onClick={() => setEditingDrive(drive)}
                      title="Drive settings"
                    >
                      <SettingsIcon size={16} />
                    </button>
                    <button 
                      className="btn-primary" 
                      onClick={() => handleSubscribe(drive.id)}
                      title="Subscribe to drive"
                    >
                      Subscribe
                    </button>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {editingDrive && (
        <DriveEditModal
          drive={editingDrive}
          onClose={() => setEditingDrive(null)}
          onSave={handleSaveDrive}
        />
      )}

      {showAddModal && (
        <AddCustomDriveModal
          onClose={() => setShowAddModal(false)}
          onAdd={handleAddCustomDrive}
        />
      )}

      {showStorageModal && (
        <GdriveStorageModal
          onClose={() => setShowStorageModal(false)}
        />
      )}

      <ConfirmDialog
        isOpen={priorityPrompt.show}
        title="Add to Drive Priority?"
        message={priorityPrompt.bulkStyle
          ? `Also add ${priorityPrompt.label} to your Drive Priority list so they're used for matching? You can reorder or remove them anytime in Asset Manager → Drive Priority.`
          : `Also add "${priorityPrompt.label}" to your Drive Priority list so it's used for matching? You can reorder or remove it anytime in Asset Manager → Drive Priority.`}
        confirmText="Add to Priority"
        cancelText="Just Subscribe"
        variant="info"
        onConfirm={() => resolvePriorityPrompt(true)}
        onCancel={() => resolvePriorityPrompt(false)}
      >
        {!priorityPrompt.bulkStyle && (
          <label className="delete-files-checkbox">
            <input type="checkbox" checked={promptDontAsk} onChange={(e) => setPromptDontAsk(e.target.checked)} />
            <span>Don't ask again for poster drives</span>
          </label>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        isOpen={unsubscribeConfirm.show}
        title="Unsubscribe from Drive?"
        message={`Stop syncing "${unsubscribeConfirm.driveName}"? It leaves your Drive Priority list (its position is saved for a resubscribe), and posters placed from it are removed on the next rename + cleanup run.`}
        confirmText="Unsubscribe"
        cancelText="Cancel"
        variant="info"
        onConfirm={() => unsubscribeConfirm.driveId && doUnsubscribe(unsubscribeConfirm.driveId, unsubscribeDeleteFiles)}
        onCancel={() => {
          setUnsubscribeConfirm({ show: false, driveId: null, driveName: '' })
          setUnsubscribeDeleteFiles(false)
        }}
      >
        <label className="delete-files-checkbox">
          <input
            type="checkbox"
            checked={unsubscribeDeleteFiles}
            onChange={(e) => setUnsubscribeDeleteFiles(e.target.checked)}
          />
          <span>Also delete this drive's downloaded files from disk (resubscribing re-syncs from scratch)</span>
        </label>
      </ConfirmDialog>

      <ConfirmDialog
        isOpen={deleteConfirm.show}
        title={deleteConfirm.isDeprecated ? "Delete Deprecated Drive" : "Delete Custom Drive"}
        message={deleteConfirm.isDeprecated 
          ? `This drive "${deleteConfirm.driveName}" has been removed from the community list. Would you like to remove it from your system?`
          : `Are you sure you want to delete "${deleteConfirm.driveName}"?`
        }
        confirmText="Delete Drive"
        cancelText="Cancel"
        variant="danger"
        onConfirm={() => deleteConfirm.driveId && handleDeleteDrive(deleteConfirm.driveId)}
        onCancel={() => {
          setDeleteConfirm({show: false, driveId: null, driveName: '', isDeprecated: false})
          setDeleteFiles(false)
        }}
      >
        <label className="delete-files-checkbox">
          <input 
            type="checkbox" 
            checked={deleteFiles} 
            onChange={(e) => setDeleteFiles(e.target.checked)}
          />
          <span>Also delete all poster files from disk (cannot be undone)</span>
        </label>
      </ConfirmDialog>
      </>
      )}
    </div>
  )
}

export default GDrives