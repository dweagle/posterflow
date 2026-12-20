import { describe, expect, it } from 'vitest'
import client from '../../src/api/http'
import { checkSetupComplete } from '../../src/api/settings'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the setup check sends', () => {
  it('asks whether setup is done and hands back the answer', async () => {
    requests.answer = { setup_complete: true }
    expect(await checkSetupComplete()).toBe(true)

    requests.answer = { setup_complete: false }
    expect(await checkSetupComplete()).toBe(false)

    const asked = { call: 'get /api/setup/status', body: undefined }
    expect(requests.sent).toEqual([asked, asked])
  })

  it('takes a check that fails as setup not done', async () => {
    client.defaults.adapter = async () => {
      throw new Error('no answer')
    }

    expect(await checkSetupComplete()).toBe(false)
  })
})
