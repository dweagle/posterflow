import axios, { type AxiosRequestConfig } from 'axios'

export const AUTH_TOKEN_STORAGE_KEY = 'posterflow.auth.token'

export const getApiUrl = () => {
  if (import.meta.env.VITE_API_URL) {
    return import.meta.env.VITE_API_URL
  }

  return window.location.origin
}

export const API_URL = getApiUrl()

const client = axios.create({
  baseURL: API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Inject the stored auth token into every request
client.interceptors.request.use((config) => {
  const token = localStorage.getItem(AUTH_TOKEN_STORAGE_KEY)
  if (token) {
    config.headers = config.headers ?? {}
    config.headers['Authorization'] = `Bearer ${token}`
  }
  return config
})

// Fired when the server reports a newer version than this bundle was built as
export const NEW_VERSION_EVENT = 'app:new-version'
let lastVersionDispatch = 0

// "0.15.1" -> [0, 15, 1]; non-numeric parts count as 0 so odd strings never throw
const parseVersion = (v: string): number[] =>
  v.replace(/^v/, '').split('.').slice(0, 3).map((part) => parseInt(part, 10) || 0)

export const isNewerVersion = (candidate: string, current: string): boolean => {
  const a = parseVersion(candidate)
  const b = parseVersion(current)
  for (let i = 0; i < 3; i++) {
    const x = a[i] ?? 0
    const y = b[i] ?? 0
    if (x !== y) return x > y
  }
  return false
}

// On 401 responses, signal the app to show the lock screen. On every response,
// signal the update banner when the server's X-App-Version is newer than the baked-in
// bundle version (throttled — one event per 30s is plenty). Newer, not merely different:
// the browser replays cached API responses still stamped with the pre-update version.
client.interceptors.response.use(
  (response) => {
    const serverVersion = response.headers?.['x-app-version']
    if (
      typeof serverVersion === 'string' && serverVersion &&
      isNewerVersion(serverVersion, __APP_VERSION__) &&
      Date.now() - lastVersionDispatch > 30_000
    ) {
      lastVersionDispatch = Date.now()
      window.dispatchEvent(new CustomEvent(NEW_VERSION_EVENT, { detail: serverVersion }))
    }
    return response
  },
  (error) => {
    if (error.response?.status === 401) {
      window.dispatchEvent(new CustomEvent('auth:unauthorized'))
    }
    return Promise.reject(error)
  }
)

/**
 * Call this after the user successfully unlocks the app (or clears the password).
 * Pass null to remove the token from storage and headers.
 */
export const setAuthToken = (token: string | null): void => {
  if (token) {
    localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token)
  } else {
    localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY)
  }
}

export const getData = async <T>(url: string, config?: AxiosRequestConfig): Promise<T> => {
  const response = await client.get<T>(url, config)
  return response.data
}

export const postData = async <T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> => {
  const response = await client.post<T>(url, data, config)
  return response.data
}

export const putData = async <T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> => {
  const response = await client.put<T>(url, data, config)
  return response.data
}

export const patchData = async <T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> => {
  const response = await client.patch<T>(url, data, config)
  return response.data
}

export const deleteData = async <T>(url: string, config?: AxiosRequestConfig): Promise<T> => {
  const response = await client.delete<T>(url, config)
  return response.data
}

// The file name a Content-Disposition header carries: the UTF-8 form when there is one, else the plain one.
export const dispositionFilename = (header: unknown): string | undefined => {
  const value = typeof header === 'string' ? header : ''
  const encoded = /filename\*\s*=\s*UTF-8''([^;\s]+)/i.exec(value)
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1])
    } catch {
      // badly encoded, so the plain name is the one to use
    }
  }
  // A quoted name runs to its closing quote, so a semicolon inside it is part of the name.
  const plain = /filename\s*=\s*(?:"([^"]*)"|([^;]+))/i.exec(value)
  return (plain?.[1] ?? plain?.[2])?.trim() || undefined
}

// Fetch a file through the client, so the app password goes with it, and save it.
// `name` forces the saved name; otherwise the server's name is used, then `fallbackName`.
export const downloadFile = async (url: string, opts: { name?: string; fallbackName?: string } = {}): Promise<void> => {
  const resp = await client.get<Blob>(url, { responseType: 'blob' })
  const filename = opts.name ?? dispositionFilename(resp.headers?.['content-disposition']) ?? opts.fallbackName ?? 'download'
  const objectUrl = URL.createObjectURL(resp.data)
  const a = document.createElement('a')
  a.href = objectUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(objectUrl)
}

export default client
