import type { ApiRoutes } from './generated/apiTypes'
import { deleteData, getData, patchData, postData, putData } from './http'

type Route = keyof ApiRoutes
// What a call hands over: the route's path values, query and body, for the ones it has
type Input<R extends Route> = Omit<ApiRoutes[R], 'response'>
type Args<R extends Route> = {} extends Input<R> ? [input?: Input<R>] : [input: Input<R>]
type Parts = { path?: Record<string, string | number>; query?: Record<string, unknown>; body?: unknown }

// Calls a typed route. Its name gives the method, the address, what to send and what comes back.
export const api = async <R extends Route>(route: R, ...[input]: Args<R>): Promise<ApiRoutes[R]['response']> => {
  const [method, address] = route.split(' ')
  const { path, query, body } = (input ?? {}) as Parts
  const url = address.replace(/\{(\w+)\}/g, (_, name: string) => encodeURIComponent(String(path?.[name])))
  const config = query ? { params: query } : undefined
  switch (method) {
    case 'GET':
      return getData(url, config)
    case 'POST':
      return postData(url, body, config)
    case 'PUT':
      return putData(url, body, config)
    case 'PATCH':
      return patchData(url, body, config)
    case 'DELETE':
      return deleteData(url, config)
    default:
      throw new Error(`No way to call ${route}`)
  }
}
