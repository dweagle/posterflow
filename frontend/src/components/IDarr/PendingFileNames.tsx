import { useState } from 'react'
import { PENDING_FILES_SHOWN, pendingFilesToShow } from '../../utils/idarrPendingFiles'

type PendingFileNamesProps = {
  names: string[] | null | undefined
}

// A pending title's file names: a few, with a link that opens the rest
function PendingFileNames({ names }: PendingFileNamesProps) {
  const [open, setOpen] = useState(false)
  const files = pendingFilesToShow(names, open ? Infinity : PENDING_FILES_SHOWN)
  if (files.shown.length === 0) {
    return null
  }
  const hasMore = open ? files.shown.length > PENDING_FILES_SHOWN : files.more > 0
  return (
    <ul className="pending-file-names">
      {files.shown.map((name) => <li key={name}>{name}</li>)}
      {hasMore && (
        <li>
          <button type="button" className="btn-link" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? 'Show less' : `+${files.more} more`}
          </button>
        </li>
      )}
    </ul>
  )
}

export default PendingFileNames
