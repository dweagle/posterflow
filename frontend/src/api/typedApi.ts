import type { ApiRoutes } from './generated/apiTypes'
import { deleteData, getData, patchData, postData, putData } from './http'

type Route = keyof ApiRoutes
// What a call hands over: the route's path values, query and body, for the ones it has
type Input<R extends Route> = Omit<ApiRoutes[R], 'response'>
// How long a call may take, in milliseconds. Left out, it waits as long as the answer takes
type Limit = { timeout?: number }
type Args<R extends Route> = {} extends Input<R> ? [input?: Input<R> & Limit] : [input: Input<R> & Limit]
type Parts = { path?: Record<string, string | number>; query?: Record<string, unknown>; body?: unknown } & Limit
// The query values a typed route reads, for a caller that builds them up one by one
export type QueryOf<R extends Route> = ApiRoutes[R] extends { query?: infer Q } ? NonNullable<Q> : never
// A route's body with some of its fields narrowed to the values this app sends. Naming a field the body does not have fails the type check
export type Narrowed<Body, Fields extends { [K in keyof Fields]: K extends keyof Body ? unknown : never }> = Omit<Body, keyof Fields> & Fields
// A generated model's fields as a plain object type, which a body that takes rows of anything accepts
export type Plain<Model> = { [K in keyof Model]: Model[K] }

// Calls a typed route. Its name gives the method, the address, what to send and what comes back.
export const api = async <R extends Route>(route: R, ...[input]: Args<R>): Promise<ApiRoutes[R]['response']> => {
  const [method, address] = route.split(' ')
  const { path, query, body, timeout } = (input ?? {}) as Parts
  const url = address.replace(/\{(\w+)\}/g, (_, name: string) => encodeURIComponent(String(path?.[name])))
  const config = query || timeout ? { ...(query && { params: query }), ...(timeout && { timeout }) } : undefined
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
