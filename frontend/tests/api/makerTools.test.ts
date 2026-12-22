import { describe, expect, it, vi } from 'vitest'
import { posterLayerNames } from '../../src/api/makerTools'

describe('posterLayerNames (tag → export payload)', () => {
  it('aligns each poster to its tag, blank for untagged', () => {
    const posters = ['/a.jpg', '/b.jpg', '/c.jpg']
    const tags = { '/a.jpg': 's1', '/c.jpg': 's0' }
    expect(posterLayerNames(posters, tags)).toEqual(['s1', '', 's0'])
  })

  it('all untagged → all blank (default title-based names)', () => {
    expect(posterLayerNames(['/a.jpg', '/b.jpg'], {})).toEqual(['', ''])
  })

  it('empty selection → empty list', () => {
    expect(posterLayerNames([], { '/a.jpg': 's1' })).toEqual([])
  })

  it('preserves order so it maps to poster_paths index', () => {
    const posters = ['/x.jpg', '/y.jpg']
    expect(posterLayerNames(posters, { '/y.jpg': 'main', '/x.jpg': 'show' })).toEqual(['show', 'main'])
  })
})

describe('listPosterExports', () => {
  it('sends only the first notes line: the one that names seasons, however long the rest is', async () => {
    const http = (await import('../../src/api/http')).default
    const get = vi.spyOn(http, 'get').mockResolvedValue({ data: { folders: [], files: [], truncated: false, seasons: [1, 2] } })
    try {
      const { listPosterExports } = await import('../../src/api/makerTools')
      await listPosterExports({ tmdb_id: 7, media_type: 'season', notes: 'Seasons: 1, 2\n' + 'please match the earlier seasons '.repeat(400) })
      expect(get.mock.calls[0][1]?.params).toEqual({ tmdb_id: 7, media_type: 'season', notes: 'Seasons: 1, 2' })
    } finally {
      get.mockRestore()
    }
  })
})

describe('getLocalArtworkImageUrl', () => {
  it('is API_URL-prefixed (img tags resolve bare paths against the page origin) and URL-encoded', async () => {
    const { getLocalArtworkImageUrl } = await import('../../src/api/makerTools')
    const { API_URL } = await import('../../src/api/http')
    expect(getLocalArtworkImageUrl('backgrounds/Dune (2021) - background.jpg'))
      .toBe(`${API_URL}/api/artwork-finder/local-image?path=backgrounds%2FDune%20(2021)%20-%20background.jpg&source=folder`)
    // Paths only mean anything against their own root, so the source rides along.
    expect(getLocalArtworkImageUrl('film-square.jpg', 'bundled'))
      .toBe(`${API_URL}/api/artwork-finder/local-image?path=film-square.jpg&source=bundled`)
    expect(API_URL).not.toBe('')
  })
})

describe('defaultTextLogoFields', () => {
  it('uppercases the title, strips a trailing "Collection", and starts the suffix off', async () => {
    const { defaultTextLogoFields } = await import('../../src/api/makerTools')
    expect(defaultTextLogoFields({ title: 'James Bond Collection' }))
      .toEqual({ top: '', main: 'JAMES BOND', suffix: '' })
    expect(defaultTextLogoFields({ title: 'Dune' }))
      .toEqual({ top: '', main: 'DUNE', suffix: '' })
    expect(defaultTextLogoFields({ title: 'Collection' }).main).toBe('COLLECTION')
  })

  it('keeps the whole title on the main line — no auto-split to the top', async () => {
    const { defaultTextLogoFields } = await import('../../src/api/makerTools')
    expect(defaultTextLogoFields({ title: 'The Lord of the Rings Collection' }))
      .toEqual({ top: '', main: 'THE LORD OF THE RINGS', suffix: '' })
    expect(defaultTextLogoFields({ title: 'Star Wars: The Force Awakens' }))
      .toEqual({ top: '', main: 'STAR WARS: THE FORCE AWAKENS', suffix: '' })
  })
})

describe('reminderMatchesItem', () => {
  const base = {
    id: 1, kind: 'poster' as const, media_type: 'tv' as const, tmdb_id: 10, tvdb_id: null, imdb_id: null,
    title: 'Tulsa King', year: '2022', poster_url: null, homepage: null, note: '', created_at: null, updated_at: null,
  }

  it('matches on TMDB id within the same kind and media type', async () => {
    const { reminderMatchesItem } = await import('../../src/api/makerTools')
    const item = { tmdb_id: 10, media_type: 'tv' as const, title: 'Other', year: '' }
    expect(reminderMatchesItem(base, 'poster', item)).toBe(true)
    expect(reminderMatchesItem(base, 'artwork', item)).toBe(false)
    expect(reminderMatchesItem(base, 'poster', { ...item, media_type: 'movie' })).toBe(false)
    expect(reminderMatchesItem(base, 'poster', { ...item, tmdb_id: 11 })).toBe(false)
  })

  it('falls back to title + year only when neither side has a TMDB id', async () => {
    const { reminderMatchesItem } = await import('../../src/api/makerTools')
    const idless = { ...base, tmdb_id: null }
    expect(reminderMatchesItem(idless, 'poster', { tmdb_id: 0, media_type: 'tv', title: 'tulsa king', year: '2022' })).toBe(true)
    expect(reminderMatchesItem(idless, 'poster', { tmdb_id: 0, media_type: 'tv', title: 'Tulsa King', year: '2023' })).toBe(false)
    // An id on one side only never matches by title — that would fuse two different items.
    expect(reminderMatchesItem(idless, 'poster', { tmdb_id: 10, media_type: 'tv', title: 'Tulsa King', year: '2022' })).toBe(false)
    expect(reminderMatchesItem(base, 'poster', { tmdb_id: 0, media_type: 'tv', title: 'Tulsa King', year: '2022' })).toBe(false)
  })
})

