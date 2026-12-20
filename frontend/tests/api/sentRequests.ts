import { afterEach, beforeEach } from 'vitest'
import client from '../../src/api/http'

export type SentRequest = { call: string; body: unknown }

// The address with its query spelled one way, however the caller encoded it
const spelledOneWay = (address: string): string => {
  const [path, query] = address.split('?')
  return query ? `${path}?${new URLSearchParams(query).toString()}` : path
}

// Stands in for the network in a test file. Keeps each request as "method /address?query" with its body, and answers with `answer`.
export function recordRequests(): { sent: SentRequest[]; answer: unknown } {
  const requests: { sent: SentRequest[]; answer: unknown } = { sent: [], answer: undefined }
  const original = client.defaults.adapter

  beforeEach(() => {
    requests.sent = []
    requests.answer = undefined
    client.defaults.adapter = async (config) => {
      const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data
      requests.sent.push({ call: `${config.method} ${spelledOneWay(client.getUri({ ...config, baseURL: '' }))}`, body })
      return { data: requests.answer, status: 200, statusText: 'OK', headers: {}, config }
    }
  })

  afterEach(() => {
    client.defaults.adapter = original
  })

  return requests
}
