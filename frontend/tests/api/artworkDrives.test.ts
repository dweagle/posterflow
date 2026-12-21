import { describe, expect, it } from 'vitest'
import {
  createCustomArtworkDrive, deleteArtworkDrive, getArtworkDrivePriority, getArtworkDrives, reloadArtworkDrives, saveArtworkDrivePriority,
  subscribeArtworkDrive, syncAllArtworkDrives, syncArtworkDrive, unsubscribeArtworkDrive, updateArtworkDrive,
} from '../../src/api/artwork_drives'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the artwork drive calls send', () => {
  it('lists the drives and reloads the list with nothing else', async () => {
    requests.answer = [{ id: 1 }]
    expect(await getArtworkDrives()).toEqual([{ id: 1 }])
    requests.answer = { success: true, added: 1 }
    expect(await reloadArtworkDrives()).toEqual({ success: true, added: 1 })

    expect(requests.sent).toEqual([
      { call: 'get /api/artwork-drives/', body: undefined },
      { call: 'post /api/artwork-drives/reload', body: undefined },
    ])
  })

  it('subscribes to a drive with the types picked, or none named', async () => {
    requests.answer = { message: 'Subscribed to A' }
    expect(await subscribeArtworkDrive(3)).toEqual({ message: 'Subscribed to A' })
    await subscribeArtworkDrive(3, true, ['logo', 'card'])

    expect(requests.sent).toEqual([
      { call: 'post /api/artwork-drives/3/subscribe?add_to_priority=false', body: { synced_types: null } },
      { call: 'post /api/artwork-drives/3/subscribe?add_to_priority=true', body: { synced_types: ['logo', 'card'] } },
    ])
  })

  it('unsubscribes from a drive with nothing else', async () => {
    requests.answer = { message: 'Unsubscribed from A' }
    expect(await unsubscribeArtworkDrive(3)).toEqual({ message: 'Unsubscribed from A' })

    expect(requests.sent).toEqual([{ call: 'post /api/artwork-drives/3/unsubscribe', body: undefined }])
  })

  it('changes a drive with only the fields handed over', async () => {
    requests.answer = { id: 3 }
    expect(await updateArtworkDrive(3, { custom_path: null, synced_types: ['card'] })).toEqual({ id: 3 })

    expect(requests.sent).toEqual([{ call: 'patch /api/artwork-drives/3', body: { custom_path: null, synced_types: ['card'] } }])
  })

  it('adds an own drive with what was filled in', async () => {
    requests.answer = { id: 9 }
    expect(await createCustomArtworkDrive({ name: 'Mine', custom_path: '/artwork/mine', sync_enabled: false })).toEqual({ id: 9 })

    expect(requests.sent).toEqual([
      { call: 'post /api/artwork-drives/custom', body: { name: 'Mine', custom_path: '/artwork/mine', sync_enabled: false } },
    ])
  })

  it('deletes a drive, always confirmed, with its files only when told to', async () => {
    requests.answer = { message: 'Deleted A' }
    expect(await deleteArtworkDrive(3)).toEqual({ message: 'Deleted A' })
    await deleteArtworkDrive(3, true)

    expect(requests.sent).toEqual([
      { call: 'delete /api/artwork-drives/3?delete_files=false&confirm=true', body: undefined },
      { call: 'delete /api/artwork-drives/3?delete_files=true&confirm=true', body: undefined },
    ])
  })

  it('starts a sync of one drive or of all of them', async () => {
    requests.answer = { job_id: 5, message: 'Sync started for A' }
    expect(await syncArtworkDrive(3)).toEqual({ job_id: 5, message: 'Sync started for A' })
    expect(await syncAllArtworkDrives()).toEqual({ job_id: 5, message: 'Sync started for A' })

    expect(requests.sent).toEqual([
      { call: 'post /api/artwork-drives/3/sync', body: undefined },
      { call: 'post /api/artwork-drives/sync-all', body: undefined },
    ])
  })

  it('reads and saves the priority order', async () => {
    requests.answer = { drive_ids: [3, 1] }
    expect(await getArtworkDrivePriority()).toEqual({ drive_ids: [3, 1] })
    requests.answer = { success: true }
    expect(await saveArtworkDrivePriority([3, 1])).toEqual({ success: true })

    expect(requests.sent).toEqual([
      { call: 'get /api/artwork-drives/priority', body: undefined },
      { call: 'post /api/artwork-drives/priority', body: { drive_ids: [3, 1] } },
    ])
  })
})
