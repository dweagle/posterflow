import { describe, expect, it } from 'vitest'
import { saveBackupToLocation } from '../../src/api/maintenance'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the backup save sends', () => {
  it('asks for a backup in the backup location, with nothing else', async () => {
    const saved = { message: 'Backup saved to /config/backups/posterflow_backup_20261220_190000.zip', path: '/config/backups/posterflow_backup_20261220_190000.zip' }
    requests.answer = saved
    expect(await saveBackupToLocation()).toEqual(saved)

    expect(requests.sent).toEqual([{ call: 'post /api/backup/save', body: undefined }])
  })
})
