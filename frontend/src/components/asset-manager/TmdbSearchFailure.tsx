import { AlertCircle } from 'lucide-react'

type TmdbSearchFailureProps = {
  reason: string
  // Shown as a Try again button where the search has no bar of its own to run it from
  onRetry?: () => void
  className?: string
}

// The line a failed TMDB search shows in place of its results
export default function TmdbSearchFailure({ reason, onRetry, className }: TmdbSearchFailureProps) {
  return (
    <div className={`tmdb-candidates-warning${className ? ` ${className}` : ''}`} role="alert">
      <AlertCircle size={14} className="no-shrink" />
      <span className="flex-1">{reason}</span>
      {onRetry && (
        <button type="button" className="btn-secondary btn-sm no-shrink" onClick={onRetry}>Try again</button>
      )}
    </div>
  )
}
