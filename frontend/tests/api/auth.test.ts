import { describe, expect, it } from 'vitest'
import { clearAppPassword, getAuthStatus, setAppPassword, verifyPassword } from '../../src/api/auth'
import { recordRequests } from './sentRequests'

const requests = recordRequests()

describe('what the app password calls send', () => {
  it('reads whether a password is set and checks one', async () => {
    requests.answer = { password_set: true }
    expect(await getAuthStatus()).toEqual({ password_set: true })

    requests.answer = { valid: false }
    expect(await verifyPassword('not it')).toEqual({ valid: false })

    expect(requests.sent).toEqual([
      { call: 'get /api/auth/status', body: undefined },
      { call: 'post /api/auth/verify', body: { password: 'not it' } },
    ])
  })

  it('sets, changes and removes the password', async () => {
    requests.answer = { message: 'Password set successfully' }
    expect(await setAppPassword('', 'first')).toEqual({ message: 'Password set successfully' })
    await setAppPassword('first', 'second')

    requests.answer = { message: 'Password removed successfully' }
    expect(await clearAppPassword('second')).toEqual({ message: 'Password removed successfully' })

    expect(requests.sent).toEqual([
      { call: 'post /api/auth/set', body: { current_password: '', new_password: 'first' } },
      { call: 'post /api/auth/set', body: { current_password: 'first', new_password: 'second' } },
      { call: 'post /api/auth/clear', body: { current_password: 'second' } },
    ])
  })
})
