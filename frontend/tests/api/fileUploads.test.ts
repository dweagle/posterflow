import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { uploadBorderOverlay } from '../../src/api/assetManager'
import { uploadClaimFiles } from '../../src/api/community'
import client from '../../src/api/http'
import { uploadBackup } from '../../src/api/maintenance'
import { uploadPsdToExportFolder } from '../../src/api/makerTools'
import { importOverlays, readOverlayImport, uploadCustomBadge, uploadOverlayImage } from '../../src/api/overlays'
import { uploadMakerIdarrFiles, uploadServiceAccountJson } from '../../src/api/settings'

// One request: its method and address, what it was sent as, and a form's fields in order with each file by its name
type Sent = { call: string; as: string; fields?: [string, string][]; body?: unknown }

const originalAdapter = client.defaults.adapter
let sent: Sent[] = []
let answer: unknown

const named = (name: string) => new File(['x'], name)

beforeEach(() => {
  sent = []
  answer = undefined
  client.defaults.adapter = async (config) => {
    const form = config.data instanceof FormData
    sent.push({
      call: `${config.method} ${client.getUri({ ...config, baseURL: '' })}`,
      as: String(config.headers.getContentType()).split(';')[0],
      ...(form ? { fields: [...config.data.entries()].map(([name, value]): [string, string] => [name, value instanceof File ? `file ${value.name}` : value]) } : { body: config.data }),
    })
    return { data: answer, status: 200, statusText: 'OK', headers: {}, config }
  }
})

afterEach(() => {
  client.defaults.adapter = originalAdapter
})

describe('what the calls that send a file send', () => {
  it('restores a backup from its file, confirmed', async () => {
    answer = { message: 'Backup restored successfully.', restored_files: { database: true } }
    expect(await uploadBackup(named('backup.zip'))).toEqual(answer)

    expect(sent).toEqual([{ call: 'post /api/backup/?confirm=true', as: 'multipart/form-data', fields: [['file', 'file backup.zip']] }])
  })

  it('sends a service account file and a border frame as the one field of a form', async () => {
    await uploadServiceAccountJson(named('account.json'))
    await uploadBorderOverlay(named('frame.png'))

    expect(sent).toEqual([
      { call: 'post /api/settings/service-account/upload', as: 'multipart/form-data', fields: [['file', 'file account.json']] },
      { call: 'post /api/posterflow/border-replacer/overlays/upload', as: 'multipart/form-data', fields: [['file', 'file frame.png']] },
    ])
  })

  it('adds files to an IDarr sync target by its place, the first one included', async () => {
    answer = { success: true, source_dir: '/srv/posters', uploaded_count: 2, skipped_count: 0, uploaded: ['a.jpg', 'b.png'], skipped: [] }
    expect(await uploadMakerIdarrFiles(0, [named('a.jpg'), named('b.png')])).toEqual(answer)

    expect(sent).toEqual([{
      call: 'post /api/idarr/upload', as: 'multipart/form-data', fields: [['sync_target_index', '0'], ['files', 'file a.jpg'], ['files', 'file b.png']],
    }])
  })

  it('replaces a badge image in the set named, or in none', async () => {
    await uploadOverlayImage('streaming', 'apple tv+', named('mine.png'), 'color')
    await uploadOverlayImage('streaming', 'netflix', named('mine.png'))

    expect(sent).toEqual([
      { call: 'post /api/overlays/images/streaming/apple%20tv%2B?set=color', as: 'multipart/form-data', fields: [['file', 'file mine.png']] },
      { call: 'post /api/overlays/images/streaming/netflix', as: 'multipart/form-data', fields: [['file', 'file mine.png']] },
    ])
  })

  it('sends a custom overlay picture, and a shared file to read or to import from with what was picked', async () => {
    await uploadCustomBadge(named('ribbon.png'))
    await readOverlayImport(named('shared.zip'))
    await importOverlays(named('shared.zip'), [0, 2], ['streaming', 'audio'])
    await importOverlays(named('shared.zip'), [1])

    expect(sent).toEqual([
      { call: 'post /api/overlays/badges', as: 'multipart/form-data', fields: [['file', 'file ribbon.png']] },
      { call: 'post /api/overlays/import/read', as: 'multipart/form-data', fields: [['file', 'file shared.zip']] },
      { call: 'post /api/overlays/import', as: 'multipart/form-data', fields: [['file', 'file shared.zip'], ['overlays', '0,2'], ['images', 'streaming,audio']] },
      { call: 'post /api/overlays/import', as: 'multipart/form-data', fields: [['file', 'file shared.zip'], ['overlays', '1'], ['images', '']] },
    ])
  })

  it('sends a PSD as the whole body, under the name it is to be kept by', async () => {
    const file = named('from my computer.psd')
    await uploadPsdToExportFolder(file, 'Dark (2017) {tmdb-70523}.psd')

    expect(sent).toEqual([{ call: 'put /api/maker-tools/psd-exports/Dark%20(2017)%20%7Btmdb-70523%7D.psd', as: 'application/octet-stream', body: file }])
  })

  it('sends a claimed request\'s files with only what Upload is set to, and the drive, login and part when there are any', async () => {
    const id = '11111111-2222-3333-4444-555555555555'
    await uploadClaimFiles('requests', id, [named('one.jpg'), named('two.jpg')], { action: 'discord', drive: null }, null)
    await uploadClaimFiles('list-items', id, [named('one.jpg')], { action: 'discord_idarr', drive: 'scope:tok' }, 'my-token', { batch: 'abc', part: 2, of: 3 })

    expect(sent).toEqual([
      {
        call: `post /api/maker-tools/community/requests/${id}/upload-files`, as: 'multipart/form-data',
        fields: [['action', 'discord'], ['files', 'file one.jpg'], ['files', 'file two.jpg']],
      },
      {
        call: `post /api/maker-tools/community/list-items/${id}/upload-files`, as: 'multipart/form-data',
        fields: [['action', 'discord_idarr'], ['drive', 'scope:tok'], ['token', 'my-token'], ['batch', 'abc'], ['part', '2'], ['of', '3'], ['files', 'file one.jpg']],
      },
    ])
  })
})
