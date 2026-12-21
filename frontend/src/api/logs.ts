import type { DebugStatus, DebugToggled, LogEntry, LogHistoryPage, LogSearchResult } from './generated/apiTypes'
import { api } from './typedApi'

// A log line, a page of older lines and a search of the whole file, as the backend answers them
export type { LogEntry, LogHistoryPage, LogSearchResult }

// Logs functions
export const getLogs = async (lines: number = 100, level?: string): Promise<LogEntry[]> => {
  // No level asks for every level
  return api('GET /api/logs/', { query: { lines, level: level || undefined } })
}

// Older log entries ending at byte `cursor` (from the WS backlog frame or a previous page).
// A returned cursor of 0 means the start of the file was reached.
export const getLogHistory = async (cursor: number): Promise<LogHistoryPage> => {
  return api('GET /api/logs/history', { query: { end: cursor } })
}

// Case-insensitive search over the WHOLE log file (newest `limit` matches kept).
export const searchLogs = async (q: string): Promise<LogSearchResult> => {
  return api('GET /api/logs/search', { query: { q } })
}

export const getDebugStatus = async (): Promise<DebugStatus> => {
  return api('GET /api/logs/debug-status')
}

export const toggleDebug = async (enable: boolean): Promise<DebugToggled> => {
  return api('POST /api/logs/debug-toggle', { query: { enable } })
}

export const clearLogs = async (): Promise<void> => {
  await api('POST /api/logs/clear', { query: { confirm: true } })
}
