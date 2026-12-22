import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AxiosAdapter } from 'axios'
import client, { AUTH_TOKEN_STORAGE_KEY, downloadFile, isNewerVersion, NEW_VERSION_EVENT } from '../../src/api/http'

describe('isNewerVersion', () => {
  it('is true only when the candidate is strictly newer', () => {
    expect(isNewerVersion('0.15.1', '0.15.0')).toBe(true)
    expect(isNewerVersion('0.16.0', '0.15.9')).toBe(true)
    expect(isNewerVersion('1.0.0', '0.99.99')).toBe(true)
    expect(isNewerVersion('0.15.0', '0.15.1')).toBe(false)
    expect(isNewerVersion('0.15.1', '0.15.1')).toBe(false)
    expect(isNewerVersion('0.14.9', '0.15.0')).toBe(false)
  })

  it('tolerates a v prefix, short strings, and junk', () => {
    expect(isNewerVersion('v0.15.1', '0.15.0')).toBe(true)
    expect(isNewerVersion('0.15', '0.15.0')).toBe(false)
    expect(isNewerVersion('0.15.1', 'v0.15.1')).toBe(false)
    expect(isNewerVersion('garbage', '0.15.0')).toBe(false)
    expect(isNewerVersion('', '0.15.0')).toBe(false)
  })
})

describe('X-App-Version response interceptor', () => {
  const bundle = __APP_VERSION__
  const [major] = bundle.split('.').map(Number)
  const newer = `${major + 1}.0.0`
  const older = '0.0.0'

  const originalAdapter = client.defaults.adapter
  let clock = 1_700_000_000_000

  const respondWith = (version: string | null) => {
    const adapter: AxiosAdapter = async (config) => ({
      data: {},
      status: 200,
      statusText: 'OK',
      headers: version === null ? {} : { 'x-app-version': version },
      config,
    })
    client.defaults.adapter = adapter
  }

  const listen = () => {
    const seen: string[] = []
    const handler = (e: Event) => seen.push((e as CustomEvent<string>).detail)
    window.addEventListener(NEW_VERSION_EVENT, handler)
    return { seen, stop: () => window.removeEventListener(NEW_VERSION_EVENT, handler) }
  }

  beforeEach(() => {
    // Step past the 30s dispatch throttle so each test starts fresh
    clock += 60_000
    vi.useFakeTimers()
    vi.setSystemTime(clock)
  })

  afterEach(() => {
    client.defaults.adapter = originalAdapter
    vi.useRealTimers()
  })

  it('sanity: the derived fixtures sit on either side of the bundle version', () => {
    expect(isNewerVersion(newer, bundle)).toBe(true)
    expect(isNewerVersion(older, bundle)).toBe(false)
  })

  it('stays quiet when a cached response replays the pre-update version', async () => {
    respondWith(older)
    const { seen, stop } = listen()
    await client.get('/api/anything')
    stop()
    expect(seen).toEqual([])
  })

  it('stays quiet when the server matches the bundle', async () => {
    respondWith(bundle)
    const { seen, stop } = listen()
    await client.get('/api/anything')
    stop()
    expect(seen).toEqual([])
  })

  it('stays quiet when the header is absent', async () => {
    respondWith(null)
    const { seen, stop } = listen()
    await client.get('/api/anything')
    stop()
    expect(seen).toEqual([])
  })

  it('fires once with the server version when the server is newer', async () => {
    respondWith(newer)
    const { seen, stop } = listen()
    await client.get('/api/anything')
    await client.get('/api/anything')
    stop()
    expect(seen).toEqual([newer])
  })
})