describe('posterCheckKey (availability map key, mirrors the server)', () => {
  it('prefers the TMDB id, then TheTVDB, and is null with neither', async () => {
    const { posterCheckKey } = await import('../../src/api/makerTools')
    expect(posterCheckKey({ tmdb_id: 111625, tvdb_id: 371940 })).toBe('tmdb-111625')
    expect(posterCheckKey({ tmdb_id: 0, tvdb_id: 78435 })).toBe('tvdb-78435')
    expect(posterCheckKey({ tmdb_id: null, tvdb_id: 83294 })).toBe('tvdb-83294')
    expect(posterCheckKey({ tmdb_id: null, tvdb_id: null })).toBeNull()
    expect(posterCheckKey({})).toBeNull()
  })
})

describe('PSD calls on a password-protected instance', () => {
  it('send the Bearer token on export, upload, Photoshop queue and plugin download', async () => {
    const http = await import('../../src/api/http')
    const client = http.default
    const originalAdapter = client.defaults.adapter
    const seen: Record<string, unknown> = {}
    client.defaults.adapter = async (config) => {
      seen[`${config.method} ${config.url}`] = config.headers?.Authorization
      return { data: new Blob(['x']), status: 200, statusText: 'OK', headers: {}, config }
    }
    localStorage.setItem(http.AUTH_TOKEN_STORAGE_KEY, 'pw')
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    try {
      const api = await import('../../src/api/makerTools')
      await api.exportToPsd({ title: 'Show', year: '2020', poster_paths: [], backdrop_paths: [], logo_paths: [], use_existing: true }, 'Show', '2020')
      await api.uploadPsdToExportFolder(new File(['x'], 'Show (2020).psd'), 'Show (2020).psd')
      await api.enqueuePhotoshopOpen('Show (2020).psd', 'CL2K', 'Show (2020)')
      vi.stubGlobal('URL', { ...URL, createObjectURL: () => 'blob:x', revokeObjectURL: () => undefined })
      await api.downloadPhotoshopPlugin()
      expect(seen).toEqual({
        'post /api/maker-tools/tmdb/psd-export': 'Bearer pw',
        'put /api/maker-tools/psd-exports/Show%20(2020).psd': 'Bearer pw',
        'post /api/maker-tools/photoshop-queue': 'Bearer pw',
        'get /api/maker-tools/photoshop-plugin.ccx': 'Bearer pw',
      })
    } finally {
      client.defaults.adapter = originalAdapter
      localStorage.removeItem(http.AUTH_TOKEN_STORAGE_KEY)
      click.mockRestore()
      vi.unstubAllGlobals()
    }
  })
})

describe('exportToPsd download name', () => {
  it('keeps the server name whole past a semicolon', async () => {
    const http = await import('../../src/api/http')
    const client = http.default
    const originalAdapter = client.defaults.adapter
    const name = 'Steins;Gate The Movie - Load Region of Déjà Vu (2013) {tmdb-225745} {imdb-tt2967286}.psd'
    client.defaults.adapter = async (config) => ({
      data: new Blob(['x']), status: 200, statusText: 'OK', config,
      headers: { 'content-type': 'application/octet-stream', 'content-disposition': `attachment; filename="${name}"` },
    })
    try {
      const api = await import('../../src/api/makerTools')
      const result = await api.exportToPsd(
        { title: 'Steins;Gate The Movie - Load Region of Déjà Vu', year: '2013', poster_paths: [], backdrop_paths: [], logo_paths: [] },
        'Steins;Gate The Movie - Load Region of Déjà Vu', '2013',
      )
      expect(result).toMatchObject({ mode: 'download', filename: name })
    } finally {
      client.defaults.adapter = originalAdapter
    }
  })
})

describe('poster reminder calls', () => {
  it('send the method, address and body each route takes', async () => {
    const http = await import('../../src/api/http')
    const client = http.default
    const originalAdapter = client.defaults.adapter
    const sent: Array<{ call: string; data: unknown; params: unknown }> = []
    client.defaults.adapter = async (config) => {
      sent.push({ call: `${config.method} ${config.url}`, data: config.data, params: config.params })
      return { data: config.method === 'get' ? [] : { id: 7 }, status: 200, statusText: 'OK', headers: {}, config }
    }
    try {
      const api = await import('../../src/api/makerTools')
      const input = api.reminderInput('artwork', { tmdb_id: 10, media_type: 'tv', title: 'Some Show', year: '2022' }, 'a note')
      expect(await api.getPosterReminders()).toEqual([])
      expect(await api.savePosterReminder(input)).toEqual({ id: 7 })
      expect(await api.updatePosterReminderNote(7, 'new note')).toEqual({ id: 7 })
      expect(await api.deletePosterReminder(7)).toBeUndefined()
      expect(sent).toEqual([
        { call: 'get /api/maker-tools/reminders', data: undefined, params: undefined },
        { call: 'post /api/maker-tools/reminders', data: JSON.stringify(input), params: undefined },
        { call: 'put /api/maker-tools/reminders/7', data: JSON.stringify({ note: 'new note' }), params: undefined },
        { call: 'delete /api/maker-tools/reminders/7', data: undefined, params: undefined },
      ])
    } finally {
      client.defaults.adapter = originalAdapter
    }
  })
})
