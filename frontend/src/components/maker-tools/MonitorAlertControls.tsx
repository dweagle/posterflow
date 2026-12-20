import { useEffect, useRef, useState } from 'react'
import { BellOff, ChevronDown, Clock, RotateCcw } from 'lucide-react'
import type { MonitorAlert, MonitorAlertAction } from '../../api/client'
import { formatDay } from '../../utils/datetime'

type Props = {
  alert: MonitorAlert
  busy: boolean
  onChange: (action: MonitorAlertAction, remindDays?: number) => void
}

const choiceLabel = (days: number) => (days === 7 ? 'A week before' : days === 1 ? 'The day before' : `${days} days before`)

/** On a Monitor premiere with no poster: remind later or dismiss while it counts, restore once it is quiet. */
export default function MonitorAlertControls({ alert, busy, onChange }: Props) {
  const [open, setOpen] = useState(false)
  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  if (alert.state !== 'on') {
    return (
      <>
        <span className="badge badge-grey">
          {alert.state === 'later'
            ? <><Clock size={13} /> Reminds {formatDay(alert.remind_on)}</>
            : <><BellOff size={13} /> Dismissed</>}
        </span>
        <button type="button" className="maker-tmdb-search-btn" disabled={busy} onClick={() => onChange('restore')} title="Count this premiere again, here and in the summary message">
          <RotateCcw size={12} /> Restore
        </button>
      </>
    )
  }

  return (
    <>
      {alert.remind_choices.length > 0 && (
        <div className="monitor-remind-menu" ref={menuRef}>
          <button
            type="button"
            className="maker-tmdb-search-btn"
            aria-haspopup="true"
            aria-expanded={open}
            disabled={busy}
            onClick={() => setOpen((o) => !o)}
            title="Leave this premiere out of the count and the summary message until closer to its date"
          >
            <Clock size={12} /> Remind later <ChevronDown size={12} />
          </button>
          {open && (
            <div className="monitor-remind-menu-pop" role="menu" aria-label="When to be reminded">
              {alert.remind_choices.map((choice) => (
                <button key={choice.days} type="button" role="menuitem" onClick={() => { setOpen(false); onChange('later', choice.days) }}>
                  {choiceLabel(choice.days)}
                  <small>{formatDay(choice.on)}</small>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      <button type="button" className="maker-tmdb-search-btn" disabled={busy} onClick={() => onChange('dismiss')} title="Leave this premiere out of the count and the summary message">
        <BellOff size={12} /> Dismiss
      </button>
    </>
  )
}
