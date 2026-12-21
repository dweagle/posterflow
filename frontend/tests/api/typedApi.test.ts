import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import client from '../../src/api/http'
import { api } from '../../src/api/typedApi'

type Sent = { call: string; data: unknown; params: unknown }

// The tests call made-up routes, which the types would refuse
const call = api as unknown as (route: string, input?: unknown) => Promise<unknown>

const originalAdapter = client.defaults.adapter
let sent: Sent[] = []
let limits: unknown[] = []

beforeEach(() => {
  sent = []
  limits = []
  client.defaults.adapter = async (config) => {
    limits.push(config.timeout)
    sent.push({ call: `${config.method} ${config.url}`, data: config.data, params: config.params })
    return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config }
  }
})

afterEach(() => {
  client.defaults.adapter = originalAdapter
})

describe('api', () => {
  it.each(['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])('sends a %s route by its method and hands back the answer', async (method) => {
    expect(await call(`${method} /api/things`)).toEqual({ ok: true })

    expect(sent).toEqual([{ call: `${method.toLowerCase()} /api/things`, data: undefined, params: undefined }])
  })

  it('fills the address from the path values, escaped', async () => {
    await call('GET /api/things/{name}/parts/{part_id}', { path: { name: 'a b/c', part_id: 4 } })

    expect(sent[0].call).toBe('get /api/things/a%20b%2Fc/parts/4')
  })

  it('sends the query and the body', async () => {
    await call('PATCH /api/things/{thing_id}', { path: { thing_id: 7 }, query: { force: true }, body: { name: 'x' } })

    expect(sent).toEqual([{ call: 'patch /api/things/7', data: JSON.stringify({ name: 'x' }), params: { force: true } }])
  })

  it('gives a call its time limit, with or without a query, and none when it names none', async () => {
    await call('POST /api/things', { body: { name: 'x' }, timeout: 5000 })
    await call('GET /api/things', { query: { force: true }, timeout: 250 })
    await call('GET /api/things', { query: { force: true } })

    expect(limits).toEqual([5000, 250, 0])
    expect(sent.map((request) => request.params)).toEqual([undefined, { force: true }, { force: true }])
  })

  it('refuses a route whose method it cannot send', async () => {
    await expect(call('HEAD /api/things')).rejects.toThrow('No way to call HEAD /api/things')

    expect(sent).toEqual([])
  })
})
