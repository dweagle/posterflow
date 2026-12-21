import { describe, expect, it } from 'vitest'
import { completeClaim, uploadClaimExports, uploadClaimFiles } from '../../src/api/community'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

const ID = '11111111-2222-3333-4444-555555555555'
const result = { posted: 2, messages: 1, idarr: 0, drive: '', idarr_job: null, warnings: [], did: 'posted 2 posters to Dark (2017)' }

describe('what the upload and complete calls for a claimed request send', () => {
  it('names the exports to upload, what Upload is set to and the Discord login', async () => {
    requests.answer = result
    const files = [
      { source: 'cl2k', name: 'Dark (2017) {tmdb-70523}.jpg', mtime: 5, selected: true },
      { source: 'poster', name: 'Dark (2017) {tmdb-70523} - Season 1.jpg' },
    ]
    expect(await uploadClaimExports('requests', ID, files, { action: 'discord_idarr', drive: 'scope:tok-two' }, 'my-token')).toEqual(result)

    expect(requests.sent).toEqual([{
      call: `post /api/maker-tools/community/requests/${ID}/upload`,
      body: {
        files: [{ source: 'cl2k', name: 'Dark (2017) {tmdb-70523}.jpg' }, { source: 'poster', name: 'Dark (2017) {tmdb-70523} - Season 1.jpg' }],
        action: 'discord_idarr', drive: 'scope:tok-two', token: 'my-token',
      },
    }])
  })

  it('says which part of a larger upload it is, and sends an empty drive and login as empty', async () => {
    await uploadClaimExports('list-items', ID, [{ source: 'cl2k', name: 'a.jpg' }], { action: 'discord', drive: null }, null, { batch: 'abcdef0123456789', part: 2, of: 3 })

    expect(requests.sent).toEqual([{
      call: `post /api/maker-tools/community/list-items/${ID}/upload`,
      body: { files: [{ source: 'cl2k', name: 'a.jpg' }], action: 'discord', drive: null, token: null, batch: 'abcdef0123456789', part: 2, of: 3 },
    }])
  })

  it('sends files from this computer as a form, by a hand-written address', async () => {
    requests.answer = result
    const file = new File(['x'], 'mine.jpg', { type: 'image/jpeg' })
    expect(await uploadClaimFiles('requests', ID, [file], { action: 'idarr', drive: 'scope:tok-one' }, 'my-token', { batch: 'abcdef0123456789', part: 1, of: 2 })).toEqual(result)

    expect(requests.sent.map((request) => request.call)).toEqual([`post /api/maker-tools/community/requests/${ID}/upload-files`])
    const form = requests.sent[0].body as FormData
    expect([...form.entries()].map(([key, value]) => [key, value instanceof File ? value.name : value])).toEqual([
      ['action', 'idarr'], ['drive', 'scope:tok-one'], ['token', 'my-token'], ['batch', 'abcdef0123456789'], ['part', '1'], ['of', '2'], ['files', 'mine.jpg'],
    ])
  })

  it('marks a claim complete with the Discord login and hands back the community service\'s answer', async () => {
    const answer = { ok: true, status: 'fulfilled', claimed_by: 'maker', fulfilled_by: 'maker' }
    requests.answer = answer
    expect(await completeClaim('list-items', ID, 'my-token')).toEqual(answer)

    expect(requests.sent).toEqual([{ call: `post /api/maker-tools/community/list-items/${ID}/complete`, body: { token: 'my-token' } }])
  })
})
