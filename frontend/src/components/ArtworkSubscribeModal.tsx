import { useState } from 'react'
import { DEFAULT_SYNCED_TYPES, type DriveArtworkType } from '../api/client'
import ArtworkTypePicker from './ArtworkTypePicker'
import Modal from '../components/Modal'

interface ArtworkSubscribeModalProps {
  driveName: string
  /** Only asked when the user hasn't set a "don't ask again" preference. */
  askPriority: boolean
  onCancel: () => void
  onConfirm: (types: DriveArtworkType[], addToPriority: boolean, dontAskPriorityAgain: boolean) => void
}

// Subscribe dialog for artwork drives: pick which artwork types to pull before the first
// (potentially large) download, and answer the Drive Priority question in the same step.
function ArtworkSubscribeModal({ driveName, askPriority, onCancel, onConfirm }: ArtworkSubscribeModalProps) {
  const [types, setTypes] = useState<DriveArtworkType[]>([...DEFAULT_SYNCED_TYPES])
  const [addToPriority, setAddToPriority] = useState(true)
  const [dontAsk, setDontAsk] = useState(false)

  return (
    <Modal onClose={onCancel}>
      <Modal.Header title={<>Subscribe to {driveName}</>} />
      <Modal.Body>
        <div className="form-group">
          <label className="field-label">Artwork to sync</label>
          <ArtworkTypePicker value={types} onChange={setTypes} />
          <small>Only the folders you pick are downloaded. Episode cards are one image per episode, so they start switched off. You can change this later in the drive's settings.</small>
        </div>

        {askPriority && (
          <div className="form-group checkbox-group">
            <label className="checkbox-label">
              <input type="checkbox" checked={addToPriority} onChange={(e) => setAddToPriority(e.target.checked)} />
              Add to Drive Priority
            </label>
            <small>
              Adds this drive to your matching order in Asset Manager → Drive Priority (Artwork). Without it the
              drive syncs but isn't used for matching.
            </small>
            <label className="checkbox-label">
              <input type="checkbox" checked={dontAsk} onChange={(e) => setDontAsk(e.target.checked)} />
              Don't ask again for artwork drives
            </label>
          </div>
        )}
      </Modal.Body>
      <Modal.Footer>
        <button className="btn-secondary" onClick={onCancel}>Cancel</button>
        <button
          className="btn-primary"
          disabled={types.length === 0}
          onClick={() => onConfirm(types, addToPriority, dontAsk)}
        >
          Subscribe
        </button>
      </Modal.Footer>
    </Modal>
  )
}

export default ArtworkSubscribeModal
