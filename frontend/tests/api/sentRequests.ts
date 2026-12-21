import { afterEach, beforeEach } from 'vitest'
import client from '../../src/api/http'

export type SentRequest = { call: string; body: unknown; timeout?: number }

// The address with its query spelled one way, however the caller encoded it
const spelledOneWay = (address: string): string => {
  const [path, query] = address.split('?')
  return query ? `${path}?${new URLSearchParams(query).toString()}` : path
}

// Stands in for the network in a test file. Keeps each request as "method /address?query" with its body and, when it has one, its time limit. Answers with `answer`.
export function recordRequests(): { sent: SentRequest[]; answer: unknown } {
  const requests: { sent: SentRequest[]; answer: unknown } = { sent: [], answer: undefined }
  const original = client.defaults.adapter

  beforeEach(() => {
    requests.sent = []
    requests.answer = undefined
    client.defaults.adapter = async (config) => {
      const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data
      const limit = config.timeout ? { timeout: config.timeout } : {}
      requests.sent.push({ call: `${config.method} ${spelledOneWay(client.getUri({ ...config, baseURL: '' }))}`, body, ...limit })
      return { data: requests.answer, status: 200, statusText: 'OK', headers: {}, config }
    }
  })

  afterEach(() => {
    client.defaults.adapter = original
  })

  return requests
}
