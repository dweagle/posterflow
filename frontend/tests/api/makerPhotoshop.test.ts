import { describe, expect, it } from 'vitest'
import { enqueuePhotoshopOpen } from '../../src/api/makerTools'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the Photoshop queue call sends', () => {
  it('queues an exported PSD by its file name, style and name', async () => {
    requests.answer = { queued: true, pending: 1 }
    expect(await enqueuePhotoshopOpen('Show (2020) {tmdb-1}.psd', 'MM2K', 'Show (2020) {tmdb-1}')).toBeUndefined()

    expect(requests.sent).toEqual([{
      call: 'post /api/maker-tools/photoshop-queue',
      body: { filename: 'Show (2020) {tmdb-1}.psd', style: 'MM2K', name: 'Show (2020) {tmdb-1}' },
    }])
  })
})
