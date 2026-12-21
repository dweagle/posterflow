import { describe, expect, it } from 'vitest'
import {
  createCustomDrive, deleteDrive, dismissNewDrives, getDrives, getNewDrives, markNewDrivesSeen, reloadDrives, subscribeDrive,
  unsubscribeDrive, updateDrive,
} from '../../src/api/drives'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the drive calls send', () => {
  it('lists the drives and reloads the list with nothing else', async () => {
    requests.answer = [{ id: 1 }]
    expect(await getDrives()).toEqual([{ id: 1 }])
    requests.answer = { success: true, added: 1 }
    expect(await reloadDrives()).toEqual({ success: true, added: 1 })

    expect(requests.sent).toEqual([
      { call: 'get /api/drives/', body: undefined },
      { call: 'post /api/drives/reload', body: undefined },
    ])
  })

  it('subscribes to a drive, joining Poster Priority only when told to', async () => {
    requests.answer = { message: 'Subscribed to A' }
    expect(await subscribeDrive(3)).toEqual({ message: 'Subscribed to A' })
    await subscribeDrive(3, true)

    expect(requests.sent).toEqual([
      { call: 'post /api/drives/3/subscribe?add_to_priority=false', body: undefined },
      { call: 'post /api/drives/3/subscribe?add_to_priority=true', body: undefined },
    ])
  })

  it('unsubscribes from a drive, deleting its files only when told to', async () => {
    requests.answer = { message: 'Unsubscribed from A' }
    expect(await unsubscribeDrive(3)).toEqual({ message: 'Unsubscribed from A' })
    await unsubscribeDrive(3, true)

    expect(requests.sent).toEqual([
      { call: 'post /api/drives/3/unsubscribe?delete_files=false', body: undefined },
      { call: 'post /api/drives/3/unsubscribe?delete_files=true', body: undefined },
    ])
  })

  it('changes a drive with only the fields handed over', async () => {
    requests.answer = { id: 3 }
    expect(await updateDrive(3, { priority: 2, custom_path: null })).toEqual({ id: 3 })

    expect(requests.sent).toEqual([{ call: 'patch /api/drives/3', body: { priority: 2, custom_path: null } }])
  })

  it('adds an own drive with what was filled in', async () => {
    requests.answer = { id: 9 }
    expect(await createCustomDrive({ name: 'Mine', custom_path: '/posters/mine', sync_enabled: false })).toEqual({ id: 9 })

    expect(requests.sent).toEqual([{ call: 'post /api/drives/custom', body: { name: 'Mine', custom_path: '/posters/mine', sync_enabled: false } }])
  })

  it('deletes a drive, always confirmed, with its files only when told to', async () => {
    requests.answer = { message: 'Deleted A' }
    expect(await deleteDrive(3)).toEqual({ message: 'Deleted A' })
    await deleteDrive(3, true)

    expect(requests.sent).toEqual([
      { call: 'delete /api/drives/3?delete_files=false&confirm=true', body: undefined },
      { call: 'delete /api/drives/3?delete_files=true&confirm=true', body: undefined },
    ])
  })

  it('reads the new drives, marks them seen and dismisses them', async () => {
    requests.answer = { poster: [], artwork: [], unseen_count: 0 }
    expect(await getNewDrives()).toEqual({ poster: [], artwork: [], unseen_count: 0 })
    requests.answer = { success: true }
    expect(await markNewDrivesSeen()).toBeUndefined()
    expect(await dismissNewDrives()).toBeUndefined()

    expect(requests.sent).toEqual([
      { call: 'get /api/drives/new', body: undefined },
      { call: 'post /api/drives/new/seen', body: undefined },
      { call: 'post /api/drives/new/dismiss', body: undefined },
    ])
  })
})