describe('downloadFile', () => {
  const originalAdapter = client.defaults.adapter
  let saved: { name: string; auth: unknown }[] = []
  let click: ReturnType<typeof vi.spyOn>

  const serve = (disposition?: string) => {
    const adapter: AxiosAdapter = async (config) => {
      saved.push({ name: '', auth: config.headers?.Authorization })
      return { data: new Blob(['x']), status: 200, statusText: 'OK', headers: disposition ? { 'content-disposition': disposition } : {}, config }
    }
    client.defaults.adapter = adapter
  }

  beforeEach(() => {
    saved = []
    localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, 'pw')
    vi.stubGlobal('URL', { ...URL, createObjectURL: () => 'blob:x', revokeObjectURL: () => undefined })
    click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      saved[saved.length - 1].name = this.download
    })
  })

  afterEach(() => {
    client.defaults.adapter = originalAdapter
    localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY)
    click.mockRestore()
    vi.unstubAllGlobals()
  })

  it('sends the app password and saves under the server name', async () => {
    serve("attachment; filename*=UTF-8''Show%20%282020%29%20-%20logo.png")
    await downloadFile('/api/artwork-finder/tmdb-download?path=/a.png', { fallbackName: 'a.png' })
    expect(saved).toEqual([{ name: 'Show (2020) - logo.png', auth: 'Bearer pw' }])
  })

  const steinsGate = 'Steins;Gate The Movie - Load Region of Déjà Vu (2013) {tmdb-225745} {imdb-tt2967286}'

  it('keeps a quoted name whole past a semicolon', async () => {
    serve(`attachment; filename="${steinsGate}.psd"`)
    await downloadFile('/api/anything')
    expect(saved[0].name).toBe(`${steinsGate}.psd`)
  })

  it('takes the full UTF-8 name over the plain one sent beside it', async () => {
    serve("attachment; filename=\"Amlie (2001) {tmdb-194} - logo.png\"; filename*=UTF-8''Am%C3%A9lie%20%282001%29%20%7Btmdb-194%7D%20-%20logo.png")
    await downloadFile('/api/anything')
    expect(saved[0].name).toBe('Amélie (2001) {tmdb-194} - logo.png')
  })

  it('keeps a name sent both ways whole past a semicolon', async () => {
    const plain = steinsGate.replace('Déjà', 'Dj')
    serve(`attachment; filename="${plain}.jpg"; filename*=UTF-8''${encodeURIComponent(`${steinsGate}.jpg`)}`)
    await downloadFile('/api/anything')
    expect(saved[0].name).toBe(`${steinsGate}.jpg`)
  })

  it('uses the plain name when the UTF-8 one is badly encoded', async () => {
    serve("attachment; filename=\"Show (2020).jpg\"; filename*=UTF-8''Show%E0%A4%A")
    await downloadFile('/api/anything')
    expect(saved[0].name).toBe('Show (2020).jpg')
  })

  it('reads a plain name as written, percent signs included', async () => {
    serve('attachment; filename="Top 5%25 (2020).jpg"')
    await downloadFile('/api/anything')
    expect(saved[0].name).toBe('Top 5%25 (2020).jpg')
  })

  it('reads a name sent without quotes', async () => {
    serve('attachment; filename=asset_upload_cache_export.json')
    await downloadFile('/api/anything')
    expect(saved[0].name).toBe('asset_upload_cache_export.json')
  })

  it('lets a forced name win over the server name', async () => {
    serve('attachment; filename="server.log"')
    await downloadFile('/api/job-logs/workflow/run.log/download', { name: 'run.log' })
    expect(saved[0].name).toBe('run.log')
  })

  it('falls back when the server names nothing', async () => {
    serve()
    await downloadFile('/api/posterflow/asset-upload/upload-cache/export', { fallbackName: 'asset_upload_cache_export.json' })
    expect(saved[0].name).toBe('asset_upload_cache_export.json')
  })

  it('rejects on a refused request, so the caller can say so', async () => {
    client.defaults.adapter = async (config) => Promise.reject(Object.assign(new Error('401'), { config, response: { status: 401 } }))
    await expect(downloadFile('/api/job-logs/workflow/run.log/download')).rejects.toThrow('401')
    expect(click).not.toHaveBeenCalled()
  })
})
