// How many of a pending title's file names show until its list is opened
export const PENDING_FILES_SHOWN = 3

// A pending title's file names: its own poster first (the shortest name), then the rest, up to the limit
export function pendingFilesToShow(names: string[] | null | undefined, limit = PENDING_FILES_SHOWN): { shown: string[]; more: number } {
  const sorted = [...new Set((names ?? []).filter(Boolean))].sort((a, b) => a.length - b.length || a.localeCompare(b))
  return { shown: sorted.slice(0, limit), more: Math.max(0, sorted.length - limit) }
}
