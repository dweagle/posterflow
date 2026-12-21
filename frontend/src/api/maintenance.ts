import type { CleanupDone, CleanupPreview } from './generated/apiTypes'
import { getData, postData } from './http'
import { api } from './typedApi'

// Backup and Restore
export const downloadBackup = async (): Promise<Blob> => {
  return getData('/api/backup/', {
    responseType: 'blob'
  })
}

export const saveBackupToLocation = async (): Promise<{ message: string; path: string }> => {
  return postData('/api/backup/save')
}

export const uploadBackup = async (file: File): Promise<{ message: string; restored_files: Record<string, boolean> }> => {
  const formData = new FormData()
  formData.append('file', file)
  return postData('/api/backup/', formData, {
    params: { confirm: true },
    headers: {
      'Content-Type': 'multipart/form-data'
    }
  })
}

// Database Maintenance
// The records whose file is gone, as the backend's cleanup preview answers them
export type DatabaseStats = CleanupPreview

export const getDatabaseStats = async (): Promise<DatabaseStats> => {
  return api('GET /api/database/cleanup/preview', { query: { full: true } })
}

export const cleanupDatabase = async (): Promise<CleanupDone> => {
  return api('POST /api/database/cleanup/execute', { query: { confirm: true } })
}
