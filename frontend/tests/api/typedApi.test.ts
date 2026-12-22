import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import client from '../../src/api/http'
import { api } from '../../src/api/typedApi'

type Sent = { call: string; data: unknown; params: unknown }
type Field = [name: string, value: string | { file: string; text: string }]

// The tests call made-up routes, which the types would refuse
const call = api as unknown as (route: string, input?: unknown) => Promise<unknown>

const originalAdapter = client.defaults.adapter
let sent: Sent[] = []
let limits: unknown[] = []
let sentAs: unknown[] = []

// A sent form's fields in order, a file as its name and what it holds
const fieldsOf = async (data: unknown): Promise<Field[]> => {
  expect(data).toBeInstanceOf(FormData)
  const fields: Field[] = []
  for (const [name, value] of (data as FormData).entries()) {
    fields.push([name, typeof value === 'string' ? value : { file: value.name, text: await value.text() }])
  }
  return fields
}

beforeEach(() => {
  sent = []
  limits = []
  sentAs = []
  client.defaults.adapter = async (config) => {
    limits.push(config.timeout)
    sentAs.push(config.headers.getContentType())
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

  it('sends a form field by field: a file as a file, a list one at a time, a number as text, and nothing for a field left out', async () => {
    const first = new File(['one'], 'a.jpg', { type: 'image/jpeg' })
    const second = new File(['two'], 'b.png', { type: 'image/png' })

    await call('POST /api/things/{thing_id}/files', {
      path: { thing_id: 7 }, query: { force: true }, form: { level: 3, note: '', tag: null, drive: undefined, on: false, files: [first, second] },
    })

    expect(sent[0].call).toBe('post /api/things/7/files')
    expect(sent[0].params).toEqual({ force: true })
    expect(await fieldsOf(sent[0].data)).toEqual([
      ['level', '3'], ['note', ''], ['on', 'false'], ['files', { file: 'a.jpg', text: 'one' }], ['files', { file: 'b.png', text: 'two' }],
    ])
    expect(String(sentAs[0])).toMatch(/^multipart\/form-data/)
  })

  it('sends a file that is the whole body as it is, under the name in the address', async () => {
    const file = new File(['psd bytes'], 'local name.psd')

    await call('PUT /api/things/{filename}', { path: { filename: 'Dune (2021).psd' }, file })

    expect(sent[0].call).toBe('put /api/things/Dune%20(2021).psd')
    expect(sent[0].data).toBe(file)
    expect(sentAs[0]).toBe('application/octet-stream')
  })

  it('still sends a body as JSON', async () => {
    await call('POST /api/things', { body: { name: 'x' } })

    expect(sent[0].data).toBe(JSON.stringify({ name: 'x' }))
    expect(sentAs).toEqual(['application/json'])
  })

  it('refuses a route whose method it cannot send', async () => {
    await expect(call('HEAD /api/things')).rejects.toThrow('No way to call HEAD /api/things')

    expect(sent).toEqual([])
  })
})
